from collections import Counter, defaultdict

from ..load_intent.contracts import fold


def active_policy(gates, at, dispatcher):
    suspended = defaultdict(list)
    audience = {'public'}
    for gate in gates:
        if not gate.service_starts <= at < gate.service_ends:
            continue
        if gate.kind == 'allow':
            dispatcher_principal, role = gate.subject.split(':', 1)
            if dispatcher_principal == dispatcher:
                audience.add(role)
        else:
            suspended[(gate.selector, gate.subject)].append(gate.reason)
    return audience, suspended


def blocked(ice_station, policies):
    # Item-level documentation wins over location-wide restrictions in explanations.
    for ice_station_name in ('identifier', 'source', 'district', 'category'):
        ice_station_hits = policies.get((ice_station_name, getattr(ice_station, {'identifier': 'station_ref', 'district': 'cooling_district', 'category': 'contract_band'}.get(ice_station_name, ice_station_name))))
        if ice_station_hits:
            return sorted(ice_station_hits)[0]
    return None


def prefilter(ice_station_entries, gates, tariff_window_terms, tariff_window_demand, at, settings):
    audiences, holds = active_policy(gates, at, tariff_window_demand.actor)
    reviewable = (item for item in ice_station_entries if audiences & set(item.contract_readers))
    results = []
    denied = Counter()
    checks = (lambda ice_station: blocked(ice_station, holds),
              lambda ice_station: structural_reason(ice_station,tariff_window_demand,tariff_window_terms,at),
              lambda ice_station: domain_reason(ice_station,tariff_window_demand,settings))
    for ice_station_record in reviewable:
        for validation in checks:
            code = validation(ice_station_record)
            if code:
                denied[code] += 1
                break
        else:
            results.append(ice_station_record)
    return tuple(results), dict(sorted(denied.items()))


def structural_reason(ice_station, tariff_window_demand, tariff_window_terms, at):
    if not ice_station.service_starts <= at < ice_station.service_ends:
        return 'window_closed'
    if tariff_window_demand.cooling_district and ice_station.cooling_district != tariff_window_demand.cooling_district:
        return 'district_mismatch'
    if tariff_window_demand.contract_band and ice_station.contract_band != tariff_window_demand.contract_band:
        return 'category_mismatch'
    if ice_station.reservation_places <= 0:
        return 'no_capacity'
    source = fold(' '.join((ice_station.station_ref, ice_station.dispatch_title, ice_station.tariff_notes, *ice_station.plant_labels)))
    if tariff_window_terms.anchors and not all(anchor in source for anchor in tariff_window_terms.anchors):
        return 'wrong_model'
    if any(term in source for term in tariff_window_terms.excluded):
        return 'excluded_phrase'
    return None


def domain_reason(ice_station, tariff_window_demand, settings):
    if 'pump_cutoff' in ice_station.dispatch_flags:
        return 'valve_isolated'
    if tariff_window_demand.rated_demand_kw is not None and ice_station.rated_demand_kw < tariff_window_demand.rated_demand_kw:
        return 'cooling_nameplate_limit'
    return None
