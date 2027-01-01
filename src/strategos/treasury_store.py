"""Financial journal and atomic commitment authorization, independent of the UI."""

from contextlib import closing, contextmanager
from copy import deepcopy as deepcopy_state
from dataclasses import dataclass, fields, is_dataclass, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, localcontext
from enum import Enum
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

from . import CONTEXT
from .reconciliation import (
    Charge, CostComponent, Journal, Movement, MovementKind, PositionKey, Reconciliation, Report, ResultBase, Stamp,
)
from .tax_provision import TaxEvidence, TaxPolicy, project_month
from .treasury import (
    Allocation, Commitment, Coverage, Evidence, MarginBasis, MarginObservation, MoneyObservation,
    SessionBook, SessionConfig, TreasurySnapshot, Verification, ZERO, _instant, _label, _require,
    _utc, project,
)


@dataclass(frozen=True)
class BlockedAuthorization:
    version: int
    risk_data: object
    reason: str


_APP_ID = 0x53544631
_VERSION = 2
_ZERO = Allocation(ZERO, ZERO, ZERO)
_UNKNOWN = Allocation(None, None, None)
_ATTRS = ('risk', 'margin', 'exposure')


def _quantity(value, minimum=1):
    _require(type(value) is int and minimum <= value <= 10**12, 'INVALID_QUANTITY', str(value))


def _known(allocation):
    return all(getattr(allocation, name) is not None for name in _ATTRS)


@dataclass(frozen=True)
class Terms:
    id: str
    asset: str
    operation_id: str
    quantity: int
    allocation: Allocation

    def __post_init__(self):
        for name in ('id', 'asset', 'operation_id'):
            _label(getattr(self, name), name)
        _quantity(self.quantity)
        _require(isinstance(self.allocation, Allocation) and _known(self.allocation),
                 'ADMISSIBILITY_UNDETERMINED', 'Commitment allocation missing.')


@dataclass(frozen=True)
class ExternalLimit:
    """A quantity ceiling attested by the trusted local caller for this scope."""

    account: str
    asset: str
    maximum_quantity: int
    evidence: Evidence

    def __post_init__(self):
        _label(self.account, 'account')
        _label(self.asset, 'asset')
        _quantity(self.maximum_quantity, minimum=0)
        _require(isinstance(self.evidence, Evidence), 'INVALID_INPUT', 'evidence')


class FactKind(Enum):
    REQUEST_CANCEL = 'CANCEL_REQUEST'
    CANCEL = 'CANCEL_CONFIRMED'
    FILL = 'FILL'
    EXIT = 'EXIT'


@dataclass(frozen=True)
class Fact:
    id: str
    commitment_id: str
    kind: FactKind
    occurred_at: datetime
    quantity: int = 0
    transferred: Allocation | None = None
    actual: Allocation | None = None
    supersedes: str | None = None
    competence: date | None = None
    discovered_at: datetime | None = None

    def __post_init__(self):
        _label(self.id, 'id')
        _label(self.commitment_id, 'commitment_id')
        _instant(self.occurred_at, 'occurred_at')
        _require(self.competence is None or type(self.competence) is date, 'INVALID_INPUT', 'competence')
        if self.discovered_at is not None:
            _instant(self.discovered_at, 'discovered_at')
            _require(_utc(self.discovered_at) >= _utc(self.occurred_at), 'INVALID_TIMESTAMP', self.id)
        _require(isinstance(self.kind, FactKind), 'INVALID_INPUT', 'kind')
        if self.supersedes is not None:
            _label(self.supersedes, 'supersedes')
        if self.kind in (FactKind.FILL, FactKind.EXIT):
            _quantity(self.quantity)
        else:
            _require(type(self.quantity) is int and self.quantity == 0 and self.actual is None,
                     'INVALID_INPUT', 'Cancellation does not contain executed quantity.')
        for value in (self.actual, self.transferred):
            _require(value is None or isinstance(value, Allocation), 'INVALID_INPUT', 'allocation')
        _require(self.kind is FactKind.FILL or self.transferred is None,
                 'INVALID_INPUT', 'Transfer is exclusive to FILL.')


_RECORDS = {cls.__name__: cls for cls in (
    Allocation, Coverage, Evidence, MarginObservation, MoneyObservation, SessionConfig, Terms,
    ExternalLimit, Fact, Stamp, PositionKey, Movement, CostComponent, Charge, Report, TaxEvidence, TaxPolicy,
)}
_ENUMS = {cls.__name__: cls for cls in (MarginBasis, Verification, FactKind, MovementKind, ResultBase)}


