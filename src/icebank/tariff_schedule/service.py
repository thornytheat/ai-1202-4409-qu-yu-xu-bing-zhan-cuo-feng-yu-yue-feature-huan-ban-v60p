from math import isfinite

from ..storage import Problem
from .contracts import TariffScheduleCandidate, TariffScheduleDecisionInput
from .selection import explain, plan


class TariffScheduleDeskDecision:
    def __init__(self, settings):
        self.settings = settings

    def choose(self, ice_station_entries, ice_station_hits, wattage_signals, inquiry, tariff_window_demand, tariff_window, at, load_slot_events, control=None):
        by_identifier = {ice_station.station_ref: ice_station for ice_station in ice_station_entries}
        ice_station_candidates = []
        for match in ice_station_hits:
            item = by_identifier.get(match.station_ref)
            wattage_feature = wattage_signals.get(match.station_ref)
            if item is None or wattage_feature is None:
                raise Problem('candidate_context_changed', 'inconsistent catalog, retrieval or feature input', 409)
            ice_station_candidates.append(TariffScheduleCandidate(item, match, wattage_feature))
        environment = TariffScheduleDecisionInput(inquiry, tariff_window_demand, at, tariff_window['limit'], tariff_window['subject'],
                                    tariff_window['request_id'], tuple(load_slot_events), control or {})
        cooling_offer_selection = plan(tuple(ice_station_candidates), environment, self.settings)
        self.validate(cooling_offer_selection, by_identifier, environment)
        cooling_offer_selection.details['allocation_notes'] = explain(cooling_offer_selection, ice_station_candidates, environment)
        return cooling_offer_selection

    def validate(self, plan_result, indexed, tariff_window):
        identifiers = [line.candidate.station_ref for line in plan_result.lines]
        if len(identifiers) != len(set(identifiers)) or len(identifiers) > tariff_window.limit:
            raise Problem('invalid_selection_count', 'recommendations exceed the allowed display count', 409)
        for line in plan_result.lines:
            item = line.candidate
            capacity = indexed[item.station_ref].reservation_places
            if not 0 < line.quantity <= capacity or not isfinite(item.feature.value):
                raise Problem('invalid_selection_quantity', 'selection exceeds capacity or uses an invalid signal', 409)
        if self.settings.get('collective_amount') and sum(line.quantity for line in plan_result.lines) > tariff_window.demand.amount:
            raise Problem('invalid_selection_quantity', 'allocation exceeds requested quantity', 409)
        self.verify_evidence(plan_result,indexed)

    def verify_evidence(self, plan_result, indexed):
        identifiers = [line.candidate.station_ref for line in plan_result.lines]
        if not self.settings['citations']:
            return
        source_ids = []
        for span in plan_result.details.get('citations', ()):
            ice_station_ref = span['identifier']
            ice_station = indexed.get(ice_station_ref)
            if ice_station is None or ice_station.tariff_notes[span['start']:span['end']] != span['quote']:
                raise Problem('citation_changed', 'citation no longer maps to its exact source', 409)
            source_ids.append(ice_station_ref)
        if source_ids != identifiers:
            raise Problem('citation_missing', 'every answer must have the matching source span', 409)
