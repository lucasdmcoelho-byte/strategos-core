"""Pure D07 reconciliation over an immutable, explicitly supplied history."""

from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal, localcontext
from enum import Enum
from fractions import Fraction

from . import CONTEXT
from .treasury import ConsumedLoss, TreasuryError, ZERO, _instant, _label, _money, _require, _utc


class MovementKind(Enum):
    ENTRY = 'ENTRADA'
    REDUCTION = 'REDUCAO'


class ResultBase(Enum):
    GROSS = 'bruto'
    NET = 'apos_custos'


def _quantity(value):
    _require(type(value) is int and 0 < value <= 10**12, 'QUANTIDADE_INVALIDA', 'quantity')


def _cents(value, name, *, signed=False):
    _money(value, name, signed=signed)
    _require((Fraction(value) * 100).denominator == 1, 'PRECISAO_CONTABIL_INVALIDA', name)


def round_cents(value: Fraction) -> Decimal:
    """ROUND_HALF_UP, deciding the tie on the exact rational value."""
    _require(type(value) is Fraction, 'ENTRADA_INVALIDA', 'round_cents exige razão exata.')
    units = value * 100
    quotient, remainder = divmod(abs(units.numerator), units.denominator)
    rounded = quotient + int(2 * remainder >= units.denominator)
    with localcontext(CONTEXT):
        return Decimal(-rounded if units < 0 else rounded).scaleb(-2)


def _decimal_ratio(ratio):
    if ratio is None:
        return None
    with localcontext(CONTEXT):
        return Decimal(ratio.numerator) / Decimal(ratio.denominator)


@dataclass(frozen=True)
class Stamp:
    fact_at: datetime
    competence: date
    discovered_at: datetime
    reconciled_at: datetime | None
    applied_at: datetime

    def __post_init__(self):
        _require(type(self.competence) is date, 'ENTRADA_INVALIDA', 'competence')
        clock = [self.fact_at, self.discovered_at]
        if self.reconciled_at is not None:
            clock.append(self.reconciled_at)
        clock.append(self.applied_at)
        for instant in clock:
            _instant(instant, 'stamp')
        times = [_utc(instant) for instant in clock]
        _require(times == sorted(times), 'HORARIO_INVALIDO', 'Sequência do fato à aplicação.')


@dataclass(frozen=True)
class PositionKey:
    account: str
    position: str
    operation: str
    side: int

    def __post_init__(self):
        for value in (self.account, self.position, self.operation):
            _label(value, 'position key')
        _require(type(self.side) is int and self.side in (-1, 1), 'ENTRADA_INVALIDA', 'side')


def _validate_record(record):
    _label(record.id, 'id')
    _require(isinstance(record.key, PositionKey) and isinstance(record.stamp, Stamp),
             'ENTRADA_INVALIDA', 'key, stamp')
    if record.supersedes is not None:
        _label(record.supersedes, 'supersedes')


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

    def __post_init__(self):
        _validate_record(self)
        _label(self.economic_id, 'economic_id')
        _require(isinstance(self.kind, MovementKind), 'ENTRADA_INVALIDA', 'kind')
        _quantity(self.quantity)
        _money(self.price, 'price', optional=True)
        _require(self.price is None or self.price > ZERO, 'ENTRADA_INVALIDA', 'price')
        _require(type(self.costs_complete) is bool and type(self.compatible) is bool
                 and (self.eligible is None or type(self.eligible) is bool), 'ENTRADA_INVALIDA', 'flags')
        _require(type(self.fragments) is tuple, 'ENTRADA_INVALIDA', 'fragments')
        for part in self.fragments:
            _quantity(part)
        _require(not self.fragments or sum(self.fragments) == self.quantity,
                 'QUANTIDADE_INVALIDA', 'A soma dos fragmentos deve coincidir com a realização.')


@dataclass(frozen=True)
class CostComponent:
    id: str
    source: str
    amount: Decimal

    def __post_init__(self):
        _label(self.id, 'id')
        _label(self.source, 'source')
        amount = self.amount
        _require(type(amount) is Decimal and amount.is_finite() and amount >= ZERO,
                 'ENTRADA_INVALIDA', 'cost component')
        _require(-60 <= amount.as_tuple().exponent <= 12 and amount.adjusted() <= 17,
                 'FORA_DO_DOMINIO_CALCULAVEL', 'cost component')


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

    def __post_init__(self):
        _validate_record(self)
        for name in ('economic_id', 'movement_id'):
            value = getattr(self, name)
            if value is not None:
                _label(value, name)
        if self.components is not None:
            _require(type(self.components) is tuple
                     and all(isinstance(item, CostComponent) for item in self.components),
                     'ENTRADA_INVALIDA', 'components')
            keys = {(item.source, item.id) for item in self.components}
            _require(len(keys) == len(self.components), 'COMPONENTE_DE_ORIGEM_DUPLICADO', self.id)
        if self.confirmed_amount is not None:
            _cents(self.confirmed_amount, 'confirmed_amount')
            _require(self.stamp.reconciled_at is not None, 'CUSTO_SEM_CONCILIACAO', self.id)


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

    def __post_init__(self):
        _validate_record(self)
        if self.reduction_id is not None:
            _label(self.reduction_id, 'reduction_id')
        _quantity(self.quantity)
        _cents(self.amount, 'amount', signed=True)
        _require(isinstance(self.base, ResultBase), 'ENTRADA_INVALIDA', 'base')
        _label(self.source, 'source')


