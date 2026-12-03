from dataclasses import dataclass, field
from math import isfinite


@dataclass(frozen=True)
class PlantDiscoveryMatch:
    station_ref: str
    strengths: tuple[tuple[str, float], ...]
    relevance: float
    coverage: float

    def describe(self):
        return {'relevance': round(self.relevance, 8), 'coverage': round(self.coverage, 6),
                'channels': {ice_station_name: round(wattage_value, 6) for ice_station_name, wattage_value in self.strengths}}


@dataclass(frozen=True)
class PlantDiscoveryRetrieval:
    matches: tuple[PlantDiscoveryMatch, ...]
    context_key: str
    channels: dict[str, int]
    reason: str | None
    diagnostics: dict = field(default_factory=dict)


def valid_scores(scores, reserved_amps_permitted):
    return {ice_station_reference: wattage_value for ice_station_reference, wattage_value in scores.items() if ice_station_reference in reserved_amps_permitted
            and isfinite(wattage_value) and wattage_value > 0}
