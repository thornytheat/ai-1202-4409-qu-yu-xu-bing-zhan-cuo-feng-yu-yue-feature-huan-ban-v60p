from ..read_catalog import SnapshotReaders
from ..storage import Problem, key, whole
from .changes import consolidate, restore_heads, visible_entries


class DispatchWindowsCatalog:
    def __init__(self):
        self.snapshots = SnapshotReaders(visible_entries)

    def stage(self, plant_roster_transaction, cooling_offer_form):
        ice_station_reference = key(cooling_offer_form.get('draft'), 'draft')
        expected = whole(cooling_offer_form.get('expected_generation'), 'expected_generation')
        plant_roster_rows = cooling_offer_form.get('changes')
        head = plant_roster_transaction.edition('catalog')
        base = plant_roster_transaction.edition('catalog', generation=expected)
        if expected and not base.generation:
            raise Problem('unknown_generation', str(expected), 404)
        prepared, refused, updates = consolidate(plant_roster_rows, base.value or {})
        existing = None
        try:
            existing = plant_roster_transaction.prepared(ice_station_reference)
        except Problem as error:
            if error.code != 'draft_missing':
                raise
        dispatch_book_result = {'snapshot': prepared, 'refused': refused, 'updates': updates}
        if expected != head.generation and existing is None:
            raise Problem('stale_generation', f'catalog head is {head.generation}', 409)
        plant_roster_transaction.draft(ice_station_reference, expected, dispatch_book_result)
        return {'draft': ice_station_reference, 'base': expected, 'updated': updates, 'rejected': refused}

    def publish(self, plant_roster_transaction, cooling_offer_form):
        ice_station_candidate = key(cooling_offer_form.get('draft'),'draft')
        effective = whole(cooling_offer_form.get('effective_at'),'effective_at')
        checkpoint = plant_roster_transaction.prepared(ice_station_candidate)
        if checkpoint[2] is not None:
            compressor_current = plant_roster_transaction.edition('catalog',generation=checkpoint[2])
            if compressor_current.starts == effective:
                return {'draft':ice_station_candidate,'edition':compressor_current.marker}
            raise Problem('publication_conflict',ice_station_candidate,409)
        plant_roster_data = checkpoint[1]
        if not plant_roster_data.get('updates'):
            raise Problem('no_catalog_changes','the catalog has no acceptable entries in this update',409)
        applied = plant_roster_transaction.append('catalog',checkpoint[0],effective,plant_roster_data['snapshot'])
        plant_roster_transaction.mark_promoted(ice_station_candidate,applied.generation)
        return {'draft':ice_station_candidate, 'edition': applied.marker}

    def restore(self, plant_roster_transaction, cooling_offer_form):
        desired = whole(cooling_offer_form.get('target_generation'), 'target_generation', 1)
        baseline = plant_roster_transaction.edition('catalog', generation=desired)
        if baseline.generation == 0:
            raise Problem('unknown_generation', str(desired), 404)
        latest = plant_roster_transaction.edition('catalog')
        head = restore_heads(baseline.value, latest.value)
        plant_roster_edition = plant_roster_transaction.append('catalog', cooling_offer_form.get('expected_generation'), cooling_offer_form.get('effective_at'), head)
        return {'restored_from': desired, 'edition': plant_roster_edition.marker}

    def at(self, plant_roster_transaction, at):
        plant_roster_version = plant_roster_transaction.edition('catalog', at=at)
        return plant_roster_version.marker, self.snapshots.load(plant_roster_version)
