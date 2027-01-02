"""Reconciliation enums and data classes."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, localcontext
from enum import Enum
from fractions import Fraction

from .settings import CONTEXT as CONTEXT, ZERO as ZERO
from .treasury_types import ConsumedLoss as ConsumedLoss, _instant as _instant, _label as _label, _money as _money, _require as _require, _utc as _utc

def _quantity(value: object) -> None:
    _require(type(value) is int and 0 < value <= 10**12, 'INVALID_QUANTITY', 'quantity')

def _cents(value: object, name: str, *, signed: bool = False) -> None:
    _money(value, name, signed=signed)
    assert isinstance(value, Decimal)
    _require((Fraction(value) * 100).denominator == 1, 'INVALID_ACCOUNTING_PRECISION', name)

def round_cents(value: Fraction) -> Decimal:
    """ROUND_HALF_UP, deciding the tie on the exact rational value."""
    _require(type(value) is Fraction, 'INVALID_INPUT', 'round_cents requires an exact ratio.')
    units = value * 100
    quotient, remainder = divmod(abs(units.numerator), units.denominator)
    rounded = quotient + int(2 * remainder >= units.denominator)
    with localcontext(CONTEXT):
        return Decimal(-rounded if units < 0 else rounded).scaleb(-2)

def _decimal_ratio(ratio: Fraction | None) -> Decimal | None:
    if ratio is None:
        return None
    with localcontext(CONTEXT):
        return Decimal(ratio.numerator) / Decimal(ratio.denominator)

def _validate_record(record: Movement | Charge | Report | Reversal) -> None:
    _label(record.id, 'id')
    _require(isinstance(record.key, PositionKey) and isinstance(record.stamp, Stamp),
             'INVALID_INPUT', 'key, stamp')
    supersedes = getattr(record, 'supersedes', None)
    if supersedes is not None:
        _label(supersedes, 'supersedes')

class MovementKind(Enum):
    ENTRY = 'ENTRY'
    REDUCTION = 'REDUCTION'

class ResultBase(Enum):
    GROSS = 'gross'
    NET = 'after_costs'

@dataclass(frozen=True)
class Stamp:
    fact_at: datetime
    competence: date
    discovered_at: datetime
    reconciled_at: datetime | None
    applied_at: datetime

    def __post_init__(self) -> None:
        _require(type(self.competence) is date, 'INVALID_INPUT', 'competence')
        clock = [self.fact_at, self.discovered_at]
        if self.reconciled_at is not None:
            clock.append(self.reconciled_at)
        clock.append(self.applied_at)
        for instant in clock:
            _instant(instant, 'stamp')
        times = [_utc(instant) for instant in clock]
        _require(times == sorted(times), 'INVALID_TIMESTAMP', 'Sequence from fact to application.')

@dataclass(frozen=True)
class PositionKey:
    account: str
    position: str
    operation: str
    side: int

    def __post_init__(self) -> None:
        for value in (self.account, self.position, self.operation):
            _label(value, 'position key')
        _require(type(self.side) is int and self.side in (-1, 1), 'INVALID_INPUT', 'side')

@dataclass(frozen=True)
class Reversal:
    id: str
    target_id: str
    key: PositionKey
    stamp: Stamp
    reason: str

    def __post_init__(self) -> None:
        _validate_record(self)
        _label(self.target_id, 'target_id')
        _label(self.reason, 'reason')
        _require(self.stamp.reconciled_at is not None, 'REVERSAL_WITHOUT_RECONCILIATION', self.id)

@dataclass(frozen=True)
class Movement:
    id: str
    economic_id: str
    key: PositionKey
    stamp: Stamp
    kind: MovementKind
    quantity: int
    price: Decimal | None
    costs_complete: bool
    eligible: bool | None = None
    fragments: tuple[int, ...] = ()
    compatible: bool = True
    supersedes: str | None = None

    def __post_init__(self) -> None:
        _validate_record(self)
        _label(self.economic_id, 'economic_id')
        _require(isinstance(self.kind, MovementKind), 'INVALID_INPUT', 'kind')
        _quantity(self.quantity)
        _money(self.price, 'price', optional=True)
        _require(self.price is None or self.price > ZERO, 'INVALID_INPUT', 'price')
        _require(type(self.costs_complete) is bool and type(self.compatible) is bool
                 and (self.eligible is None or type(self.eligible) is bool), 'INVALID_INPUT', 'flags')
        _require(type(self.fragments) is tuple, 'INVALID_INPUT', 'fragments')
        for part in self.fragments:
            _quantity(part)
        _require(not self.fragments or sum(self.fragments) == self.quantity,
                 'INVALID_QUANTITY', 'Fragment sum must match the realized quantity.')

@dataclass(frozen=True)
class CostComponent:
    id: str
    source: str
    amount: Decimal

    def __post_init__(self) -> None:
        _label(self.id, 'id')
        _label(self.source, 'source')
        amount = self.amount
        _require(type(amount) is Decimal and amount.is_finite() and amount >= ZERO,
                 'INVALID_INPUT', 'cost component')
        exponent = amount.as_tuple().exponent
        _require(isinstance(exponent, int) and -60 <= exponent <= 12 and amount.adjusted() <= 17,
                 'OUTSIDE_CALCULABLE_DOMAIN', 'cost component')

@dataclass(frozen=True)
class Charge:
    id: str
    economic_id: str | None
    key: PositionKey
    stamp: Stamp
    movement_id: str | None
    components: tuple[CostComponent, ...] | None
    confirmed_amount: Decimal | None = None
    supersedes: str | None = None

    def __post_init__(self) -> None:
        _validate_record(self)
        for name in ('economic_id', 'movement_id'):
            value = getattr(self, name)
            if value is not None:
                _label(value, name)
        if self.components is not None:
            _require(type(self.components) is tuple
                     and all(isinstance(item, CostComponent) for item in self.components),
                     'INVALID_INPUT', 'components')
            keys = {(item.source, item.id) for item in self.components}
            _require(len(keys) == len(self.components), 'DUPLICATE_SOURCE_COMPONENT', self.id)
        if self.confirmed_amount is not None:
            _cents(self.confirmed_amount, 'confirmed_amount')
            _require(self.stamp.reconciled_at is not None, 'COST_WITHOUT_RECONCILIATION', self.id)

@dataclass(frozen=True)
class Report:
    id: str
    reduction_id: str | None
    key: PositionKey
    stamp: Stamp
    quantity: int
    amount: Decimal
    base: ResultBase
    source: str
    supersedes: str | None = None

    def __post_init__(self) -> None:
        _validate_record(self)
        if self.reduction_id is not None:
            _label(self.reduction_id, 'reduction_id')
        _quantity(self.quantity)
        _cents(self.amount, 'amount', signed=True)
        _require(isinstance(self.base, ResultBase), 'INVALID_INPUT', 'base')
        _label(self.source, 'source')

JournalRecord = Movement | Charge | Report | Reversal

@dataclass(frozen=True)
class ChargeView:
    record: Charge
    original: Decimal | None
    estimated: Decimal | None
    recognized: Decimal | None
    difference: Decimal | None

@dataclass(frozen=True)
class Position:
    key: PositionKey
    entries: int
    reductions: int
    quantity: int
    average_ratio: Fraction | None
    average_price: Decimal | None
    total_entry_cost: Decimal
    exact_apportioned: Fraction
    mathematical_cost: Fraction
    posted_entry_cost: Decimal
    book_cost: Decimal
    costs_complete: bool

@dataclass(frozen=True)
class Outcome:
    economic_id: str
    key: PositionKey
    competence: date
    requested_quantity: int
    applied_quantity: int
    exit_price: Decimal | None
    gross: Decimal | None
    entry_cost: Decimal | None
    exit_cost: Decimal | None
    known_entry_cost: Decimal
    known_exit_cost: Decimal
    calculated_net: Decimal | None
    reported: Report | None
    reconciled_net: Decimal | None
    status: str
    eligible: bool | None
    reasons: tuple[str, ...]

@dataclass(frozen=True)
class Adjustment:
    economic_id: str
    competence: date
    before: Outcome | None
    after: Outcome | None
    delta_net: Decimal | None
    source_ids: tuple[str, ...]

@dataclass(frozen=True)
class Reconciliation:
    account: str
    as_of: datetime
    history: tuple[JournalRecord, ...]
    positions: tuple[Position, ...]
    outcomes: tuple[Outcome, ...]
    charges: tuple[ChargeView, ...]
    pending: tuple[str, ...]
    unallocated_competences: tuple[date, ...]

    def risk_inputs(self, operational_day: date) -> tuple[tuple[ConsumedLoss, ...], tuple[str, ...]]:
        with localcontext(CONTEXT):
            losses = tuple(ConsumedLoss(item.economic_id, item.key.operation, item.reconciled_net.copy_abs())
                           for item in self.outcomes if item.competence == operational_day
                           and item.reconciled_net is not None and item.reconciled_net < ZERO)
        return losses, self.pending

    def adjustments_since(self, previous: Reconciliation) -> tuple[Adjustment, ...]:
        _require(self.account == previous.account and _utc(self.as_of) >= _utc(previous.as_of),
                 'INCOMPATIBLE_SNAPSHOTS', self.account)
        cutoff = _utc(previous.as_of)
        at_cutoff = tuple(item for item in self.history if _utc(item.stamp.applied_at) <= cutoff)
        _require(at_cutoff == previous.history
                 and self.history[:len(previous.history)] == previous.history
                 and (bool(previous.history) or not self.history),
                 'HISTORY_WITHOUT_CONTINUITY', self.account)
        before = {item.economic_id: item for item in previous.outcomes}
        after = {item.economic_id: item for item in self.outcomes}
        ids = {item.id for item in previous.history}
        sources = tuple(item.id for item in self.history if item.id not in ids)
        changes = []
        with localcontext(CONTEXT):
            for identifier in dict.fromkeys((*before, *after)):
                old, new = before.get(identifier), after.get(identifier)
                if old == new:
                    continue
                old_net = old.reconciled_net if old else ZERO
                new_net = new.reconciled_net if new else ZERO
                delta = None if old_net is None or new_net is None else new_net - old_net
                chosen = new or old
                assert chosen is not None
                changes.append(Adjustment(identifier, chosen.competence, old, new, delta, sources))
        return tuple(changes)

