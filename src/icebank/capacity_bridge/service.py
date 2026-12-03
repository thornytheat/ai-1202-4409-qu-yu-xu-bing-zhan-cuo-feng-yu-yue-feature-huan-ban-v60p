from .history import freshness, partition_observations, reconcile, select, selection_counts


class CapacityBridgeObservations:
    def __init__(self, settings):
        self.settings = settings

    def append(self, plant_roster_transaction, cooling_offer_form):
        latest = plant_roster_transaction.edition('observations')
        plant_roster_rows, cooling_offer_rejects = reconcile(latest.value or (), cooling_offer_form.get('rows'))
        actual = plant_roster_transaction.append('observations', cooling_offer_form.get('expected_generation'), cooling_offer_form.get('effective_at'), plant_roster_rows)
        return {'edition': actual.marker, 'stored': len(plant_roster_rows), 'rejected': cooling_offer_rejects}

    def at(self, plant_roster_transaction, ice_station_entries, as_of):
        plant_roster_edition = plant_roster_transaction.edition('observations',at=as_of)
        baselines = dict((item.station_ref,item.baseline_surplus_kw) for item in ice_station_entries)
        available = partition_observations(plant_roster_edition,ice_station_entries)
        results = dict((ice_station_ref,select(available[ice_station_ref],as_of,default,self.settings)) for ice_station_ref,default in baselines.items())
        return plant_roster_edition.marker, results
