"""班次排序试验：两种排序方案、版本化回退与回执归属。"""

from dataclasses import asdict, dataclass

from ..storage import Problem, as_object, key, many, whole

EXPERIMENT_NAME = 'shift_order'

#: 方案一：临近谷电班次优先（低价窗口在前，保持既有生产排序）。
ORDER_VALLEY_FIRST = 'valley_first'
#: 方案二：富余裕量优先（可覆盖新增负荷的站点在前）。
ORDER_MARGIN_FIRST = 'margin_first'

#: 试验整体回退或所请求变体已撤下时，新预约使用的生产基线。
BASELINE_VARIANT = 'baseline'

STATUS_ACTIVE = 'active'
STATUS_ROLLED_BACK = 'rolled_back'

_ORDER_ALIASES = {
    'valley_first': ORDER_VALLEY_FIRST,
    'valley': ORDER_VALLEY_FIRST,
    'valley_near': ORDER_VALLEY_FIRST,
    'near_valley': ORDER_VALLEY_FIRST,
    'near-valley': ORDER_VALLEY_FIRST,
    'valley_priority': ORDER_VALLEY_FIRST,
    'valley_price': ORDER_VALLEY_FIRST,
    'peak_off_first': ORDER_VALLEY_FIRST,
    'off_peak_first': ORDER_VALLEY_FIRST,
    'margin_first': ORDER_MARGIN_FIRST,
    'margin': ORDER_MARGIN_FIRST,
    'margin_buffer': ORDER_MARGIN_FIRST,
    'margin_priority': ORDER_MARGIN_FIRST,
    'surplus_first': ORDER_MARGIN_FIRST,
    'surplus_buffer': ORDER_MARGIN_FIRST,
    'buffer_first': ORDER_MARGIN_FIRST,
    'capacity_first': ORDER_MARGIN_FIRST,
    'kw_first': ORDER_MARGIN_FIRST,
}

_BASELINE_TOKENS = {'baseline', 'control', 'default', 'origin', 'legacy', 'old'}


def resolve_order(value, fallback=ORDER_VALLEY_FIRST):
    if value is None:
        return fallback
    token = str(value).strip().lower().replace('-', '_').replace(' ', '_')
    return _ORDER_ALIASES.get(token, fallback)


def is_baseline_token(value):
    return isinstance(value, str) and value.strip().lower() in _BASELINE_TOKENS


@dataclass(frozen=True)
class VariantSpec:
    name: str
    order: str
    label: str
    weight: int
    active: bool

    @classmethod
    def read(cls, raw, position):
        row = as_object(raw, f'experiment variant #{position}')
        name = key(row.get('name') or row.get('id') or row.get('key'),
                   f'experiment variant #{position} name', 120)
        order = resolve_order(row.get('order') or row.get('strategy') or row.get('sort')
                              or row.get('order_by') or name)
        label = key(row.get('label') or row.get('title') or row.get('display_name') or name,
                    f'experiment variant #{position} label', 120)
        weight_raw = row.get('weight', row.get('traffic', 50))
        weight = whole(weight_raw, f'experiment variant #{position} weight', 0, 100_000) \
            if type(weight_raw) is int else 50
        active = row.get('active', True) is not False and row.get('enabled', True) is not False and row.get('withdrawn', False) is not True
        return cls(name=name, order=order, label=label, weight=weight, active=bool(active))


DEFAULT_VARIANTS: tuple[VariantSpec, ...] = (
    VariantSpec(ORDER_VALLEY_FIRST, ORDER_VALLEY_FIRST, '临近谷电班次排序', 50, True),
    VariantSpec(ORDER_MARGIN_FIRST, ORDER_MARGIN_FIRST, '富余裕量优先排序', 50, True),
)


def read_status(raw):
    status = raw.get('status')
    if status in (STATUS_ACTIVE, STATUS_ROLLED_BACK):
        return status
    state = raw.get('state') or raw.get('phase')
    if isinstance(state, str):
        token = state.strip().lower()
        if token in ('rolled_back', 'rollback', 'rolled-back', 'disabled', 'withdrawn', 'stopped', 'off'):
            return STATUS_ROLLED_BACK
        if token in ('active', 'running', 'on', 'live'):
            return STATUS_ACTIVE
    if raw.get('rolled_back') is True or raw.get('rollback') is True or raw.get('disabled') is True or raw.get('withdrawn') is True:
        return STATUS_ROLLED_BACK
    if raw.get('enabled') is False or raw.get('active') is False:
        return STATUS_ROLLED_BACK
    return STATUS_ACTIVE


@dataclass(frozen=True)
class ExperimentDocument:
    name: str
    status: str
    assignment: str
    variants: tuple[VariantSpec, ...]
    fallback_order: str

    def to_value(self):
        return asdict(self)

    @property
    def active_variants(self):
        return tuple(variant for variant in self.variants if variant.active)

    @classmethod
    def read(cls, raw):
        row = as_object(raw, 'experiment document')
        name = key(row.get('name', EXPERIMENT_NAME), 'experiment.name', 120)
        status = read_status(row)
        assignment = str(row.get('assignment', 'hash')).strip().lower()
        if assignment not in ('hash', 'request', 'manual', 'deterministic'):
            assignment = 'hash'
        supplied = row.get('variants', row.get('schemes', row.get('arms')))
        if supplied is None:
            variants = DEFAULT_VARIANTS
        else:
            normalized = []
            for index, item in enumerate(many(supplied, 'variants', 64), 1):
                if isinstance(item, str):
                    item = {'name': item, 'order': item}
                normalized.append(VariantSpec.read(item, index))
            variants = tuple(normalized)
            if not variants:
                raise Problem('invalid_experiment', 'the experiment needs at least one variant')
        fallback_order = resolve_order(row.get('fallback_order') or row.get('baseline_order')
                                       or row.get('control_order'), ORDER_VALLEY_FIRST)
        return cls(name=name, status=status, assignment=assignment, variants=variants,
                   fallback_order=fallback_order)

    @classmethod
    def from_value(cls, value):
        return cls(
            name=key(value.get('name', EXPERIMENT_NAME), 'experiment.name'),
            status=value.get('status', STATUS_ACTIVE),
            assignment=value.get('assignment', 'hash'),
            variants=tuple(VariantSpec(**item) for item in value.get('variants', DEFAULT_VARIANTS)),
            fallback_order=resolve_order(value.get('fallback_order', ORDER_VALLEY_FIRST)),
        )


DEFAULT_DOCUMENT = ExperimentDocument(
    name=EXPERIMENT_NAME, status=STATUS_ACTIVE, assignment='hash',
    variants=DEFAULT_VARIANTS, fallback_order=ORDER_VALLEY_FIRST,
)