def _wire(value):
    if isinstance(value, tuple):
        return [_wire(item) for item in value]
    if is_dataclass(value):
        return {'type': type(value).__name__, 'value': {field.name: _wire(getattr(value, field.name))
                                                        for field in fields(value)}}
    if isinstance(value, ZoneInfo):
        return {'type': 'ZoneInfo', 'value': value.key}
    if isinstance(value, timezone):
        offset = value.utcoffset(None)
        micros = ((offset.days * 86400 + offset.seconds) * 10**6 + offset.microseconds)
        return {'type': 'timezone', 'value': micros}
    if isinstance(value, Enum):
        return {'type': type(value).__name__, 'value': value.value}
    if isinstance(value, (datetime, date)):
        return {'type': type(value).__name__, 'value': value.isoformat()}
    if isinstance(value, Decimal):
        return {'type': 'Decimal', 'value': str(value)}
    if isinstance(value, Fraction):
        return {'type': 'Fraction', 'value': [value.numerator, value.denominator]}
    return value


def _read_wire(value):
    if isinstance(value, list):
        return tuple(_read_wire(item) for item in value)
    if not isinstance(value, dict):
        return value
    tag, content = value['type'], value['value']
    if tag in _RECORDS:
        return _RECORDS[tag](**{key: _read_wire(item) for key, item in content.items()})
    if tag == 'timezone':
        return timezone(timedelta(microseconds=content))
    if tag == 'Fraction':
        return Fraction(*content)
    return {
        **_ENUMS, 'ZoneInfo': ZoneInfo, 'datetime': datetime.fromisoformat,
        'date': date.fromisoformat, 'Decimal': Decimal,
    }[tag](content)


def _dump(value):
    return json.dumps(_wire(value), ensure_ascii=True, separators=(',', ':'), sort_keys=True)


def _allocation_math(first, second, *, subtract=False):
    def value(name):
        left, right = getattr(first, name), getattr(second, name)
        if left is None or right is None:
            return None
        return left - right if subtract else left + right

    return Allocation(*(value(name) for name in _ATTRS))


def _fits(available, request):
    return _known(available) and _known(request) and all(
        getattr(request, name) <= getattr(available, name) for name in _ATTRS
    )


@dataclass(frozen=True)
class CommitmentView:
    id: str
    asset: str
    operation_id: str
    original_quantity: int
    selected_quantity: int
    pending_quantity: int
    open_quantity: int
    pending: Allocation
    opened: Allocation
    cancellation_requested: bool
    cancelled: bool
    violations: tuple[str, ...]


