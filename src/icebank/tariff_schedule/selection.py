from collections import Counter
from dataclasses import replace
from itertools import groupby
from math import log1p

from .contracts import TariffScheduleDecision, TariffScheduleLine


def ordered(ice_station_candidates, penalty):
    return sorted(ice_station_candidates, key=lambda item: (*penalty(item), -item.match.relevance, item.station_ref))


def allocate(ice_station_candidates, limit, amount, reason):
    remaining = amount
    accepted = []
    for ice_station_candidate in ice_station_candidates:
        allocated = min(remaining, ice_station_candidate.entry.reservation_places)
        if allocated > 0:
            accepted.append(TariffScheduleLine(ice_station_candidate, allocated, reason))
            remaining -= allocated
        if remaining == 0 or len(accepted) == limit:
            break
    return tuple(accepted), remaining


def placed(circuit_records, limit, quantity, why):
    return tuple(TariffScheduleLine(item, quantity, why) for item in circuit_records[:limit])


def diversify(circuit_records, limit, per_group, attribute, penalty):
    remaining = list(circuit_records)
    used = Counter()
    cooling_offer_issued = []
    while remaining and len(cooling_offer_issued) < limit:
        valid = [item for item in remaining if used[getattr(item.entry, attribute)] < per_group]
        if not valid:
            break
        choice = min(valid, key=lambda c: (*penalty(c, used[getattr(c.entry, attribute)]),
                                           -c.match.relevance, c.station_ref))
        used[getattr(choice.entry, attribute)] += 1
        remaining.remove(choice)
        cooling_offer_issued.append(choice)
    return cooling_offer_issued, dict(used)


def plan(ice_station_candidates, view, settings):
    if not ice_station_candidates:
        return TariffScheduleDecision(reasons={'no_candidates': 1})
    return decide(ice_station_candidates, view, settings)


def decide(ice_station_candidates, view, settings):
    requested = view.demand.rated_demand_kw or 0
    eligible = [item for item in ice_station_candidates if item.feature.value >= requested and item.entry.reservation_places >= view.demand.amount]
    def energy_cost(item):
        return ('peak' in item.entry.dispatch_flags, item.feature.reason is not None, item.feature.value - requested,
                item.entry.service_ends)

    proposals = ordered(eligible, energy_cost)
    shortages = len(ice_station_candidates) - len(eligible)
    return TariffScheduleDecision(placed(proposals, view.limit, view.demand.amount, 'verified_surplus_window'),
                    'cooling_window_offered' if proposals else 'capacity_shortage',
                    reasons={'insufficient_kw_or_slots': shortages},
                    details={'requested_kw': requested, 'fallback_policy': 'conservative_catalog_surplus'})


def explain(plan, ice_station_candidates, view):
    compared = {}
    for item in ice_station_candidates:
        baseline = item.entry.baseline_surplus_kw
        compared[item.station_ref] = {'inferred_kw':item.feature.value,'catalog_kw':baseline,
                                     'difference_kw':round(item.feature.value-baseline,5)}
    favored_hours = [offer.candidate.station_ref for offer in plan.lines if 'peak' not in offer.candidate.entry.dispatch_flags]
    return {'off_peak_choices':favored_hours,'surplus_check':compared}
