"""履约记录接入。

履约事实可能在试验回退之后才晚到。归属方案一律从原回执落盘的
``details.routing`` 冻结读取，绝不按当前试验配置重新分配；因此晚到的
履约记录仍计入原回执实际采用的班次排序方案。
"""

from dataclasses import dataclass, asdict
import json

from ..storage import Problem, as_object, fingerprint, key, whole


@dataclass(frozen=True)
class FulfillmentRecord:
    fulfillment_id: str
    request_id: str
    item_id: str
    kind: str
    happened: int
    note: str | None

    @classmethod
    def read(cls, raw, now):
        row = as_object(raw, 'fulfillment')
        fulfillment_id = key(row.get('fulfillment_id') or row.get('action_id'), 'fulfillment_id', 160)
        request_id = key(row.get('request_id'), 'request_id')
        item_id = key(row['item_id'], 'item_id', 120) if row.get('item_id') is not None else ''
        kind = key(row.get('kind', 'fulfilled'), 'kind', 40)
        happened = whole(row.get('happened', now), 'happened')
        note = key(row['note'], 'note', 400) if row.get('note') else None
        return cls(fulfillment_id, request_id, item_id, kind, happened, note)


class FulfillmentIntake:
    def record(self, journal, principal, raw, now):
        record = FulfillmentRecord.read(raw, now)
        signature = fingerprint(asdict(record))

        prior = journal.fulfillment(principal, record.fulfillment_id)
        if prior is not None:
            stored_extra = json.loads(prior['extra'])
            if stored_extra.get('signature') != signature:
                raise Problem('fulfillment_conflict', record.fulfillment_id, 409)
            return {'fulfillment_id': record.fulfillment_id, 'request_id': record.request_id,
                    'recorded_at': prior['received_at'], 'duplicate': True,
                    'attribution': {'experiment': prior['experiment'], 'variant': prior['variant']}}

        stored = journal.receipt(principal, record.request_id)
        if stored is None:
            raise Problem('receipt_missing', 'no receipt for the current reader', 404)
        receipt = stored[1]
        presented = {line['identifier'] for line in receipt.get('cooling_schedule') or ()}
        if record.item_id and record.item_id not in presented:
            raise Problem('item_not_presented', 'fulfillment item is not part of this receipt')

        routing = (receipt.get('details') or {}).get('routing') or {}
        attribution = {'experiment': routing.get('name'), 'variant': routing.get('variant'),
                       'order': routing.get('order')}
        extra = {'signature': signature, 'subject': receipt.get('subject'), 'note': record.note,
                 **attribution}
        journal.save_fulfillment(principal, record.fulfillment_id, record.request_id, record.item_id,
                                 record.kind, record.happened, now,
                                 attribution.get('experiment'), attribution.get('variant'), extra)
        return {'fulfillment_id': record.fulfillment_id, 'request_id': record.request_id,
                'item_id': record.item_id, 'kind': record.kind, 'happened_at': record.happened,
                'recorded_at': now, 'duplicate': False, 'attribution': attribution}
