"""在途旧建议的可确认性裁决。

试验回退只改变新预约使用的排序，不应迫使在途回执整单重排（重排可能把
原来可约的临近谷电班次挤出列表或被新加负荷阈值过滤）。本裁决固定使用
回执签发时落盘的班次行与实测/兜底千瓦证据，针对加报后的负荷重新核对：

* 站点在确认时刻的目录快照中仍存在；
* 窗口仍按 ``[opens, closes)`` 半开有效；
* 当前限制与读者授权仍然放行；
* 铭牌千瓦与回执冻结的富余千瓦都能覆盖新需求；
* 预约数量不超过当前名额。

每条核对的实际值/期望值都写入回执视图的 ``confirmation.basis``，使判定
依据可从回执直接回读。
"""

from dataclasses import dataclass
import json

from ..storage import Problem, as_object, fingerprint, key, number, whole
from ..demand_limits.contracts import DemandLimitsGate
from ..demand_limits.eligibility import active_policy, blocked


@dataclass(frozen=True)
class ConfirmationRequest:
    confirmation_id: str | None
    request_id: str
    item_id: str | None
    demand_kw: float | None
    amount: int | None
    at: int | None
    note: str | None

    @classmethod
    def read(cls, raw):
        row = as_object(raw, 'confirmation')
        request_id = key(row.get('request_id'), 'request_id')
        confirmation_id = key(row['confirmation_id'], 'confirmation_id', 160) if row.get('confirmation_id') else None
        item_id = key(row['item_id'], 'item_id', 120) if row.get('item_id') is not None and row.get('item_id') != '' else None
        demand_kw = number(row['demand_kw'], 'demand_kw') if row.get('demand_kw') is not None else None
        amount = whole(row['amount'], 'amount', 1, 100_000) if row.get('amount') is not None else None
        at = whole(row['at'], 'at') if row.get('at') is not None else None
        note = key(row['note'], 'note', 400) if row.get('note') else None
        return cls(confirmation_id, request_id, item_id, demand_kw, amount, at, note)


class BookingConfirmation:
    def __init__(self, settings=None):
        self.settings = settings or {}

    def adjudicate(self, journal, principal, raw, now, catalog, policies, trials):
        request = ConfirmationRequest.read(raw)
        content = {'request_id': request.request_id, 'item_id': request.item_id,
                   'demand_kw': request.demand_kw, 'amount': request.amount,
                   'at': request.at, 'note': request.note}
        signature = fingerprint(content)
        confirmation_id = request.confirmation_id or ('auto-' + signature[:20])

        prior = journal.confirmation(principal, confirmation_id)
        if prior is not None:
            if prior['signature'] != signature:
                raise Problem('confirmation_conflict', confirmation_id, 409)
            view = json.loads(prior['view'])
            view['duplicate'] = True
            return view

        stored = journal.receipt(principal, request.request_id)
        if stored is None:
            raise Problem('receipt_missing', 'no receipt for the current reader', 404)
        receipt = stored[1]
        all_lines = receipt.get('cooling_schedule') or []
        if not all_lines:
            raise Problem('empty_receipt', 'the receipt carries no shift recommendation to confirm', 422)
        if request.item_id is not None and request.item_id not in {line['identifier'] for line in all_lines}:
            raise Problem('item_not_presented', 'confirmation item is not part of this receipt', 409)
        lines = [line for line in all_lines if request.item_id is None or line['identifier'] == request.item_id]

        when = request.at if request.at is not None else now
        details = receipt.get('details') or {}
        original_demand = float(details.get('requested_kw') or 0.0)
        required_kw = request.demand_kw if request.demand_kw is not None else original_demand
        required_amount = request.amount
        routing = details.get('routing') or {}

        catalog_marker, entries = catalog.at(journal, when)
        entries_by_ref = {entry.station_ref: entry for entry in entries}
        restrictions_edition = journal.edition('restrictions', at=when)
        gates = tuple(DemandLimitsGate(**rule) for rule in (restrictions_edition.value or ()))
        audiences, suspended = active_policy(gates, when, principal)

        trial_state = None
        if trials is not None:
            document, edition = trials.current(journal, now)
            trial_state = {'experiment': document.name, 'status': document.status,
                           'edition': edition.marker if edition.generation else None,
                           'receipt_variant': routing.get('variant'),
                           'receipt_order': routing.get('order'),
                           'decision_policy': 'preserve_original_lines_and_recheck_capacity'}

        basis = []
        reason_codes = []

        def record_reason(code):
            if code not in reason_codes:
                reason_codes.append(code)

        for line in lines:
            identifier = line['identifier']
            checks = []

            def add(code, passed, **evidence):
                checks.append({'code': code, 'passed': bool(passed), **evidence})
                if not passed:
                    record_reason(code)

            entry = entries_by_ref.get(identifier)
            add('catalog_present', entry is not None, identifier=identifier,
                catalog_generation=catalog_marker.get('generation'), as_of=when)
            if entry is not None:
                window_open = entry.service_starts <= when < entry.service_ends
                add('window_half_open', window_open, opens=entry.service_starts,
                    closes=entry.service_ends, as_of=when)
                block_reason = blocked(entry, suspended)
                add('restriction_clear', block_reason is None, reason=block_reason)
                authorized = bool(audiences & set(entry.contract_readers))
                add('audience_authorized', authorized, audiences=sorted(audiences),
                    readers=list(entry.contract_readers))
                add('cooling_nameplate_limit', entry.rated_demand_kw >= required_kw,
                    available_kw=entry.rated_demand_kw, required_kw=required_kw)
                booked_quantity = line.get('quantity', 1)
                add('slot_capacity', 0 < booked_quantity <= entry.reservation_places,
                    booked_quantity=booked_quantity, capacity=entry.reservation_places)
                if required_amount is not None:
                    add('amount_slots', required_amount <= entry.reservation_places,
                        required_amount=required_amount, capacity=entry.reservation_places)

            signal = line.get('signals') or {}
            available_kw = signal.get('value')
            if isinstance(available_kw, (int, float)):
                margin_kw = round(float(available_kw) - required_kw, 6)
                surplus_ok = available_kw >= required_kw
            else:
                margin_kw = None
                surplus_ok = False
            add('surplus_insufficient', surplus_ok, available_kw=available_kw,
                unit=signal.get('unit', 'kW'), source=signal.get('source'),
                required_kw=required_kw, margin_kw=margin_kw)

            basis.append({'identifier': identifier, 'title': line.get('title'),
                          'passed': all(check['passed'] for check in checks), 'checks': checks})

        confirmable = bool(basis) and all(item['passed'] for item in basis)
        decision = 'confirmed' if confirmable else 'not_confirmable'
        view = {
            'confirmation_id': confirmation_id,
            'request_id': request.request_id,
            'item_id': request.item_id,
            'decision': decision,
            'confirmable': confirmable,
            'duplicate': False,
            'recorded_at': now,
            'as_of': when,
            'required_kw': required_kw,
            'original_required_kw': original_demand,
            'load_increased': required_kw > original_demand,
            'required_amount': required_amount,
            'reason_codes': reason_codes,
            'basis': basis,
            'original_scheme': {'experiment': routing.get('name'),
                                'variant': routing.get('variant'),
                                'order': routing.get('order'),
                                'basis': routing.get('basis')},
            'trial_state': trial_state,
            'note': request.note,
        }
        journal.save_confirmation(principal, confirmation_id, request.request_id, signature,
                                  decision, confirmable, now, view)
        return view
