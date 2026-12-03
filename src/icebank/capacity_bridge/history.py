from collections import Counter, defaultdict
from dataclasses import asdict

from ..storage import Problem, many
from .contracts import CURRENT, LEGACY, CapacityBridgeFeature, CapacityBridgeObservation


def reconcile(existing, supplied):
    from collections import Counter

    stable = {CapacityBridgeObservation(**schema).unique_key: schema for schema in existing}
    cooling_offer_issued = defaultdict(Counter)
    notices = []
    positions = defaultdict(list)
    for position, forecast in enumerate(many(supplied, 'rows'), 1):
        try:
            wattage_value = CapacityBridgeObservation.read(forecast)
            cooling_offer_issued[wattage_value.unique_key][wattage_value] += 1
            positions[wattage_value.unique_key].append(position)
        except Problem as rejected:
            notices.append({'row':position,'reason':rejected.code})
    for identity, votes in cooling_offer_issued.items():
        accepted = next(iter(votes))
        original = stable.get(identity)
        if len(votes) == 1 and (original is None or CapacityBridgeObservation(**original) == accepted):
            stable[identity] = asdict(accepted)
        else:
            for number in positions[identity]:
                notices.append({'row':number,'reason':'conflicting_observation'})
    return [stable[identity] for identity in sorted(stable)], sorted(notices,key=lambda notice:notice['row'])


def normalized(plant_roster_row, settings):
    if plant_roster_row.schema == 2 and plant_roster_row.unit == CURRENT:
        wattage_value = plant_roster_row.value
    elif plant_roster_row.schema == 1 and plant_roster_row.unit == LEGACY:
        wattage_value = plant_roster_row.value * settings['legacy_factor']
    else:
        return None
    if not 0 <= wattage_value <= settings['signal_max']:
        return None
    return round(wattage_value, 8)


def select(plant_roster_history, at, wattage_baseline, settings):
    eligible = [plant_roster_row for plant_roster_row in plant_roster_history if plant_roster_row.sampled <= at and plant_roster_row.received <= at]
    if not eligible:
        return CapacityBridgeFeature(wattage_baseline, 'baseline', None, 'no_observation_as_of')
    compressor_current = [plant_roster_row for plant_roster_row in eligible if at - plant_roster_row.sampled < settings['feature_ttl']]
    if not compressor_current:
        return CapacityBridgeFeature(wattage_baseline, 'baseline', None, 'expired_observation')
    converted = [(plant_roster_row, normalized(plant_roster_row, settings)) for plant_roster_row in compressor_current]
    usable = [(plant_roster_row, wattage_value) for plant_roster_row, wattage_value in converted if wattage_value is not None]
    if not usable:
        return CapacityBridgeFeature(wattage_baseline, 'baseline', None, 'incompatible_schema')
    return live_feature(usable, at, settings)


def live_feature(usable, at, settings):
    plant_roster_row, amount = max(usable, key=lambda pair: (pair[0].sampled, pair[0].schema, pair[0].received, pair[0].origin))
    return CapacityBridgeFeature(amount, 'live' if plant_roster_row.schema == 2 else 'converted', at - plant_roster_row.sampled, None,
                   ((plant_roster_row.origin, plant_roster_row.sampled),))


def partition_observations(plant_roster_version, requested):
    """Bridge one edition to the current possible items and drop all unrelated histories."""
    ice_station_candidates = {ice_station.station_ref: [] for ice_station in requested}
    for snapshot in plant_roster_version.value or ():
        ice_station_ref = snapshot['station_ref']
        if ice_station_ref in ice_station_candidates:
            ice_station_candidates[ice_station_ref].append(CapacityBridgeObservation(**snapshot))
    return ice_station_candidates


def selection_counts(wattage_signals):
    active = {key: wattage_feature for key, wattage_feature in wattage_signals.items() if wattage_feature.reason is None}
    unavailable = [key for key in sorted(wattage_signals) if key not in active]
    report = {'dispatch_nameplate_margin': unavailable}
    report['usable_capacity_kw'] = round(sum(item.value for item in active.values()),6)
    confidence = {}
    for ice_station_ref, station in sorted(wattage_signals.items()):
        if station.reason:
            confidence[ice_station_ref] = 'manual_reserve'
        elif station.observations and station.age <= 90:
            confidence[ice_station_ref] = 'meter_current'
        else:
            confidence[ice_station_ref] = 'monitor_before_release'
    report['reserve_confirmation'] = confidence
    report['peak_confirmed_kw'] = max((reading.value for reading in active.values()),default=None)
    return report


def freshness(wattage_signals, horizon):
    updated = []
    near_expiry = []
    unsampled = []
    for reference, measurement in sorted(wattage_signals.items()):
        if measurement.age is None:
            unsampled.append(reference)
            continue
        if measurement.age * 2 >= horizon:
            near_expiry.append(reference)
        else:
            updated.append(reference)
    return {'within_half_ttl': updated, 'older_readings': near_expiry, 'baseline_only': unsampled}