@dataclass(frozen=True)
class ChargeView:
    record: Charge
    original: Decimal | None
    estimated: Decimal | None
    recognized: Decimal | None
    difference: Decimal | None


def normalize_charge(record):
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


def _economic_id(record):
    return record.reduction_id if isinstance(record, Report) else record.economic_id


def _source_components(record):
    if isinstance(record, Charge):
        return {(record.key.account, part.source, part.id) for part in record.components or ()}
    return set()


def _check_revision(record, prior):
    _require(type(record) is type(prior) and record.key == prior.key
             and record.stamp.competence == prior.stamp.competence
             and _utc(record.stamp.applied_at) >= _utc(prior.stamp.applied_at),
             'CORRECAO_INCOERENTE', record.id)
    identity = _economic_id(prior)
    _require(identity is None or identity == _economic_id(record), 'CORRECAO_INCOERENTE', record.id)
    if isinstance(record, Movement):
        _require(record.kind is prior.kind, 'CORRECAO_INCOERENTE', record.id)
    if isinstance(record, Charge):
        _require(prior.movement_id is None or prior.movement_id == record.movement_id,
                 'CORRECAO_INCOERENTE', record.id)


def _effective(history):
    active = {}
    identities = set()
    components = set()
    seen = set()
    for index, record in enumerate(history):
        _require(isinstance(record, (Movement, Charge, Report)), 'ENTRADA_INVALIDA', 'record')
        key = (record.key.account, record.id)
        _require(key not in seen, 'IDENTIDADE_DUPLICADA', record.id)
        seen.add(key)
        if record.supersedes is not None:
            prior_key = (record.key.account, record.supersedes)
            _require(prior_key in active, 'CORRECAO_SEM_ANTECEDENTE_VIGENTE', record.id)
            index, prior = active.pop(prior_key)
            _check_revision(record, prior)
            identities.discard((prior.key.account, type(prior), _economic_id(prior)))
            components -= _source_components(prior)
        economic = _economic_id(record)
        if economic is not None:
            identity = (record.key.account, type(record), economic)
            _require(identity not in identities, 'IDENTIDADE_ECONOMICA_DUPLICADA', economic)
            identities.add(identity)
        sourced = _source_components(record)
        _require(not (sourced & components), 'COMPONENTE_DE_ORIGEM_DUPLICADO', record.id)
        components |= sourced
        active[key] = (index, record)
    return tuple(record for index, record in sorted(
        active.values(), key=lambda entry: (_utc(entry[1].stamp.fact_at), entry[0]),
    ))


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
    history: tuple[Movement | Charge | Report, ...]
    positions: tuple[Position, ...]
    outcomes: tuple[Outcome, ...]
    charges: tuple[ChargeView, ...]
    pending: tuple[str, ...]
    unallocated_competences: tuple[date, ...]

    def risk_inputs(self, operational_day):
        with localcontext(CONTEXT):
            losses = tuple(ConsumedLoss(item.economic_id, item.key.operation, item.reconciled_net.copy_abs())
                           for item in self.outcomes if item.competence == operational_day
                           and item.reconciled_net is not None and item.reconciled_net < ZERO)
        return losses, self.pending

    def adjustments_since(self, previous):
        _require(self.account == previous.account and _utc(self.as_of) >= _utc(previous.as_of),
                 'SNAPSHOTS_INCOMPATIVEIS', self.account)
        cutoff = _utc(previous.as_of)
        at_cutoff = tuple(item for item in self.history if _utc(item.stamp.applied_at) <= cutoff)
        _require(at_cutoff == previous.history
                 and self.history[:len(previous.history)] == previous.history
                 and (bool(previous.history) or not self.history),
                 'HISTORICO_SEM_CONTINUIDADE', self.account)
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
                changes.append(Adjustment(identifier, (new or old).competence, old, new, delta, sources))
        return tuple(changes)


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
    def quantity(self):
        return self.entries - self.reductions

    def enter(self, event, cost, complete):
        before = self.quantity
        if event.price is None or (before and self.average is None):
            self.average = None
        else:
            weight = self.average * before if before else Fraction(0)
            self.average = (weight + Fraction(event.price) * event.quantity) / (before + event.quantity)
        self.entries += event.quantity
        self.known_total += cost
        self.mathematical += Fraction(cost)
        self.complete = self.complete and complete
        self.entries_reconciled = self.entries_reconciled and event.stamp.reconciled_at is not None

    def reduce(self, quantity):
        exact = self.mathematical * quantity / self.quantity
        self.mathematical -= exact
        self.apportioned += exact
        self.reductions += quantity
        new_posted = round_cents(self.apportioned) if self.quantity else self.known_total
        booked = new_posted - self.posted
        self.posted = new_posted
        return booked

    def view(self):
        average = self.average if self.quantity else None
        return Position(self.key, self.entries, self.reductions, self.quantity, average, _decimal_ratio(average),
                        self.known_total, self.apportioned, self.mathematical, self.posted,
                        self.known_total - self.posted, self.complete)