class _Timeline:
    def __init__(self, terms, at, sequence, authorized):
        self.terms = terms
        self.authorized = authorized
        self.amendments = [(at, sequence, terms)]
        self.facts = {}
        self.fact_order = {}
        self.superseded = set()

    def calculate(self):
        terms = self.terms
        selected = pending_quantity = 0
        open_quantity = executed = 0
        pending = opened = _ZERO
        requested = cancelled = False
        started = False
        violations = [] if self.authorized else ['FACT_WITHOUT_AUTHORIZATION']
        actions = list(self.amendments)
        actions.extend((fact.occurred_at, self.fact_order[key], fact)
                       for key, fact in self.facts.items() if key not in self.superseded)
        points = []
        for instant, sequence, event in sorted(actions, key=lambda item: (_utc(item[0]), item[1])):
            if isinstance(event, Terms):
                selected = event.quantity if self.authorized else 0
                pending_quantity = max(0, selected - executed) if started else selected
                pending = event.allocation if pending_quantity else _ZERO
                if started and executed > selected:
                    violations.append('FILL_ABOVE_SELECTED')
                started = True
            elif not started and event.kind in (FactKind.REQUEST_CANCEL, FactKind.CANCEL):
                violations.append('FACT_BEFORE_RESERVATION')
            elif event.kind is FactKind.REQUEST_CANCEL:
                requested = True
            elif event.kind is FactKind.CANCEL:
                cancelled = True
                pending_quantity, pending = 0, _ZERO
            elif event.kind is FactKind.FILL:
                if not started:
                    violations.append('FACT_BEFORE_RESERVATION')
                executed += event.quantity
                open_quantity += event.quantity
                opened = _allocation_math(opened, event.actual or _UNKNOWN)
                if cancelled:
                    violations.append('FILL_AFTER_CANCEL')
                if event.quantity > pending_quantity:
                    violations.append('FILL_ABOVE_AUTHORIZED_BALANCE')
                if pending_quantity:
                    transfer = event.transferred
                    quantity_left = max(0, pending_quantity - event.quantity)
                    if transfer is not None and _fits(pending, transfer):
                        pending = _allocation_math(pending, transfer, subtract=True)
                        if quantity_left == 0 and pending != _ZERO:
                            violations.append('TRANSFER_MISMATCH')
                    else:
                        violations.append('UNDETERMINED_TRANSFER')
                        pending = _UNKNOWN
                    pending_quantity = quantity_left
                    if not pending_quantity:
                        pending = _ZERO
                if event.actual is None:
                    violations.append('UNMEASURED_EXPOSURE')
                elif event.transferred is not None and not _fits(event.transferred, event.actual):
                    violations.append('MATERIALIZATION_ABOVE_RESERVATION')
            elif event.quantity > open_quantity:
                violations.append('EXIT_ABOVE_POSITION')
            else:
                open_quantity -= event.quantity
                if not open_quantity:
                    opened = _ZERO
                elif event.actual is not None and _fits(opened, event.actual):
                    opened = _allocation_math(opened, event.actual, subtract=True)
                else:
                    opened = _UNKNOWN
                    violations.append('UNDETERMINED_RELEASE')
            margin = None if pending.margin is None or opened.margin is None else pending.margin + opened.margin
            points.append(((_utc(instant), sequence), margin))
        return CommitmentView(terms.id, terms.asset, terms.operation_id,
                              terms.quantity if self.authorized else 0, selected, pending_quantity, open_quantity,
                              pending, opened, requested, cancelled, tuple(dict.fromkeys(violations))), points

    def record(self, fact, now, sequence):
        discovered = fact.discovered_at if fact.discovered_at is not None else fact.occurred_at
        _require(_utc(discovered) <= _utc(now), 'INVALID_TIMESTAMP', fact.id)
        if fact.supersedes is not None:
            prior = self.facts.get(fact.supersedes)
            _require(prior is not None and prior.kind is fact.kind and prior.id not in self.superseded,
                     'CORRECTION_WITHOUT_CURRENT_PREDECESSOR', fact.id)
            _require(prior.competence is None or prior.competence == fact.competence,
                     'COMPETENCE_MISMATCH', fact.id)
            self.superseded.add(prior.id)
            sequence = self.fact_order[prior.id]
        self.facts[fact.id] = fact
        self.fact_order[fact.id] = sequence


@dataclass(frozen=True)
class FinancialView:
    account: str
    version: int
    financial: TreasurySnapshot
    commitments: tuple[CommitmentView, ...]
    journal: Journal
    policies: tuple[TaxPolicy, ...]
    margin_reference: MarginObservation
    reconciliation: Reconciliation

    def provision(self, month):
        selected = next((policy for policy in self.policies if policy.month == month), None)
        _require(selected is not None, 'MISSING_TAX_POLICY', str(month))
        return project_month(self.reconciliation, selected)


