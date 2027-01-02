"""Tax provision data classes."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from .reconciliation_types import _cents as _cents
from .treasury_types import _label as _label, _money as _money, _require as _require, _unique as _unique

@dataclass(frozen=True)
class TaxEvidence:
    id: str
    source: str
    amount: Decimal

    def __post_init__(self) -> None:
        _label(self.id, 'id')
        _label(self.source, 'source')
        _cents(self.amount, 'amount')

@dataclass(frozen=True)
class TaxPolicy:
    id: str
    version: str
    account: str
    month: date
    rate: Decimal | None
    documented_losses: tuple[TaxEvidence, ...] | None
    confirmed_irrf: tuple[TaxEvidence, ...] | None
    coverage_complete: bool
    tax_reported: TaxEvidence | None = None

    def __post_init__(self) -> None:
        for name in ('id', 'version', 'account'):
            _label(getattr(self, name), name)
        _require(type(self.month) is date and self.month.day == 1, 'INVALID_COMPETENCE', 'month')
        _money(self.rate, 'rate', optional=True)
        _require(self.rate is None or self.rate <= 1, 'INVALID_INPUT', 'rate')
        _require(type(self.coverage_complete) is bool, 'INVALID_INPUT', 'coverage_complete')
        for group in (self.documented_losses, self.confirmed_irrf):
            if group is not None:
                _require(type(group) is tuple and all(isinstance(item, TaxEvidence) for item in group),
                         'INVALID_INPUT', 'tax evidence')
                _unique(group, 'id')
        _require(self.tax_reported is None or isinstance(self.tax_reported, TaxEvidence),
                 'INVALID_INPUT', 'tax_reported')

@dataclass(frozen=True)
class DailyTarget:
    competence: date
    net: Decimal | None
    eligible_net: Decimal | None
    estimated_tax: Decimal | None
    positive_charge: Decimal | None
    release: Decimal | None
    for_target: Decimal | None

@dataclass(frozen=True)
class MonthlyProvision:
    policy: TaxPolicy
    days: tuple[DailyTarget, ...]
    net: Decimal | None
    eligible_net: Decimal | None
    prior_losses: Decimal | None
    taxable_base: Decimal | None
    estimated_tax: Decimal | None
    irrf: Decimal | None
    additional_provision: Decimal | None
    month_after_provision: Decimal | None
    tax_reported: TaxEvidence | None
    reasons: tuple[str, ...]