def _outcome(event, position, fee, complete, reported, incompatibility):
    exit_price = event.price
    gross = entry_cost = exit_cost = calculated = recognized = None
    booked = ZERO
    applied = 0
    reasons = []
    status = 'INCOMPATIVEL'
    if incompatibility:
        reasons.append(incompatibility)
    else:
        status = 'PENDENTE'
        applied = event.quantity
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
                reasons.append('RESULTADO_INFORMADO_INCOMPATIVEL')
            elif reported.stamp.reconciled_at is None:
                reasons.append('RESULTADO_INFORMADO_PENDENTE')
            elif reported.base is ResultBase.NET:
                exceeds_known_maximum = gross is not None and reported.amount > gross - booked - fee
                if exceeds_known_maximum or (calculated is not None and calculated != reported.amount):
                    reasons.append('RESULTADO_INFORMADO_DIVERGENTE')
                else:
                    recognized = reported.amount
            else:
                if gross is not None and gross != reported.amount:
                    reasons.append('RESULTADO_INFORMADO_DIVERGENTE')
                elif entry_cost is not None and exit_cost is not None:
                    recognized = reported.amount - entry_cost - exit_cost
        else:
            recognized = calculated
        if not position.entries_reconciled:
            reasons.append('ENTRADA_NAO_CONCILIADA')
            recognized = None
        if event.stamp.reconciled_at is None:
            reasons.append('REDUCAO_NAO_CONCILIADA')
            recognized = None
        if recognized is None and not reasons:
            reasons.append('RESULTADO_INDETERMINADO')
        if recognized is not None:
            status = 'CONCILIADO'
        elif any(reason in {'RESULTADO_INFORMADO_INCOMPATIVEL', 'RESULTADO_INFORMADO_DIVERGENTE'}
                 for reason in reasons):
            status = 'INCOMPATIVEL'
    return Outcome(event.economic_id, event.key, event.stamp.competence, event.quantity, applied, exit_price,
                   gross, entry_cost, exit_cost, booked, fee if applied else ZERO, calculated, reported,
                   recognized, status, event.eligible, tuple(reasons))


def _project(account, as_of, history, effective):
    movements = {event.economic_id: event for event in effective if isinstance(event, Movement)}
    openings = {}
    reports = {}
    fees = {}
    charges = []
    pending = []
    unallocated = set()
    incompatible = set()
    outcomes = []
    for event in effective:
        if isinstance(event, Charge):
            view = normalize_charge(event)
            movement = movements.get(event.movement_id)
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
            movement = movements.get(event.reduction_id)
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
            issue = 'FATO_INCOMPATIVEL'
        elif position is not None and position.key != event.key:
            issue = 'VINCULO_DE_POSICAO_INCOMPATIVEL'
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
                issue = 'REDUCAO_ACIMA_DA_POSICAO'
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
    records: tuple[Movement | Charge | Report, ...] = ()

    def __post_init__(self):
        _require(type(self.records) is tuple, 'ENTRADA_INVALIDA', 'records')
        _effective(self.records)

    def append(self, *records):
        previous = {(item.key.account, item.id): item for item in self.records}
        additional = []
        for record in records:
            _require(isinstance(record, (Movement, Charge, Report)), 'ENTRADA_INVALIDA', 'record')
            key = (record.key.account, record.id)
            if key in previous:
                _require(record == previous[key], 'CONFLITO_DE_EVENTO', record.id)
                continue
            previous[key] = record
            additional.append(record)
        return Journal((*self.records, *additional))

    def snapshot(self, account, *, as_of):
        _label(account, 'account')
        _instant(as_of, 'as_of')
        history = tuple(item for item in self.records
                        if item.key.account == account and _utc(item.stamp.applied_at) <= _utc(as_of))
        with localcontext(CONTEXT):
            return _project(account, as_of, history, _effective(history))
