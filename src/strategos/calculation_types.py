"""Calculation data classes and input validators."""
from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import NoReturn

from .settings import (
    CALCULATION_ID_MAX as CALCULATION_ID_MAX,
    CALCULATION_QUANTITY_MAX as CALCULATION_QUANTITY_MAX,
    CONTEXT as CONTEXT,
    DECIMAL_ADJUSTED_MAX as DECIMAL_ADJUSTED_MAX,
    DECIMAL_DIGIT_LIMIT as DECIMAL_DIGIT_LIMIT,
    DECIMAL_EXPONENT_MAX as DECIMAL_EXPONENT_MAX,
    DECIMAL_EXPONENT_MIN as DECIMAL_EXPONENT_MIN,
)


class CalculationError(ValueError):
    """Stable machine-readable code, with human-readable detail."""

    def __init__(self, code: str, detail: str) -> None:
        self.code = code
        super().__init__(f'{code}:{detail}')


def _fail(code: str, detail: str) -> NoReturn:
    raise CalculationError(code, detail)


def _id(value: object) -> None:
    if type(value) is not str or not value.strip() or len(value) > CALCULATION_ID_MAX:
        _fail('INVALID_INPUT', 'id')


def _decimal(value: object, name: str, positive: bool = False) -> None:
    if type(value) is not Decimal or not value.is_finite():
        _fail('INVALID_INPUT', name + ' requires finite Decimal')
    parts = value.as_tuple()
    exponent = parts.exponent
    if not isinstance(exponent, int):
        _fail('OUTSIDE_CALCULABLE_DOMAIN', name)
    if (len(parts.digits) > DECIMAL_DIGIT_LIMIT
            or not DECIMAL_EXPONENT_MIN <= exponent <= DECIMAL_EXPONENT_MAX
            or value.adjusted() > DECIMAL_ADJUSTED_MAX):
        _fail('OUTSIDE_CALCULABLE_DOMAIN', name)
    if value < 0 or (positive and value == 0):
        _fail('INVALID_INPUT', name)


def _integer(value: object, name: str, minimum: int = 1) -> None:
    if type(value) is not int or not minimum <= value <= CALCULATION_QUANTITY_MAX:
        _fail('INVALID_INPUT', name)


def _price(value: object, config: 'Config') -> None:
    _decimal(value, 'price', positive=True)
    assert isinstance(value, Decimal)
    with localcontext(CONTEXT):
        if value % config.tick:
            _fail('PRICE_OFF_GRID', 'price')
        if value > config.max_price:
            _fail('OUTSIDE_CALCULABLE_DOMAIN', 'price')


def _quantity(value: object, config: 'Config') -> None:
    _integer(value, 'quantity')
    assert isinstance(value, int)
    if value % config.lot:
        _fail('QUANTITY_OFF_GRID', 'quantity')
    if value > config.max_quantity:
        _fail('OUTSIDE_CALCULABLE_DOMAIN', 'quantity')


@dataclass(frozen=True)
class Config:
    id: str
    lot: int
    tick: Decimal
    max_quantity: int
    max_price: Decimal

    def __post_init__(self) -> None:
        _id(self.id)
        _integer(self.lot, 'lot')
        _decimal(self.tick, 'tick', positive=True)
        _integer(self.max_quantity, 'max_quantity', minimum=self.lot)
        _price(self.max_price, self)


@dataclass(frozen=True)
class Costs:
    id: str
    fixed: Decimal
    bilateral_rate: Decimal

    def __post_init__(self) -> None:
        _id(self.id)
        _decimal(self.fixed, 'fixed')
        _decimal(self.bilateral_rate, 'bilateral_rate')
        if self.bilateral_rate >= 1:
            _fail('INVALID_INPUT', 'bilateral_rate must be below 1')


@dataclass(frozen=True)
class Scenario:
    id: str
    config: Config
    costs: Costs
    direction: int
    entry: Decimal
    exit: Decimal

    def __post_init__(self) -> None:
        _id(self.id)
        if type(self.config) is not Config or type(self.costs) is not Costs:
            _fail('INVALID_INPUT', 'config and costs')
        if type(self.direction) is not int or self.direction not in (1, -1):
            _fail('INVALID_INPUT', 'direction')
        _price(self.entry, self.config)
        _price(self.exit, self.config)


@dataclass(frozen=True)
class Result:
    schema_version: str
    scenario_id: str
    config_ids: tuple[str | None, ...]
    quantity: int
    B: Decimal
    C: Decimal
    N: Decimal
    delta_T: Decimal | None
    L: Decimal | None
    reason: str | None


@dataclass(frozen=True)
class FixedProvision:
    """Explicit constant variation across the candidates of a simulation."""
    id: str
    delta: Decimal

    def __post_init__(self) -> None:
        _id(self.id)
        if type(self.delta) is not Decimal:
            _fail('INVALID_INPUT', 'provision.delta requires finite Decimal')
        _decimal(self.delta.copy_abs(), 'provision.delta')

    def amount(self, net: Decimal) -> Decimal:
        return self.delta


@dataclass(frozen=True)
class ProjectedProvision:
    id: str
    rate: Decimal

    def __post_init__(self) -> None:
        _id(self.id)
        _decimal(self.rate, 'provision.rate')
        if self.rate >= 1:
            _fail('INVALID_INPUT', 'provision.rate')

    def amount(self, net: Decimal) -> Decimal:
        return max(Decimal(0), net) * self.rate


Provision = FixedProvision | ProjectedProvision


@dataclass(frozen=True)
class ObjectiveResult:
    status: str
    reason: str | None = None
    required_quantity: int | None = None
    calculation: Result | None = None


@dataclass(frozen=True)
class DisplacementResult:
    status: str
    reason: str | None = None
    displacement: Decimal | None = None
    exit_price: Decimal | None = None
    calculation: Result | None = None


@dataclass(frozen=True)
class RiskResult:
    status: str
    reason: str | None = None
    risk_quantity: int | None = None
    estimated_loss: Decimal | None = None


@dataclass(frozen=True)
class CapitalResult:
    status: str
    reasons: tuple[str, ...]
    risk_quantity: int | None
    exposure_quantity: int | None
    margin_quantity: int | None
    liquidity_quantity: int | None
    required_quantity: int | None
    admissible_quantity: int | None
    selected_quantity: int | None
    objective_status: str | None
    objective_reason: str | None
    selection_status: str | None
    calculation: Result | None
