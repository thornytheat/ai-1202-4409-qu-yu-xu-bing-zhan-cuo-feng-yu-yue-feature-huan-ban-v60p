from dataclasses import dataclass

from ..storage import Problem, as_object, key, number, whole

LABEL = 'surplus_kw'
CURRENT = 'kW'
LEGACY = 'W'


@dataclass(frozen=True)
class CapacityBridgeObservation:
    station_ref: str
    sampled: int
    received: int
    schema: int
    unit: str
    value: float
    origin: str

    @classmethod
    def read(cls, raw):
        plant_roster_row = as_object(raw, 'observation')
        if plant_roster_row.get('field') != LABEL:
            raise Problem('unknown_feature', LABEL)
        sampled = whole(plant_roster_row.get('sampled'), 'sampled')
        received = whole(plant_roster_row.get('received'), 'received')
        if received < sampled:
            raise Problem('observation_clock_order', 'received before sampling')
        unit = key(plant_roster_row.get('unit'), 'unit')
        schema = whole(plant_roster_row.get('schema'), 'schema', 1, 100)
        wattage_value = number(plant_roster_row.get('value'), 'value')
        return cls(key(plant_roster_row.get('identifier'), 'identifier'), sampled, received,
                   schema, unit, wattage_value, key(plant_roster_row.get('origin'), 'origin'))

    @property
    def unique_key(self):
        return self.station_ref, self.sampled, self.received, self.schema, self.origin


@dataclass(frozen=True)
class CapacityBridgeFeature:
    value: float
    source: str
    age: int | None
    reason: str | None
    observations: tuple[tuple[str, int], ...] = ()

    def describe(self):
        return {'field': LABEL, 'value': self.value, 'unit': CURRENT, 'source': self.source,
                'age': self.age, 'reason': self.reason, 'observations': self.observations}
