from collections import Counter
from dataclasses import replace
from itertools import groupby
from math import log1p

from ..experiments.contracts import (
    BASELINE_VARIANT,
    EXPERIMENT_NAME,
    ORDER_MARGIN_FIRST,
    ORDER_VALLEY_FIRST,
)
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


def valley_first_penalty(item, requested):
    # 方案一/生产基线：谷电（无 peak 标记）班次优先，实测信号优先于目录兜底，
    # 再按相对需求的富余、服务截止时间稳定排序。
    margin = item.feature.value - requested
    return ('peak' in item.entry.dispatch_flags, item.feature.reason is not None,
            margin, item.entry.service_ends)


def margin_first_penalty(item, requested):
    # 方案二：富余裕量越大越优先，保证加报负荷下的供冷保障；谷电标记仅作次级键。
    margin = item.feature.value - requested
    return (item.feature.reason is not None, -margin,
            'peak' in item.entry.dispatch_flags, item.entry.service_ends)


PENALTIES = {
    ORDER_VALLEY_FIRST: valley_first_penalty,
    ORDER_MARGIN_FIRST: margin_first_penalty,
}


def resolve_order(control):
    order = (control or {}).get('order') or ORDER_VALLEY_FIRST
    return order if order in PENALTIES else ORDER_VALLEY_FIRST


def routing_view(control, order):
    """The receipt-visible record of which shift ordering actually produced the list."""
    control = control or {}
    routing = {'name': control.get('name') or EXPERIMENT_NAME,
               'variant': control.get('variant') or BASELINE_VARIANT,
               'order': order,
               'basis': control.get('basis') or 'default_ordering'}
    if control.get('label'):
        routing['label'] = control['label']
    if control.get('bucket') is not None:
        routing['bucket'] = control['bucket']
    if control.get('active') is not None:
        routing['active'] = bool(control['active'])
    return routing


def plan(ice_station_candidates, view, settings):
    if not ice_station_candidates:
        # Even an empty result records which ordering was assigned, so the
        # receipt always states the scheme the request was evaluated under.
        control = dict(getattr(view, 'control', None) or {})
        order = resolve_order(control)
        return TariffScheduleDecision(reasons={'no_candidates': 1},
                                      details={'routing': routing_view(control, order)})
    return decide(ice_station_candidates, view, settings)


def decide(ice_station_candidates, view, settings):
    requested = view.demand.rated_demand_kw or 0
    eligible = [item for item in ice_station_candidates if item.feature.value >= requested and item.entry.reservation_places >= view.demand.amount]
    control = dict(getattr(view, 'control', None) or {})
    order = resolve_order(control)
    penalty = lambda item: PENALTIES[order](item, requested)

    proposals = ordered(eligible, penalty)
    shortages = len(ice_station_candidates) - len(eligible)
    routing = routing_view(control, order)
    return TariffScheduleDecision(placed(proposals, view.limit, view.demand.amount, 'verified_surplus_window'),
                    'cooling_window_offered' if proposals else 'capacity_shortage',
                    reasons={'insufficient_kw_or_slots': shortages},
                    details={'requested_kw': requested, 'fallback_policy': 'conservative_catalog_surplus',
                             'routing': routing})


def explain(plan, ice_station_candidates, view):
    compared = {}
    for item in ice_station_candidates:
        baseline = item.entry.baseline_surplus_kw
        compared[item.station_ref] = {'inferred_kw':item.feature.value,'catalog_kw':baseline,
                                     'difference_kw':round(item.feature.value-baseline,5)}
    favored_hours = [offer.candidate.station_ref for offer in plan.lines if 'peak' not in offer.candidate.entry.dispatch_flags]
    return {'off_peak_choices':favored_hours,'surplus_check':compared}
