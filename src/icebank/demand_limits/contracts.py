from dataclasses import dataclass

from ..storage import Problem, as_object, key, many, number, whole


@dataclass(frozen=True)
class DemandLimitsGate:
    selector: str
    subject: str
    kind: str
    service_starts: int
    service_ends: int
    reason: str

    @classmethod
    def read(cls, raw):
        plant_roster_row = as_object(raw, 'restriction')
        selector = plant_roster_row.get('selector')
        kind = plant_roster_row.get('kind')
        if selector not in ('identifier', 'source', 'district', 'category', 'audience'):
            raise Problem('unknown_selector', 'restriction selector is not recognized')
        if (kind not in ('suspend', 'allow') or (selector == 'audience') != (kind == 'allow')):
            raise Problem('unknown_rule', 'allow rules require audience and suspension requires a catalog selector')
        opens = whole(plant_roster_row.get('opens'), 'opens')
        closes = whole(plant_roster_row.get('closes'), 'closes')
        if opens >= closes:
            raise Problem('invalid_window', 'restriction must have a positive interval')
        return cls(selector, key(plant_roster_row.get('subject'), 'subject'), kind, opens, closes,
                   key(plant_roster_row.get('reason'), 'reason'))


@dataclass(frozen=True)
class DemandLimitsDemand:
    cooling_district: str | None
    contract_band: str | None
    amount: int
    rated_demand_kw: float | None
    actor: str

    @classmethod
    def read(cls, raw, dispatcher):
        district = key(raw['district'], 'district') if 'district' in raw else None
        category = key(raw['category'], 'category') if 'category' in raw else None
        amount = whole(raw.get('amount', 1), 'amount', 1, 100_000)
        measure = number(raw['demand_kw'], 'demand_kw') if 'demand_kw' in raw else None
        return cls(district, category, amount, measure, dispatcher)


@dataclass(frozen=True)
class DemandLimitsReview:
    accepted: tuple
    reasons: dict[str, int]
    edition: dict
