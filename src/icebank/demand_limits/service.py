from dataclasses import asdict
from itertools import groupby

from ..storage import Problem, many
from .contracts import DemandLimitsGate, DemandLimitsReview
from .eligibility import prefilter


def compiled_gates(plant_roster_rows):
    warnings = []
    parsed = []
    for position, plant_roster_row in enumerate(many(plant_roster_rows, 'rules'), 1):
        try:
            gate = DemandLimitsGate.read(plant_roster_row)
            if gate.kind == 'allow':
                parts = gate.subject.split(':')
                if len(parts) != 2 or not all(parts) or parts[0] == 'reader':
                    raise Problem('invalid_grant', 'grant subject must be principal:role')
            parsed.append(gate)
        except Problem as error:
            warnings.append({'row': position, 'reason': error.code})
    from collections import defaultdict

    groups = defaultdict(list)
    for ice_station in parsed:
        groups[(ice_station.kind,ice_station.subject,ice_station.selector,ice_station.reason)].append((ice_station.service_starts,ice_station.service_ends))
    output = []
    for (kind,subject,selector,reason), region in sorted(groups.items()):
        end = None
        for left,right in sorted(region):
            if end is None or left > end:
                if end is not None:
                    output.append(DemandLimitsGate(selector,subject,kind,start,end,reason))
                start,end = left,right
            else:
                end = max(end,right)
        output.append(DemandLimitsGate(selector,subject,kind,start,end,reason))
    return output, warnings



class DemandLimitsRestrictions:
    def __init__(self, settings):
        self.settings = settings

    def update(self, plant_roster_transaction, cooling_offer_form):
        rules = cooling_offer_form.get('rules')
        parsed, cooling_offer_rejects = compiled_gates(rules)
        # An invalid replacement must never silently drop an active closure or ACL.
        if cooling_offer_rejects:
            raise Problem('invalid_restrictions', f'invalid policy rows: {cooling_offer_rejects}')
        plant_roster_edition = plant_roster_transaction.append('restrictions', cooling_offer_form.get('expected_generation'), cooling_offer_form.get('effective_at'),
                            [asdict(gate) for gate in parsed])
        return {'edition': plant_roster_edition.marker, 'rules': len(parsed), 'rejected': cooling_offer_rejects}

    def apply(self, plant_roster_transaction, ice_station_entries, tariff_window_terms, tariff_window_demand, at):
        plant_roster_edition = plant_roster_transaction.edition('restrictions', at=at)
        gates = tuple(DemandLimitsGate(**rule) for rule in plant_roster_edition.value or ())
        cooling_offer_issued, cooling_offer_rejects = prefilter(ice_station_entries, gates, tariff_window_terms, tariff_window_demand, at, self.settings)
        return DemandLimitsReview(cooling_offer_issued, cooling_offer_rejects, plant_roster_edition.marker)

    def covers(self, plant_roster_transaction, dispatcher_principal, ice_station_entries, at):
        from .eligibility import active_policy, blocked

        stored = plant_roster_transaction.edition('restrictions', at=at)
        grants, suspended = active_policy(tuple(DemandLimitsGate(**plant_roster_row) for plant_roster_row in stored.value or ()), at, dispatcher_principal)
        return {ice_station.station_ref for ice_station in ice_station_entries if ice_station.service_starts <= at < ice_station.service_ends and
                grants.intersection(ice_station.contract_readers) and not blocked(ice_station, suspended)}