class _State:
    def __init__(self, account):
        self.account = account
        self.book = SessionBook()
        self.margin = None
        self.equity = None
        self.items = {}
        self.journal = Journal()
        self.policies = {}
        self.policy_ids = set()
        self.observations = {}
        self.fact_ids = set()
        self.sequence = 0

    def _observed(self, observation, at, prior=None):
        if observation is None:
            return
        proof = observation.evidence
        _require(_utc(proof.recorded_at) <= _utc(at), 'INVALID_TIMESTAMP', proof.id)
        _require(prior is None or _utc(proof.observed_at) >= _utc(prior.evidence.observed_at),
                 'OBSERVATION_BEFORE_CURRENT', proof.id)
        key = (proof.id, proof.version)
        _require(key not in self.observations or self.observations[key][0] == observation,
                 'EVIDENCE_CONFLICT', proof.id)
        self.observations.setdefault(key, (observation, self.sequence))
        if isinstance(observation, MarginObservation):
            for item in observation.coverage or ():
                timeline = self.items.get(item.commitment_id)
                _require(timeline is not None
                         and _utc(timeline.amendments[0][0]) <= _utc(proof.observed_at),
                         'COVERAGE_WITHOUT_COMMITMENT', item.commitment_id)

    def apply(self, kind, data, at):
        self.sequence += 1
        if kind == 'open':
            config, = data
            self.book, _ = self.book.confirm(config, now=at)
            self._observed(config.margin, at, self.margin)
            self.margin = config.margin
        else:
            _require(bool(self.book.sessions), 'UNKNOWN_SESSION', self.account)
            if kind == 'close':
                self.book = self.book.close(data[0], now=at)
            elif kind == 'observation':
                margin, equity = data
                self._observed(margin, at, self.margin)
                self._observed(equity, at, self.equity)
                self.margin = margin if margin is not None else self.margin
                self.equity = equity if equity is not None else self.equity
            elif kind == 'reserve':
                self._new(data[0], at, True)
            elif kind == 'amend':
                terms = data[0]
                timeline = self.items.get(terms.id)
                _require(timeline is not None and timeline.authorized,
                         'UNKNOWN_COMMITMENT', terms.id)
                current = timeline.calculate()[0]
                executed = sum(fact.quantity for key, fact in timeline.facts.items()
                               if key not in timeline.superseded and fact.kind is FactKind.FILL)
                _require(not current.cancelled and current.pending_quantity > 0 and terms.quantity > executed,
                         'AMENDMENT_WITHOUT_PENDING_BALANCE', terms.id)
                _require((current.asset, current.operation_id) == (terms.asset, terms.operation_id),
                         'IDENTITY_CHANGE', terms.id)
                timeline.amendments.append((at, self.sequence, terms))
            elif kind == 'external':
                terms, fact = data
                self._new(terms, fact.occurred_at, False)
                self._fact(fact, at)
            elif kind == 'fact':
                self._fact(data[0], at)
            elif kind == 'journal':
                for record in data:
                    _require(record.key.account == self.account and _utc(record.stamp.applied_at) <= _utc(at),
                             'RECORD_OUT_OF_SCOPE', record.id)
                self.journal = self.journal.append(*data)
            elif kind == 'blocked':
                return
            elif kind == 'policy':
                policy, supersedes = data
                current = self.policies.get(policy.month)
                previous = None if current is None else (current.id, current.version)
                identity = (policy.id, policy.version)
                _require(policy.account == self.account and previous == supersedes and identity not in self.policy_ids,
                         'POLICY_CONFLICT', policy.id)
                self.policies[policy.month] = policy
                self.policy_ids.add(identity)
            else:
                raise ValueError(f'Unknown financial event: {kind}')

    def _new(self, terms, at, authorized):
        _require(terms.id not in self.items, 'DUPLICATE_IDENTITY', terms.id)
        _require(all(timeline.terms.asset == terms.asset for timeline in self.items.values()
                     if timeline.terms.operation_id == terms.operation_id),
                 'OPERATION_ASSET_MISMATCH', terms.operation_id)
        self.items[terms.id] = _Timeline(terms, at, self.sequence, authorized)

    def _fact(self, fact, at):
        _require(fact.id not in self.fact_ids, 'DUPLICATE_IDENTITY', fact.id)
        timeline = self.items.get(fact.commitment_id)
        _require(timeline is not None, 'UNKNOWN_COMMITMENT', fact.commitment_id)
        timeline.record(fact, at, self.sequence)
        self.fact_ids.add(fact.id)

    def view(self, version, at, operation=None):
        _require(bool(self.book.sessions), 'UNKNOWN_SESSION', self.account)
        with localcontext(CONTEXT):
            results = {key: timeline.calculate() for key, timeline in self.items.items()}
            commitments = tuple(value[0] for value in results.values())
            margin = self._effective_coverage(results)
            session = self.book.sessions[-1]
            journal = self.journal.snapshot(self.account, as_of=at)
            losses, pending = journal.risk_inputs(session.config.operational_day)
            financial = project(
                session, version=version, at=at, commitments=tuple(
                    Commitment(item.id, item.operation_id, item.pending, item.opened) for item in commitments
                ), consumed_losses=losses, equity=self.equity, margin=margin, operation_id=operation,
                material_pending=(*pending, *(item.id for item in commitments
                                              if item.violations and (item.open_quantity or item.pending_quantity))),
            )
        return FinancialView(self.account, version, financial, commitments, self.journal,
                             tuple(self.policies.values()), self.margin, journal)

    def _effective_coverage(self, results):
        margin = self.margin
        if margin.coverage is None:
            return margin
        proof = margin.evidence
        cutoff = (_utc(proof.observed_at), self.observations[proof.id, proof.version][1])
        coverage = []
        for covered in margin.coverage:
            points = results[covered.commitment_id][1]
            at_reference = ZERO
            subsequent = []
            for instant, amount in points:
                if instant <= cutoff:
                    at_reference = amount
                else:
                    subsequent.append(amount)
            limits = (covered.amount, at_reference, *subsequent)
            if any(value is None for value in limits):
                return replace(margin, coverage=None)
            coverage.append(Coverage(covered.commitment_id, min(limits)))
        return replace(margin, coverage=tuple(coverage))


