"""Local calculation profile."""
from dataclasses import dataclass
from decimal import Decimal

from .calculation_types import Config as Config, Costs as Costs, FixedProvision as FixedProvision, ProjectedProvision as ProjectedProvision

@dataclass(frozen=True)
class LocalProfile:
    id: str
    instrument: Config
    costs: Costs
    provision: FixedProvision | ProjectedProvision | None = None
    trade_budget: Decimal | None = None
    daily_budget: Decimal | None = None
    exposure_budget: Decimal | None = None
    margin_quantity: int | None = None
    liquidity_quantity: int | None = None

