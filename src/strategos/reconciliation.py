"""Pure reconciliation over an immutable, explicitly supplied history."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal, localcontext
from fractions import Fraction

from .reconciliation_types import (
    Adjustment as Adjustment,
    Charge as Charge,
    ChargeView as ChargeView,
    CostComponent as CostComponent,
    Movement as Movement,
    MovementKind as MovementKind,
    Outcome as Outcome,
    Position as Position,
    PositionKey as PositionKey,
    Reconciliation as Reconciliation,
    Reversal as Reversal,
    Report as Report,
    ResultBase as ResultBase,
    Stamp as Stamp,
    JournalRecord as JournalRecord,
    _cents as _cents,
    _decimal_ratio as _decimal_ratio,
    _quantity as _quantity,
    _validate_record as _validate_record,
    round_cents as round_cents,
)
from .settings import CONTEXT as CONTEXT, ZERO as ZERO
from .treasury_types import ConsumedLoss as ConsumedLoss, TreasuryError as TreasuryError, _instant as _instant, _label as _label, _money as _money, _require as _require, _utc as _utc


def normalize_charge(record: Charge) -> ChargeView:
    with localcontext(CONTEXT):
        exact = None if record.components is None else sum((Fraction(item.amount) for item in record.components),
                                                            Fraction(0))
        original = _decimal_ratio(exact)
        estimated = None if exact is None else round_cents(exact)
        recognized = None
        if record.economic_id is not None and record.movement_id is not None and record.stamp.reconciled_at is not None:
            recognized = estimated if record.confirmed_amount is None else record.confirmed_amount
        difference = (None if record.confirmed_amount is None or recognized is None or estimated is None
                      else recognized - estimated)
    return ChargeView(record, original, estimated, recognized, difference)


def _economic_id(record: Movement | Charge | Report) -> str | None:
    return record.reduction_id if isinstance(record, Report) else record.economic_id


def _source_components(record: Movement | Charge | Report) -> set[tuple[str, str, str]]:
    if isinstance(record, Charge):
        return {(record.key.account, part.source, part.id) for part in record.components or ()}
    return set()


def _check_revision(record: Movement | Charge | Report, prior: Movement | Charge | Report) -> None:
    _require(type(record) is type(prior) and record.key == prior.key
             and record.stamp.competence == prior.stamp.competence
             and _utc(record.stamp.applied_at) >= _utc(prior.stamp.applied_at),
             'INCOHERENT_CORRECTION', record.id)
    identity = _economic_id(prior)
    _require(identity is None or identity == _economic_id(record), 'INCOHERENT_CORRECTION', record.id)
    if isinstance(record, Movement):
        assert isinstance(prior, Movement)
        _require(record.kind is prior.kind, 'INCOHERENT_CORRECTION', record.id)
    if isinstance(record, Charge):
        assert isinstance(prior, Charge)
        _require(prior.movement_id is None or prior.movement_id == record.movement_id,
                 'INCOHERENT_CORRECTION', record.id)


def _effective(history: tuple[JournalRecord, ...]) -> tuple[Movement | Charge | Report, ...]:
    active: dict[tuple[str, str], tuple[int, Movement | Charge | Report]] = {}
    identities: set[tuple[str, type[object], str | None]] = set()
    components: set[tuple[str, str, str]] = set()
    seen: set[tuple[str, str]] = set()
    for index, record in enumerate(history):
        _require(isinstance(record, (Movement, Charge, Report, Reversal)), 'INVALID_INPUT', 'record')
        key = (record.key.account, record.id)
        _require(key not in seen, 'DUPLICATE_IDENTITY', record.id)
        seen.add(key)
        if isinstance(record, Reversal):
            target_key = (record.key.account, record.target_id)
            _require(target_key in active, 'REVERSAL_WITHOUT_CURRENT_TARGET', record.id)
            target_index, target = active[target_key]
            _require(target.key == record.key and target.stamp.reconciled_at is not None,
                     'REVERSAL_REQUIRES_CLOSED_RECORD', record.id)
            _require(_utc(record.stamp.applied_at) >= _utc(target.stamp.applied_at),
                     'REVERSAL_PRECEDES_TARGET', record.id)
            later_movements = {
                item.economic_id for active_index, item in active.values()
                if isinstance(item, Movement) and item.key.position == target.key.position
                and active_index > target_index
            }
            related_movements = set(later_movements)
            if isinstance(target, Movement):
                related_movements.add(target.economic_id)
            dependent = isinstance(target, (Movement, Charge)) and (
                bool(later_movements) or any(
                    active_index > target_index
                    and ((isinstance(item, Charge) and item.movement_id in related_movements)
                         or (isinstance(item, Report) and item.reduction_id in related_movements))
                    for active_index, item in active.values()
                )
            )
            _require(not dependent, 'DEPENDENT_POSTINGS_REQUIRE_REVERSAL', record.id)
            active.pop(target_key)
            identities.discard((target.key.account, type(target), _economic_id(target)))
            components -= _source_components(target)
            continue
        if record.supersedes is not None:
            prior_key = (record.key.account, record.supersedes)
            _require(prior_key in active, 'CORRECTION_WITHOUT_CURRENT_PREDECESSOR', record.id)
            index, prior = active.pop(prior_key)
            _check_revision(record, prior)
            identities.discard((prior.key.account, type(prior), _economic_id(prior)))
            components -= _source_components(prior)
        economic = _economic_id(record)
        if economic is not None:
            identity = (record.key.account, type(record), economic)
            _require(identity not in identities, 'DUPLICATE_ECONOMIC_IDENTITY', economic)
            identities.add(identity)
        sourced = _source_components(record)
        _require(not (sourced & components), 'DUPLICATE_SOURCE_COMPONENT', record.id)
        components |= sourced
        active[key] = (index, record)
    return tuple(record for index, record in sorted(
        active.values(), key=lambda entry: (_utc(entry[1].stamp.fact_at), entry[0]),
    ))










@dataclass
class _Position:
    key: PositionKey
    entries: int = 0
    reductions: int = 0
    average: Fraction | None = None
    known_total: Decimal = ZERO
    mathematical: Fraction = Fraction(0)
    apportioned: Fraction = Fraction(0)
    posted: Decimal = ZERO
    complete: bool = True
    entries_reconciled: bool = True

    @property
    def quantity(self) -> int:
        return self.entries - self.reductions

    def enter(self, event: Movement, cost: Decimal, complete: bool) -> None:
        before = self.quantity
        if event.price is None or (before and self.average is None):
            self.average = None
        else:
            assert self.average is not None or not before
            weight = self.average * before if before and self.average is not None else Fraction(0)
            self.average = (weight + Fraction(event.price) * event.quantity) / (before + event.quantity)
        self.entries += event.quantity
        self.known_total += cost
        self.mathematical += Fraction(cost)
        self.complete = self.complete and complete
        self.entries_reconciled = self.entries_reconciled and event.stamp.reconciled_at is not None

    def reduce(self, quantity: int) -> Decimal:
        exact = self.mathematical * quantity / self.quantity
        self.mathematical -= exact
        self.apportioned += exact
        self.reductions += quantity
        new_posted = round_cents(self.apportioned) if self.quantity else self.known_total
        booked = new_posted - self.posted
        self.posted = new_posted
        return booked

    def view(self) -> Position:
        average = self.average if self.quantity else None
        return Position(self.key, self.entries, self.reductions, self.quantity, average, _decimal_ratio(average),
                        self.known_total, self.apportioned, self.mathematical, self.posted,
                        self.known_total - self.posted, self.complete)


def _outcome(event: Movement, position: _Position | None, fee: Decimal, complete: bool, reported: Report | None, incompatibility: str | None) -> Outcome:
    exit_price = event.price
    gross = entry_cost = exit_cost = calculated = recognized = None
    booked = ZERO
    applied = 0
    reasons = []
    status = 'INCOMPATIBLE'
    if incompatibility:
        reasons.append(incompatibility)
    else:
        status = 'PENDING'
        applied = event.quantity
        assert position is not None
        if position.average is not None and exit_price is not None:
            gross = round_cents(applied * event.key.side * (Fraction(exit_price) - position.average))
        booked = position.reduce(applied)
        if position.complete:
            entry_cost = booked
        if complete:
            exit_cost = fee
        if gross is not None and entry_cost is not None and exit_cost is not None:
            calculated = gross - entry_cost - exit_cost

        if reported is not None:
            if (reported.key != event.key or reported.quantity != applied
                    or reported.stamp.competence != event.stamp.competence):
                reasons.append('REPORTED_RESULT_INCOMPATIBLE')
            elif reported.stamp.reconciled_at is None:
                reasons.append('REPORTED_RESULT_PENDING')
            elif reported.base is ResultBase.NET:
                exceeds_known_maximum = gross is not None and reported.amount > gross - booked - fee
                if exceeds_known_maximum or (calculated is not None and calculated != reported.amount):
                    reasons.append('REPORTED_RESULT_DIVERGENT')
                else:
                    recognized = reported.amount
            else:
                if gross is not None and gross != reported.amount:
                    reasons.append('REPORTED_RESULT_DIVERGENT')
                elif entry_cost is not None and exit_cost is not None:
                    recognized = reported.amount - entry_cost - exit_cost
        else:
            recognized = calculated
        if not position.entries_reconciled:
            reasons.append('UNRECONCILED_ENTRY')
            recognized = None
        if event.stamp.reconciled_at is None:
            reasons.append('UNRECONCILED_REDUCTION')
            recognized = None
        if recognized is None and not reasons:
            reasons.append('UNDETERMINED_RESULT')
        if recognized is not None:
            status = 'RECONCILED'
        elif any(reason in {'REPORTED_RESULT_INCOMPATIBLE', 'REPORTED_RESULT_DIVERGENT'}
                 for reason in reasons):
            status = 'INCOMPATIBLE'
    return Outcome(event.economic_id, event.key, event.stamp.competence, event.quantity, applied, exit_price,
                   gross, entry_cost, exit_cost, booked, fee if applied else ZERO, calculated, reported,
                   recognized, status, event.eligible, tuple(reasons))


def _project(account: str, as_of: datetime, history: tuple[JournalRecord, ...], effective: tuple[Movement | Charge | Report, ...]) -> Reconciliation:
    movements = {event.economic_id: event for event in effective if isinstance(event, Movement)}
    openings: dict[str, _Position] = {}
    reports: dict[str, Report] = {}
    fees: dict[str, list[Decimal | None]] = {}
    charges = []
    pending = []
    unallocated = set()
    incompatible = set()
    outcomes = []
    for event in effective:
        if isinstance(event, Charge):
            view = normalize_charge(event)
            movement = None if event.movement_id is None else movements.get(event.movement_id)
            if (movement is None or movement.key != event.key
                    or movement.stamp.competence != event.stamp.competence):
                view = replace(view, recognized=None, difference=None)
                pending.append(event.id)
                unallocated.add(event.stamp.competence)
            elif not movement.compatible or movement.stamp.reconciled_at is None:
                view = replace(view, recognized=None, difference=None)
                fees.setdefault(movement.economic_id, []).append(None)
                pending.append(event.id)
            else:
                fees.setdefault(movement.economic_id, []).append(view.recognized)
                if view.recognized is None:
                    pending.append(event.id)
            charges.append(view)
        elif isinstance(event, Report):
            movement = None if event.reduction_id is None else movements.get(event.reduction_id)
            if movement is None or movement.kind is not MovementKind.REDUCTION:
                pending.append(event.id)
                unallocated.add(event.stamp.competence)
            else:
                reports[movement.economic_id] = event

    for event in movements.values():
        parts = fees.get(event.economic_id, ())
        fee = sum((value for value in parts if value is not None), ZERO)
        complete = event.costs_complete and all(value is not None for value in parts)
        position = openings.get(event.key.position)
        if not event.compatible:
            issue = 'INCOMPATIBLE_FACT'
        elif position is not None and position.key != event.key:
            issue = 'INCOMPATIBLE_POSITION_LINK'
        else:
            issue = None
        if event.kind is MovementKind.ENTRY:
            if issue or (position is not None and not position.quantity):
                pending.append(event.id)
                incompatible.add(event.economic_id)
                continue
            if position is None:
                position = _Position(event.key)
                openings[event.key.position] = position
            position.enter(event, fee, complete)
            if event.stamp.reconciled_at is None or event.price is None or not complete:
                pending.append(event.id)
        else:
            if issue is None and (position is None or event.quantity > position.quantity):
                issue = 'REDUCTION_ABOVE_POSITION'
            row = _outcome(event, position, fee, complete, reports.get(event.economic_id), issue)
            outcomes.append(row)
            if issue:
                incompatible.add(event.economic_id)
            if row.reasons:
                pending.append(event.id)
    for index, view in enumerate(charges):
        if view.record.movement_id in incompatible:
            charges[index] = replace(view, recognized=None, difference=None)
            pending.append(view.record.id)
    return Reconciliation(account, as_of, history, tuple(position.view() for position in openings.values()),
                          tuple(outcomes), tuple(charges), tuple(dict.fromkeys(pending)), tuple(sorted(unallocated)))


@dataclass(frozen=True)
class Journal:
    records: tuple[JournalRecord, ...] = ()

    def __post_init__(self) -> None:
        _require(type(self.records) is tuple, 'INVALID_INPUT', 'records')
        _effective(self.records)

    def append(self, *records: JournalRecord, allow_legacy: bool = False) -> Journal:
        previous = {(item.key.account, item.id): item for item in self.records}
        additional: list[JournalRecord] = []
        for record in records:
            _require(isinstance(record, (Movement, Charge, Report, Reversal)), 'INVALID_INPUT', 'record')
            key = (record.key.account, record.id)
            if key in previous:
                _require(record == previous[key], 'EVENT_CONFLICT', record.id)
                continue
            supersedes = getattr(record, 'supersedes', None)
            if supersedes is not None and not allow_legacy:
                active = {(item.key.account, item.id): item
                          for item in _effective((*self.records, *additional))}
                prior = active.get((record.key.account, supersedes))
                _require(prior is None or prior.stamp.reconciled_at is None,
                         'CLOSED_RECORD_REQUIRES_REVERSAL', record.id)
            previous[key] = record
            additional.append(record)
        return Journal((*self.records, *additional))

    def snapshot(self, account: str, *, as_of: datetime) -> Reconciliation:
        _label(account, 'account')
        _instant(as_of, 'as_of')
        history = tuple(item for item in self.records
                        if item.key.account == account and _utc(item.stamp.applied_at) <= _utc(as_of))
        with localcontext(CONTEXT):
            return _project(account, as_of, history, _effective(history))