def _create_financial_tables(db):
    db.execute("""CREATE TABLE events (
            account TEXT NOT NULL, version INTEGER NOT NULL CHECK (version > 0),
            command_id TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL, applied_at TEXT NOT NULL,
            digest TEXT NOT NULL, actor TEXT NOT NULL, previous_state TEXT, new_state TEXT,
            PRIMARY KEY(account,version), UNIQUE(account,command_id)
        )""")
    db.execute("""CREATE TABLE checkpoints (
            account TEXT NOT NULL, version INTEGER NOT NULL, digest TEXT NOT NULL, state TEXT NOT NULL,
            PRIMARY KEY(account,version),
            FOREIGN KEY(account,version) REFERENCES events(account,version)
        )""")


def _schema(db, *, create=False):
    version = db.execute('PRAGMA user_version').fetchone()[0]
    identity = db.execute('PRAGMA application_id').fetchone()[0]
    if create and version == 0 and identity == 0:
        _require(db.execute('SELECT 1 FROM sqlite_schema LIMIT 1').fetchone() is None,
                 'INCOMPATIBLE_DATABASE', 'Only an empty financial database can be initialized.')
        _create_financial_tables(db)
        db.execute(f'PRAGMA application_id = {_APP_ID}')
        db.execute(f'PRAGMA user_version = {_VERSION}')
    else:
        _require(identity == _APP_ID and version == _VERSION,
                 'INCOMPATIBLE_DATABASE', f'Identity {identity}, version {version}.')


def _digest(previous, account, version, command, kind, body, applied_at, actor, previous_state, new_state):
    canonical = _dump((previous, account, version, command, kind, body, applied_at, actor, previous_state, new_state))
    return sha256(canonical.encode('ascii')).hexdigest()


def _copy_database(source, destination):
    source = Path(source).resolve(strict=True)
    destination = Path(destination).resolve()
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as original:
        _schema(original)
        with destination.open('xb'):
            pass
        try:
            with closing(sqlite3.connect(destination)) as target:
                original.backup(target)
                _schema(target)
                _require(target.execute('PRAGMA quick_check').fetchone() == ('ok',)
                         and target.execute('PRAGMA foreign_key_check').fetchone() is None,
                         'INCONSISTENT_DATABASE', str(destination))
        except BaseException:
            destination.unlink()
            raise
    return destination


def backup(source, destination):
    return _copy_database(source, destination)


def restore(source, destination):
    return _copy_database(source, destination)


