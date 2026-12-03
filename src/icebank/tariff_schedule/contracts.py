from dataclasses import dataclass, field


@dataclass(frozen=True)
class TariffScheduleCandidate:
    entry: object
    match: object
    feature: object

    @property
    def station_ref(self):
        return self.entry.station_ref


@dataclass(frozen=True)
class TariffScheduleLine:
    candidate: TariffScheduleCandidate
    quantity: int
    reason: str

    def describe(self):
        ice_station_record = self.candidate.entry
        return {'identifier': ice_station_record.station_ref, 'title': ice_station_record.dispatch_title, 'source': ice_station_record.source,
                'district': ice_station_record.cooling_district, 'category': ice_station_record.contract_band, 'quantity': self.quantity,
                'reason': self.reason, 'capacity': ice_station_record.reservation_places, 'demand_kw': ice_station_record.rated_demand_kw,
                'until': ice_station_record.service_ends, 'signals': self.candidate.feature.describe(),
                'retrieval': self.candidate.match.describe()}


@dataclass(frozen=True)
class TariffScheduleDecision:
    lines: tuple[TariffScheduleLine, ...] = ()
    status: str = 'no_match'
    reasons: dict = field(default_factory=dict)
    details: dict = field(default_factory=dict)

    def describe(self):
        return {'status': self.status, 'items': [line.describe() for line in self.lines],
                'reason_counts': self.reasons, **self.details}


@dataclass(frozen=True)
class TariffScheduleDecisionInput:
    query: object
    demand: object
    at: int
    limit: int
    subject: str
    as_of_receipt: str
    events: tuple[dict, ...]
    control: dict
