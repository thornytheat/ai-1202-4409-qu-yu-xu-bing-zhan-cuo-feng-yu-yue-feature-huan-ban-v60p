"""班次排序试验的版本管理、确定性分桶、展示去重与方案归属汇总。

回执在签发时把实际采用的排序写入 ``details.routing``；展示台账按
``(experiment, principal, request_id)`` 去重，因此同一笔请求的并发重试
只计入一次展示。履约记录从原回执冻结的 routing 取归属，试验随后回退
也不会改写历史方案。
"""

from hashlib import sha256

from ..storage import Problem, encoded, whole
from .contracts import (
    BASELINE_VARIANT,
    DEFAULT_DOCUMENT,
    EXPERIMENT_NAME,
    STATUS_ROLLED_BACK,
    ExperimentDocument,
    VariantSpec,
    is_baseline_token,
    resolve_order,
)


class ExperimentTrial:
    """The ``desk.experiments`` seam used by :class:`SupplyDesk`."""

    def __init__(self, settings=None):
        self.settings = settings or {}
        configured = self.settings.get('experiment') if isinstance(self.settings, dict) else None
        if isinstance(configured, dict):
            try:
                self.default_document = ExperimentDocument.read(configured)
            except Problem:
                self.default_document = DEFAULT_DOCUMENT
        else:
            self.default_document = DEFAULT_DOCUMENT
        self.name = self.default_document.name

    # -- 版本化管理（与 catalog/lexicon/restrictions/observations 同一套世代约定） --

    def update(self, journal, form):
        expected = whole(form.get('expected_generation'), 'expected_generation')
        effective = whole(form.get('effective_at'), 'effective_at')
        document = ExperimentDocument.read(form)
        edition = journal.append('experiments', expected, effective, document.to_value())
        return {'edition': edition.marker, 'name': document.name, 'status': document.status,
                'assignment': document.assignment,
                'variants': [variant.name for variant in document.variants],
                'active_variants': [variant.name for variant in document.active_variants]}

    def current(self, journal, now):
        """Return ``(document, edition)`` effective at ingestion clock ``now``."""
        edition = journal.edition('experiments', at=now)
        if edition.generation == 0 or not edition.value:
            return self.default_document, edition
        return ExperimentDocument.from_value(edition.value), edition

    # -- 分桶与方案选择 -------------------------------------------------------

    def _control(self, base, variant, order, basis, *, active, document, label=None, bucket=None):
        control = dict(base)
        control.update({'name': document.name if document is not None else self.name,
                        'variant': variant, 'order': resolve_order(order),
                        'basis': basis, 'active': active})
        if label:
            control['label'] = label
        if bucket is not None:
            control['bucket'] = bucket
        if document is not None:
            control['status'] = document.status
        return control

    def _weighted_choice(self, request_id, active):
        digest = sha256(f'{self.name}:{request_id}'.encode('utf-8')).hexdigest()
        point = int(digest[:16], 16)
        weights = [max(int(variant.weight), 0) for variant in active]
        total = sum(weights)
        if total <= 0:
            return active[point % len(active)], f'hash:{point % len(active)}'
        cursor = point % total
        for index, (variant, weight) in enumerate(zip(active, weights)):
            if weight == 0:
                continue
            if cursor < weight:
                return variant, f'hash:{index}:{point % total}'
            cursor -= weight
        return active[-1], f'hash:last:{point % total}'

    def _resolve_override(self, override, document, active):
        token = override.strip().lower().replace('-', '_').replace(' ', '_')
        for variant in document.variants:
            if token == variant.name.lower() or token == variant.order.lower():
                return variant
            if variant.label and token == variant.label.strip().lower():
                return variant
        if is_baseline_token(override):
            return None
        # A query may carry the ordering strategy key directly.
        order = resolve_order(override, fallback=None)
        if order is not None and any(variant.order == order for variant in document.variants):
            for variant in active:
                if variant.order == order:
                    return variant
        raise Problem('unknown_experiment_variant', f'no active scheme named {override!r}', 422)

    def assignment(self, journal, form, demand, at, now):
        """Build the control dict consumed by the tariff decision.

        ``at`` is the request business time; ``now`` is the handling clock.
        Rollback is judged at handling time so that every *new* appointment
        after the rollback uses the restored baseline ordering.
        """
        request_id = form['request_id']
        actor = getattr(demand, 'actor', None) or form.get('actor') or 'reader'
        base = {'request_id': request_id, 'subject': form.get('subject'), 'actor': actor,
                'at': at, 'now': now}
        document, edition = self.current(journal, now)
        base['edition'] = edition.marker if edition.generation else None

        if document.status == STATUS_ROLLED_BACK:
            return self._control(base, BASELINE_VARIANT, document.fallback_order,
                                 'experiment_rolled_back', active=False, document=document)
        active = document.active_variants
        if not active:
            return self._control(base, BASELINE_VARIANT, document.fallback_order,
                                 'all_variants_withdrawn', active=False, document=document)

        override = form.get('experiment')
        if override:
            # Naming the experiment itself is not a variant choice: fall back to
            # the stable request bucket instead of rejecting the request.
            if override == document.name or override == self.name:
                spec, bucket = self._weighted_choice(request_id, active)
                return self._control(base, spec.name, spec.order, 'hash_assignment',
                                     active=True, document=document, label=spec.label, bucket=bucket)
            spec = self._resolve_override(override, document, active)
            if spec is None:
                return self._control(base, BASELINE_VARIANT, document.fallback_order,
                                      'request_control_baseline', active=False, document=document,
                                      bucket=str(override))
            if not spec.active:
                return self._control(base, BASELINE_VARIANT, document.fallback_order,
                                     'requested_variant_withdrawn', active=False, document=document,
                                     bucket=spec.name)
            return self._control(base, spec.name, spec.order, 'request_override',
                                 active=True, document=document, label=spec.label, bucket=spec.name)

        spec, bucket = self._weighted_choice(request_id, active)
        return self._control(base, spec.name, spec.order, 'hash_assignment',
                             active=True, document=document, label=spec.label, bucket=bucket)

    # -- 展示台账（并发重试去重） ---------------------------------------------

    def log_display(self, journal, control, routing, now):
        if not control or not routing:
            return {'recorded': False, 'deduped': True}
        experiment = control.get('name') or routing.get('name') or self.name
        principal = control.get('actor') or 'reader'
        request_id = control.get('request_id')
        if not request_id:
            return {'recorded': False, 'deduped': True}
        variant = routing.get('variant') or control.get('variant') or BASELINE_VARIANT
        ordering = routing.get('order') or control.get('order') or ''
        recorded = journal.record_display(experiment, principal, request_id, variant,
                                          ordering, now, encoded(routing))
        return {'recorded': recorded, 'deduped': not recorded, 'experiment': experiment,
                'variant': variant, 'request_id': request_id}

    # -- 方案效果汇总（展示 + 晚到履约归属） ----------------------------------

    def report(self, journal, now=None):
        document, edition = self.current(journal, now if now is not None else self._clock_now())
        displays = journal.display_records(document.name)
        fulfillments = [row for row in journal.fulfillment_records()
                        if row.get('experiment') == document.name]
        feedback_counts = {}
        try:
            action_rows = journal.sql.execute(
                "SELECT json_extract(extra,'$.variant') AS variant, COUNT(*) AS n "
                "FROM actions WHERE json_extract(extra,'$.experiment')=? "
                "AND json_extract(extra,'$.variant') IS NOT NULL GROUP BY 1",
                (document.name,)).fetchall()
            feedback_counts = {row['variant']: row['n'] for row in action_rows}
        except Exception:  # pragma: no cover - json_extract is available in the bundled sqlite
            feedback_counts = {}
        confirmation_counts = {}
        try:
            confirmations = journal.sql.execute(
                'SELECT decision, COUNT(*) AS n FROM confirmations GROUP BY decision').fetchall()
            confirmation_counts = {row['decision']: row['n'] for row in confirmations}
        except Exception:  # pragma: no cover - table always exists after schema init
            confirmation_counts = {}

        def display_for(variant):
            rows = [row for row in displays if row['variant'] == variant]
            return {'count': len(rows),
                    'request_ids': sorted({row['request_id'] for row in rows})}

        def fulfillment_for(variant):
            rows = [row for row in fulfillments if row['variant'] == variant]
            return {'count': len(rows),
                    'fulfillment_ids': sorted(row['fulfillment_id'] for row in rows)}

        variants = []
        for spec in document.variants:
            display = display_for(spec.name)
            fulfillment = fulfillment_for(spec.name)
            variants.append({'name': spec.name, 'order': spec.order, 'label': spec.label,
                             'weight': spec.weight, 'active': spec.active,
                             'display_count': display['count'],
                             'display_requests': display['request_ids'],
                             'fulfillment_count': fulfillment['count'],
                             'fulfillment_ids': fulfillment['fulfillment_ids'],
                             'feedback_count': feedback_counts.get(spec.name, 0)})
        baseline_display = display_for(BASELINE_VARIANT)
        baseline_fulfillment = fulfillment_for(BASELINE_VARIANT)
        return {'experiment': document.name, 'status': document.status,
                'assignment': document.assignment,
                'edition': edition.marker if edition.generation else None,
                'config_source': 'published_edition' if edition.generation else 'default_config',
                'variants': variants,
                'baseline': {'variant': BASELINE_VARIANT, 'order': document.fallback_order,
                             'display_count': baseline_display['count'],
                             'display_requests': baseline_display['request_ids'],
                             'fulfillment_count': baseline_fulfillment['count'],
                             'fulfillment_ids': baseline_fulfillment['fulfillment_ids'],
                             'feedback_count': feedback_counts.get(BASELINE_VARIANT, 0)},
                'display_total': len(displays),
                'fulfillment_total': len(fulfillments),
                'feedback_total': sum(feedback_counts.values()),
                'confirmation_counts': confirmation_counts,
                'dedup_key': ['experiment', 'principal', 'request_id'],
                'attribution_rule': 'feedback, fulfillment and confirmation records keep the variant frozen on the original receipt'}

    @staticmethod
    def _clock_now():
        from time import time
        return int(time())


# Descriptive aliases for callers/tests that prefer the feature name.
ShiftOrderTrial = ExperimentTrial
ExperimentService = ExperimentTrial
TrialDesk = ExperimentTrial

__all__ = ['ExperimentTrial', 'ShiftOrderTrial', 'ExperimentService', 'TrialDesk',
           'ExperimentDocument', 'VariantSpec',
           'EXPERIMENT_NAME', 'ORDER_VALLEY_FIRST', 'ORDER_MARGIN_FIRST', 'BASELINE_VARIANT',
           'DEFAULT_DOCUMENT']
