"""Tariff profile data classes."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_CEILING, localcontext

from .calculation_types import Costs as Costs, _decimal as _decimal
from .settings import CONTEXT, REFERENCE_PRODUCTS, TARIFF_PRODUCTS as PRODUCTS
from .treasury_types import Evidence as Evidence

D = Decimal

def nonnegative(value: Decimal | str) -> Decimal:
    number = D(value) if isinstance(value, str) else value
    _decimal(number, 'tariff value')
    assert isinstance(number, Decimal)
    if number < 0:
        raise ValueError('Provide a value greater than or equal to zero.')
    return number

ACCOUNT = 'ACCOUNT_APPROVED'
TIERS = (
    ('200000', '.00500', '0', '.01800', '0'),
    ('3000000', '.00478', '.44', '.01722', '1.56'),
    ('4500000', '.00435', '13.34', '.01565', '48.66'),
    ('10000000', '.00413', '23.24', '.01487', '83.76'),
    ('30000000', '.00409', '27.24', '.01471', '99.76'),
    ('140000000', '.00376', '126.24', '.01354', '450.76'),
    ('200000000', '.00326', '826.24', '.01174', '2970.76'),
    ('300000000', '.00322', '906.24', '.01158', '3290.76'),
    ('400000000', '.00293', '1776.24', '.01057', '6320.76'),
    ('750000000', '.00283', '2176.24', '.01017', '7920.76'),
    ('Infinity', '.00250', '4651.24', '.00900', '16695.76'),
)


def rates(adtv: Decimal | str) -> tuple[Decimal, Decimal]:
    with localcontext(CONTEXT):
        amount = nonnegative(adtv)
        for upper, negotiation, n_adj, ccp, c_adj in TIERS:
            if amount <= D(upper):
                if not amount:
                    return D(negotiation) / 100, D(ccp) / 100
                return (D(negotiation) / 100 + D(n_adj) / amount,
                        D(ccp) / 100 + D(c_adj) / amount)
    raise ValueError('ADTV outside the documented tariff tiers.')


def projected_cost(identifier: str, adtv: Decimal | str, fixed: Decimal = Decimal(0)) -> Costs:
    """Conservative continuous projection for the inverse calculator's lot/tick search."""
    with localcontext(CONTEXT):
        rate = sum(rates(adtv), Decimal(0)).quantize(Decimal('.00000001'), rounding=ROUND_CEILING)
        return Costs(identifier, fixed, rate)


@dataclass(frozen=True)
class Profile:
    id: str
    b3_since: date
    genial_since: date
    rlp_reported: date

PROFILE = Profile('genial-b3-1.0.0', date(2026, 9, 1), date(2026, 6, 1), date(2026, 12, 10))

@dataclass(frozen=True)
class AccountTariff:
    evidence: Evidence
    asset: str
    direction: int
    product: str
    month: date
    adtv: Decimal | None
    brokerage_cycle: Decimal | None
    brokerage_taxes_cycle: Decimal | None
    exceptional_cycle: Decimal | None

    def __post_init__(self) -> None:
        if (type(self.evidence) is not Evidence or not self.asset.strip()
                or type(self.direction) is not int or self.direction not in (-1, 1)
                or self.product not in PRODUCTS or type(self.month) is not date or self.month.day != 1):
            raise ValueError('Provide the tariff source, asset, side, product, and competence.')
        if self.asset.startswith(('WIN', 'WDO')) or REFERENCE_PRODUCTS.get(self.asset, self.product) != self.product:
            raise ValueError('Product incompatible with the profile cash-market tariff.')
        for name in ('adtv', 'brokerage_cycle', 'brokerage_taxes_cycle', 'exceptional_cycle'):
            value = getattr(self, name)
            if value is not None:
                _decimal(value, name)

    def costing(self) -> Costs | None:
        if None in (self.adtv, self.brokerage_cycle, self.brokerage_taxes_cycle, self.exceptional_cycle):
            return None
        assert self.adtv is not None and self.brokerage_cycle is not None
        assert self.brokerage_taxes_cycle is not None and self.exceptional_cycle is not None
        with localcontext(CONTEXT):
            fixed = self.brokerage_cycle + self.brokerage_taxes_cycle + self.exceptional_cycle
        return projected_cost(f'{PROFILE.id}:{ACCOUNT}:{self.evidence.id}', self.adtv, fixed)

@dataclass(frozen=True)
class BrokerEvidence:
    source: str
    start: date
    end: date
    product: str
    channel: str
    rlp_active: bool
    eligible: bool
    # Exact amount for the scope being estimated when the billed unit is documented.
    priced_brokerage: Decimal | None = None
    taxes_due: bool | None = None

    def brokerage(self, day: date, products: set[str]) -> Decimal | None:
        if (not self.source.strip() or not self.start <= day <= self.end
                or products != {self.product}):
            return None
        if self.priced_brokerage is not None:
            return nonnegative(self.priced_brokerage)
        if self.channel in ('DMA', 'Home Broker') and self.rlp_active is True and self.eligible is True:
            return D(0)
        return None

@dataclass(frozen=True)
class Allocation:
    # One investor, account, participant and trading day per estimate.
    # Supply allocatable equivalent instruments as the same ISIN (or synthetic identifier).
    instrument: str
    product: str
    side: str
    quantity: int
    price: Decimal
    phase: str = 'regular'

@dataclass(frozen=True)
class Estimate:
    gross: Decimal
    negotiation: Decimal | None
    ccp: Decimal | None
    brokerage: Decimal | None
    broker_taxes: Decimal | None
    exceptional: Decimal | None
    first_tier: bool
    unmatched: int

    @property
    def total(self) -> Decimal | None:
        components = (self.negotiation, self.ccp, self.brokerage, self.broker_taxes, self.exceptional)
        if self.unmatched or None in components:
            return None
        known = tuple(item for item in components if item is not None)
        return sum(known, D(0))

    @property
    def after_costs(self) -> Decimal | None:
        total = self.total
        return None if total is None else self.gross - total