class FinancialStore:
    """Local trusted command boundary. No order, wire protocol or GUI entry points."""

    def __init__(self, path, *, clock=None):
        self._clock = clock if clock is not None else lambda: datetime.now(timezone.utc)
        self._db = sqlite3.connect(path, timeout=15)
        self._embedded = False
        try:
            self._db.execute('PRAGMA foreign_keys = ON')
            with self._db:
                self._db.execute('BEGIN IMMEDIATE')
                _require(self._db.execute(
                    "SELECT 1 FROM sqlite_schema WHERE name='integration_accounts'"
                ).fetchone() is None, 'INTEGRATED_DATABASE', str(path))
                _schema(self._db, create=True)
        except BaseException:
            self._db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._db.close()

    @classmethod
    def _bind(cls, connection, clock):
        instance = cls.__new__(cls)
        instance._db = connection
        instance._clock = clock
        instance._embedded = True
        return instance

    @contextmanager
    def _writing(self):
        if self._embedded:
            _require(self._db.in_transaction, 'INTEGRATED_TRANSACTION_REQUIRED', 'tesouraria')
            yield
        else:
            with self._db:
                self._db.execute('BEGIN IMMEDIATE')
                yield

    def _read(self, account, version=None):
        state = _State(account)
        digest, latest, last_at = '', 0, None
        predicate = '' if version is None else ' AND e.version <= ?'
        params = (account,) if version is None else (account, version)
        saved_state = None
        for number, cmd, kind, body, applied_at, seal, actor, previous_state, new_state, checkpoint, saved_state in self._db.execute(
            'SELECT e.version,e.command_id,e.kind,e.body,e.applied_at,e.digest,e.actor,e.previous_state,e.new_state,c.digest,c.state '
            'FROM events e LEFT JOIN checkpoints c ON c.account=e.account AND c.version=e.version '
            'WHERE e.account=?' + predicate + ' ORDER BY e.version', params,
        ):
            digest = _digest(digest, account, number, cmd, kind, body, applied_at, actor, previous_state, new_state)
            _require(number == latest + 1 and checkpoint == seal == digest,
                     'INCONSISTENT_HISTORY', account)
            latest, last_at = number, datetime.fromisoformat(applied_at)
            with localcontext(CONTEXT):
                state.apply(kind, _read_wire(json.loads(body)), last_at)
        if latest:
            _require(saved_state == _dump(state.view(latest, last_at)), 'INCONSISTENT_PROJECTION', account)
        if version is not None:
            _require(latest == version and latest > 0, 'UNKNOWN_SNAPSHOT', str(version))
        return state, latest, digest, last_at

    def view(self, account, *, version=None):
        state, latest, _, at = self._read(account, version)
        if version is None:
            now = self._clock()
            _instant(now, 'clock')
            _require(at is None or _utc(now) >= _utc(at), 'CLOCK_WENT_BACKWARDS', account)
            at = now
        return state.view(latest, at)

    def risk_data_status(self, account, *, at=None):
        state, latest, _, last_at = self._read(account)
        instant = at or self._clock()
        view = state.view(latest, instant)
        from .treasury import RiskDataState, risk_data_state

        margin = risk_data_state(view.financial.margin.evidence, instant, view.financial.margin.reference_amount)
        equity = risk_data_state(view.financial.exposure.evidence, instant, view.financial.exposure.equity)
        if RiskDataState.MISSING in (margin, equity):
            return RiskDataState.MISSING
        if RiskDataState.EXPIRED in (margin, equity):
            return RiskDataState.EXPIRED
        return RiskDataState.VALID

    def _authorize(self, state, terms, external, at, version):
        from .treasury import RiskDataState, risk_data_state

        config = state.book.sessions[-1].config
        _require(at.astimezone(config.account_timezone).date() == config.operational_day,
                 'SESSION_OUTSIDE_OPERATIONAL_DAY', config.id)
        _require(external.account == state.account and external.asset == terms.asset,
                 'EXTERNAL_SCOPE_MISMATCH', terms.asset)
        external_state = risk_data_state(external.evidence, at)
        view = state.view(version, at, terms.operation_id)
        snapshot = view.financial
        margin_state = risk_data_state(snapshot.margin.evidence, at, snapshot.margin.reference_amount)
        equity_state = risk_data_state(snapshot.exposure.evidence, at, snapshot.exposure.equity)
        blocked = next((item for item in (external_state, margin_state, equity_state)
                        if item is not RiskDataState.VALID), None)
        if blocked is not None:
            return blocked, f'risk data {blocked.value}'
        remainder = sum(item.pending_quantity + item.open_quantity for item in view.commitments
                        if item.asset == terms.asset)
        _require(remainder <= external.maximum_quantity, 'EXTERNAL_LIMIT_EXCEEDED', terms.asset)
        unmeasured = tuple(code for code in snapshot.reasons if code != 'EXTERNAL_CONSTRAINTS_NOT_EVALUATED')
        _require(not unmeasured, 'ADMISSIBILITY_UNDETERMINED', ', '.join(unmeasured))
        risk = snapshot.risk
        with localcontext(CONTEXT):
            op_used = risk.operation_consumed + risk.operation_opened + risk.operation_pending
        _require(snapshot.margin.remaining >= ZERO and risk.remaining >= ZERO
                 and snapshot.exposure.internal_remaining >= ZERO and op_used <= risk.operation_limit,
                 'INSUFFICIENT_RESOURCES', terms.id)
        return RiskDataState.VALID, None

    def _append(self, account, command, kind, data, *, expected=None, actor='human'):
        _label(account, 'account')
        _label(command, 'command')
        body = _dump(data)
        with self._writing():
            existing = self._db.execute('SELECT kind,body,version FROM events WHERE account=? AND command_id=?',
                                        (account, command)).fetchone()
            if existing is not None:
                _require(existing[:2] == (kind, body), 'EVENT_CONFLICT', command)
                self._read(account, existing[2])
                return existing[2]
            state, latest, previous, last_at = self._read(account)
            now = self._clock()
            _instant(now, 'clock')
            at = _utc(now)
            _require(last_at is None or at >= last_at, 'CLOCK_WENT_BACKWARDS', account)
            if kind in {'reserve', 'amend'}:
                _require(type(expected) is int and expected == latest, 'OBSOLETE_SNAPSHOT', account)
            previous_state = _dump(state.view(latest, last_at or at)) if latest else None
            blocked = None
            if kind in {'reserve', 'amend'}:
                staged = deepcopy_state(state)
                with localcontext(CONTEXT):
                    staged.apply(kind, data, at)
                status, reason = self._authorize(staged, *data, at, latest + 1)
                if status.value != 'valid':
                    blocked = (status, reason)
                    kind = 'blocked'
                    data = (data, status.value, reason)
                    body = _dump(data)
                else:
                    state = staged
            else:
                with localcontext(CONTEXT):
                    state.apply(kind, data, at)
            version = latest + 1
            instant = at.isoformat()
            if blocked:
                state.apply('blocked', data, at)
            new_state = _dump(state.view(version, at))
            digest = _digest(previous, account, version, command, kind, body, instant, actor, previous_state, new_state)
            self._db.execute('INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?)',
                             (account, version, command, kind, body, instant, digest, actor, previous_state, new_state))
            self._db.execute('INSERT INTO checkpoints VALUES (?,?,?,?)',
                             (account, version, digest, new_state))
        if blocked:
            return BlockedAuthorization(version, blocked[0], blocked[1])
        return version

    def history(self, account, commitment_id=None):
        rows = self._db.execute(
            'SELECT version,command_id,kind,body,applied_at,actor,previous_state,new_state '
            'FROM events WHERE account=? ORDER BY version', (account,),
        ).fetchall()
        if commitment_id is None:
            return tuple(rows)
        selected = []
        for row in rows:
            body = row[3]
            if commitment_id in body:
                selected.append(row)
        return tuple(selected)

    def replay(self, account):
        """Rebuild the account from the append-only log and compare it with checkpoints."""
        state, latest, _, at = self._read(account)
        rebuilt = state.view(latest, at) if latest else None
        stored = None
        if latest:
            saved = self._db.execute('SELECT state FROM checkpoints WHERE account=? AND version=?',
                                     (account, latest)).fetchone()
            stored = saved[0] if saved else None
        return rebuilt, stored, rebuilt is not None and stored == _dump(rebuilt)

    def open_session(self, command, config):
        return self._append(config.account_id, command, 'open', (config,))

    def close_session(self, command, account, session_id):
        return self._append(account, command, 'close', (session_id,))

    def observe(self, command, account, *, margin=None, equity=None):
        _require((margin is None or isinstance(margin, MarginObservation))
                 and (equity is None or isinstance(equity, MoneyObservation))
                 and (margin is not None or equity is not None), 'INVALID_INPUT', 'observation')
        return self._append(account, command, 'observation', (margin, equity))

    def reserve(self, command, account, terms, external, *, expected_version):
        return self._append(account, command, 'reserve', (terms, external), expected=expected_version)

    def amend(self, command, account, terms, external, *, expected_version):
        return self._append(account, command, 'amend', (terms, external), expected=expected_version)

    def record_fact(self, account, fact):
        return self._append(account, fact.id, 'fact', (fact,))

    def record_external(self, account, identifier, asset, operation_id, fact):
        _require(fact.kind is FactKind.FILL and fact.commitment_id == identifier and fact.supersedes is None,
                 'INVALID_EXTERNAL_FACT', identifier)
        return self._append(account, fact.id, 'external',
                            (Terms(identifier, asset, operation_id, fact.quantity, _ZERO), fact))

    def reconcile(self, command, account, *records):
        _require(bool(records) and all(isinstance(row, (Movement, Charge, Report)) for row in records),
                 'INVALID_INPUT', 'records')
        return self._append(account, command, 'journal', records)

    def set_policy(self, command, account, policy, *, supersedes=None):
        return self._append(account, command, 'policy', (policy, supersedes))
