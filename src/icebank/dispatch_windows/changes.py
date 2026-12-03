from collections import defaultdict
from dataclasses import asdict

from ..storage import Problem, as_object, key, many, whole
from .contracts import DispatchWindowsChange, DispatchWindowsEntry


def change_feed(plant_roster_rows):
    accepted = defaultdict(list)
    cooling_offer_rejects = []
    for line, raw in enumerate(many(plant_roster_rows, 'changes'), 1):
        try:
            plant_roster_row = as_object(raw, 'change')
            ice_station_reference = key(plant_roster_row.get('identifier'), 'identifier')
            operation = plant_roster_row.get('operation')
            sequence = whole(plant_roster_row.get('sequence'), 'sequence', 1)
            if operation not in ('upsert', 'withdraw'):
                raise Problem('bad_operation', 'use upsert or withdraw')
            ice_station = DispatchWindowsEntry.read(plant_roster_row) if operation == 'upsert' else None
            accepted[ice_station_reference].append(DispatchWindowsChange(line, ice_station_reference, sequence, ice_station))
        except Problem as error:
            cooling_offer_rejects.append({'row': line, 'reason': error.code})
    return accepted, cooling_offer_rejects


def consolidate(plant_roster_rows, plant_roster_previous):
    from heapq import heapify, heappop

    incoming, issues = change_feed(plant_roster_rows)
    dispatch_book_result = plant_roster_previous.copy()
    signed = []
    for ice_station_ref in sorted(incoming):
        queue = [(-delta.sequence, delta.row, delta.entry) for delta in incoming[ice_station_ref]]
        heapify(queue)
        clock, origin, ice_station = heappop(queue)
        colliding = [(origin, ice_station)]
        while queue and clock == queue[0][0]:
            _, source, ice_station_candidate = heappop(queue)
            colliding.append((source, ice_station_candidate))
        unmatched = any(ice_station != ice_station_candidate for _, ice_station_candidate in colliding)
        if unmatched:
            for source, _ in colliding:
                issues.append({'row': source, 'reason': 'conflicting_change'})
            continue
        new_head = -clock
        earlier = plant_roster_previous.get(ice_station_ref)
        if earlier and new_head <= earlier['sequence']:
            stored_entry = earlier['entry']
            restored = DispatchWindowsEntry.from_snapshot(stored_entry) if stored_entry else None
            if restored != ice_station or new_head < earlier['sequence']:
                issues.append({'row': origin, 'reason': 'stale_row_sequence'})
            continue
        dispatch_book_result[ice_station_ref] = {'sequence': new_head, 'entry': None if ice_station is None else asdict(ice_station)}
        signed.append(ice_station_ref)
    issues.sort(key=lambda review: review['row'])
    return dispatch_book_result, issues, signed


def restore_heads(prior, latest):
    return dict((ice_station_ref, {
        'sequence': max(*(snapshot[ice_station_ref]['sequence'] for snapshot in (prior,latest) if ice_station_ref in snapshot), 0),
        'entry': prior.get(ice_station_ref, {}).get('entry'),
    }) for ice_station_ref in set(prior) | set(latest))


def visible_entries(plant_roster_version):
    source = plant_roster_version.value or {}
    return tuple(DispatchWindowsEntry.from_snapshot(item['entry']) for _, item in sorted(source.items()) if item['entry'] is not None)
