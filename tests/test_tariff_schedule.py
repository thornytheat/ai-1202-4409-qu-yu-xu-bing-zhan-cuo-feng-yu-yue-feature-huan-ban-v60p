from dataclasses import replace
import unittest

from icebank.fixtures import load_scenario, load_settings
from icebank.dispatch_windows.contracts import DispatchWindowsEntry
from icebank.demand_limits.contracts import DemandLimitsDemand
from icebank.load_intent.contracts import LoadIntentInquiry
from icebank.load_intent.service import token_values
from icebank.capacity_bridge.contracts import CapacityBridgeFeature
from icebank.plant_discovery.contracts import PlantDiscoveryMatch
from icebank.tariff_schedule.contracts import TariffScheduleCandidate, TariffScheduleDecisionInput
from icebank.tariff_schedule.selection import plan


class TestDecision(unittest.TestCase):
    def setUp(self):
        self.settings = load_settings()
        scenario = load_scenario()
        rows = scenario['catalog']['changes'][:3]
        self.candidates = tuple(TariffScheduleCandidate(DispatchWindowsEntry.read(row), PlantDiscoveryMatch(row['identifier'],(),0.17,0.85),
                                          CapacityBridgeFeature(value,'live',0,None))
                                for row, value in zip(rows, (78, 66, 92)))
        first = scenario['query']
        terms = token_values('蓄冰放冷')
        self.view = TariffScheduleDecisionInput(LoadIntentInquiry('蓄冰放冷', terms, (), (), (), (), {}), DemandLimitsDemand.read(first,'reader'),
                                  first['at'],first['limit'],first['subject'],first['request_id'],(),{})

    def decide(self, candidates=None, view=None):
        return plan(self.candidates if candidates is None else candidates, view or self.view, self.settings)

    def test_empty_candidates_have_typed_reason(self):
        self.assertEqual(self.decide(()).reasons, {'no_candidates':1})

    def test_online_business_outcome_from_measured_inputs(self):
        result = self.decide()
        self.assertEqual(result.status, 'cooling_window_offered')
        self.assertTrue(result.lines)
        supplied = {item.station_ref:item.entry.reservation_places for item in self.candidates}
        self.assertTrue(all(0 < item.quantity <= supplied[item.candidate.station_ref] for item in result.lines))

    def test_optional_order_is_deterministic(self):
        result = self.decide()
        backwards = self.decide(tuple(reversed(self.candidates)))
        self.assertEqual(backwards, result)

    def test_display_budget_caps_recommendations(self):
        result = self.decide(view=replace(self.view,limit=1))
        self.assertLessEqual(len(result.lines),1)

    def test_domain_edge_changes_actual_recommendation(self):
        low = tuple(replace(item,feature=replace(item.feature,value=25)) for item in self.candidates)
        self.assertEqual(self.decide(low).reasons,{'insufficient_kw_or_slots':3})
        self.assertEqual(self.decide(low).status,'capacity_shortage')

    def test_explanation_tracks_the_returned_items(self):
        result = self.decide()
        documents = result.describe()['items']
        observed = {item.station_ref:item.feature.value for item in self.candidates}
        for item in documents:
            self.assertEqual(item['signals']['value'], observed[item['identifier']])
            self.assertTrue(item['reason'])
