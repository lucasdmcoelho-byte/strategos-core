"""Integrated-treasury data classes."""
from __future__ import annotations

from dataclasses import astuple, dataclass
from datetime import datetime
from decimal import Decimal
import json

from .calculation_types import Config as Config, Costs as Costs, ProjectedProvision as ProjectedProvision, Scenario as Scenario, _price as _price
from .codec import _dump as _dump, _read_wire as _read_wire
from .settings import ZERO as ZERO
from .treasury_types import Allocation as Allocation, Evidence as Evidence, _money as _money, _require as _require

@dataclass(frozen=True)
class PriceCase:
    entry: Decimal
    exit: Decimal

@dataclass(frozen=True)
class Pricing:
    account: str
    asset: str
    direction: int
    evidence: Evidence
    instrument: Config
    costs: Costs | None
    ideal: PriceCase
    conservative: PriceCase
    adverse: PriceCase
    margin_per_share: Decimal
    external_quantity: int
    liquidity: int
    provision_rate: Decimal | None

    def __post_init__(self) -> None:
        for case in (self.ideal, self.conservative, self.adverse):
            if self.costs is None:
                _price(case.entry, self.instrument)
                _price(case.exit, self.instrument)
            else:
                Scenario('validacao', self.instrument, self.costs, self.direction, case.entry, case.exit)
        _money(self.margin_per_share, 'margin_per_share')
        _require(self.margin_per_share > ZERO, 'INVALID_MARGIN', self.asset)
        for number in (self.external_quantity, self.liquidity):
            _require(type(number) is int and 0 <= number <= 10**12, 'INVALID_LIMIT', self.asset)
        if self.provision_rate is not None:
            ProjectedProvision(self.evidence.id, self.provision_rate)

    def wire(self) -> str:
        return _dump((self.account, self.asset, self.direction, self.evidence, astuple(self.instrument),
                      None if self.costs is None else astuple(self.costs),
                      astuple(self.ideal), astuple(self.conservative), astuple(self.adverse),
                      self.margin_per_share, self.external_quantity, self.liquidity, self.provision_rate))

    def provision(self) -> ProjectedProvision | None:
        if self.provision_rate is None:
            return None
        return ProjectedProvision(self.evidence.id, self.provision_rate)

    @classmethod
    def from_wire(cls, text: str) -> Pricing:
        decoded = _read_wire(json.loads(text))
        assert isinstance(decoded, tuple)
        account, asset, direction, proof, instrument, costs, ideal, conservative, adverse, *remaining = decoded
        assert isinstance(instrument, tuple) and isinstance(ideal, tuple)
        assert isinstance(conservative, tuple) and isinstance(adverse, tuple)
        return cls(account, asset, direction, proof, Config(*instrument), None if costs is None else Costs(*costs),
                   PriceCase(*ideal), PriceCase(*conservative), PriceCase(*adverse), *remaining)

@dataclass(frozen=True)
class Quote:
    plan: str
    revision: int
    scenario: str
    selected: int | None
    goal: Decimal | None
    operation: str | None
    financial_version: int
    pricing_version: int | None
    calculation: object
    allocation: Allocation | None
    scenarios: tuple[object, ...]
    reasons: tuple[str, ...]
    cost_basis: str = 'LOCAL_PREMISES'
    cost_id: str | None = None
    projected_capacity: int | None = None

@dataclass(frozen=True)
class Summary:
    financial: object
    plans: tuple[object, ...]
    operations: dict[str, object]
    pending: tuple[str, ...]
    provision: object
    expired_pricing: tuple[str, ...]
    gross: Decimal | None
    net: Decimal | None
    target_today: object

@dataclass(frozen=True)
class ImportPreview:
    originals: tuple[str, ...]
    snapshot: tuple[object, ...]
    review: object

@dataclass(frozen=True)
class OpeningPreview:
    config: object
    equity: object
    base_version: int
    financial: object
    tariff_profile: str | None = None

@dataclass(frozen=True)
class GeometryPreview:
    raw: str
    message: dict[str, object]
    status: str
    previous: str | None

@dataclass(frozen=True)
class GeometryReference:
    id: str
    reference: Decimal | None
    target: Decimal | None
    source: str
    observed_at: datetime
    recorded_at: datetime
    valid_until: datetime

    def valid_at(self, instant: datetime) -> bool:
        return self.recorded_at <= instant < self.valid_until

