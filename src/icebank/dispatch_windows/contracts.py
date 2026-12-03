from dataclasses import dataclass

from ..storage import Problem, as_object, key, many, number, whole

MEASURE = 'demand_kw'


def words(plant_roster_row, field, default=None):
    supplied = plant_roster_row.get(field, [] if default is None else default)
    return tuple(sorted({key(wattage_value, field) for wattage_value in many(supplied, field, 64)}))


@dataclass(frozen=True)
class DispatchWindowsEntry:
    station_ref: str
    dispatch_title: str
    tariff_notes: str
    source: str
    cooling_district: str
    contract_band: str
    plant_labels: tuple[str, ...]
    contract_readers: tuple[str, ...]
    service_starts: int
    service_ends: int
    reservation_places: int
    rated_demand_kw: float
    baseline_surplus_kw: float
    meter_quality: float
    dispatch_flags: tuple[str, ...]
    utility_partner: str

    @classmethod
    def read(cls, raw):
        plant_roster_row = as_object(raw, 'catalog entry')
        opens = whole(plant_roster_row.get('opens'), 'opens')
        closes = whole(plant_roster_row.get('closes'), 'closes')
        if closes <= opens:
            raise Problem('invalid_window', 'entry closes must be after opens')
        return cls(
            station_ref=key(plant_roster_row.get('identifier'), 'identifier'), dispatch_title=key(plant_roster_row.get('title'), 'title', 240),
            tariff_notes=key(plant_roster_row.get('detail'), 'detail', 3000), source=key(plant_roster_row.get('source'), 'source'),
            cooling_district=key(plant_roster_row.get('district'), 'district'), contract_band=key(plant_roster_row.get('category'), 'category'),
            plant_labels=words(plant_roster_row, 'tags'), contract_readers=words(plant_roster_row, 'audience', ['public']),
            service_starts=opens, service_ends=closes, reservation_places=whole(plant_roster_row.get('capacity'), 'capacity', 0, 1_000_000),
            rated_demand_kw=number(plant_roster_row.get(MEASURE), MEASURE), baseline_surplus_kw=number(plant_roster_row.get('fallback'), 'fallback'),
            meter_quality=number(plant_roster_row.get('quality'), 'quality', 0.0, 1.0), dispatch_flags=words(plant_roster_row, 'flags'),
            utility_partner=key(plant_roster_row.get('partner', plant_roster_row.get('source')), 'partner'),
        )

    @classmethod
    def from_snapshot(cls, plant_roster_row):
        return cls(**(plant_roster_row | {field: tuple(plant_roster_row[field]) for field in ('plant_labels', 'contract_readers', 'dispatch_flags')}))


@dataclass(frozen=True)
class DispatchWindowsChange:
    row: int
    station_ref: str
    sequence: int
    entry: DispatchWindowsEntry | None
