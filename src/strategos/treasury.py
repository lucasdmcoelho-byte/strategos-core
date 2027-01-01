"""Pure treasury domain. Snapshots are read-only projections of supplied facts."""

from dataclasses import dataclass, replace
from datetime import date, datetime, timezone, tzinfo
from decimal import Decimal, localcontext
from enum import Enum
from zoneinfo import ZoneInfo

from . import CONTEXT, CalculationError, _decimal


ZERO = Decimal(0)
INTERNAL_EXPOSURE_MULTIPLIER = 4


class TreasuryError(ValueError):
    def __init__(self, code, detail):
        self.code = code
        self.detail = detail
        super().__init__(f'{code}: {detail}')


def _require(condition, code, detail):
    if not condition:
        raise TreasuryError(code, detail)


def _money(value, name, *, optional=False, signed=False):
    if value is None and optional:
        return
    try:
        magnitude = value.copy_abs() if signed and type(value) is Decimal else value
        _decimal(magnitude, name)
    except CalculationError as error:
        raise TreasuryError(error.code, name) from error


def _label(value, name):
    _require(type(value) is str and bool(value.strip()) and len(value) <= 200, 'INVALID_INPUT', name)


def _instant(value, name):
    _require(isinstance(value, datetime) and value.utcoffset() is not None, 'INVALID_TIMESTAMP', name)


def _utc(value):
    return value.astimezone(timezone.utc)


def _clock_identity(clock):
    if isinstance(clock, ZoneInfo):
        return ('iana', clock.key)
    return ('fixed', clock.utcoffset(None))


def _unique(items, attr):
    keys = [getattr(item, attr) for item in items]
    _require(len(keys) == len(set(keys)), 'DUPLICATE_IDENTITY', attr)


def _sum_known(values):
    values = tuple(values)
    if any(value is None for value in values):
        return None
    return sum(values, ZERO)


class Verification(Enum):
    VALID = 'VALID'
    CONDITIONAL = 'CONDITIONAL'
    STALE = 'STALE'
    UNKNOWN = 'UNKNOWN'
    CONFLICTING = 'CONFLICTING'


class RiskDataState(Enum):
    """Explicit state of the risk evidence used to authorize a commitment."""

    VALID = 'valid'
    EXPIRED = 'expired'
    MISSING = 'missing'


def risk_data_state(evidence, at, amount=...):
    if evidence is None:
        return RiskDataState.MISSING
    status = evidence.status_at(at)
    if status is Verification.STALE:
        return RiskDataState.EXPIRED
    if status is not Verification.VALID:
        return RiskDataState.MISSING
    if amount is not ... and amount is None:
        return RiskDataState.MISSING
    return RiskDataState.VALID


class MarginBasis(Enum):
    GROSS = 'GROSS'
    NET = 'NET'


@dataclass(frozen=True)
class Evidence:
    id: str
    origin: str
    observed_at: datetime
    recorded_at: datetime
    version: str
    validity_criterion: str
    valid_until: datetime | None
    verification: Verification

    def __post_init__(self):
        for name in ('id', 'origin', 'version', 'validity_criterion'):
            _label(getattr(self, name), name)
        _instant(self.observed_at, 'observed_at')
        _instant(self.recorded_at, 'recorded_at')
        _require(_utc(self.observed_at) <= _utc(self.recorded_at), 'INVALID_TIMESTAMP', 'recorded_at')
        if self.valid_until is not None:
            _instant(self.valid_until, 'valid_until')
            _require(_utc(self.observed_at) < _utc(self.valid_until), 'INVALID_TIMESTAMP', 'valid_until')
        _require(isinstance(self.verification, Verification), 'INVALID_INPUT', 'verification')

    def status_at(self, at):
        _instant(at, 'at')
        if _utc(at) < _utc(self.recorded_at):
            return Verification.CONDITIONAL
        if self.verification is not Verification.VALID:
            return self.verification
        if self.valid_until is None:
            return Verification.UNKNOWN
        if _utc(at) >= _utc(self.valid_until):
            return Verification.STALE
        return Verification.VALID


@dataclass(frozen=True)
class MoneyObservation:
    evidence: Evidence
    amount: Decimal | None

    def __post_init__(self):
        _require(isinstance(self.evidence, Evidence), 'INVALID_INPUT', 'evidence')
        _money(self.amount, 'amount', optional=True)

    def status_at(self, at):
        status = self.evidence.status_at(at)
        if status is Verification.VALID and self.amount is None:
            return Verification.UNKNOWN
        return status


@dataclass(frozen=True)
class Coverage:
    commitment_id: str
    amount: Decimal

    def __post_init__(self):
        _label(self.commitment_id, 'commitment_id')
        _money(self.amount, 'amount')


@dataclass(frozen=True)
class MarginObservation:
    evidence: Evidence
    basis: MarginBasis
    amount: Decimal | None
    coverage: tuple[Coverage, ...] | None = None
    safety_covered: Decimal | None = None

    def __post_init__(self):
        _require(isinstance(self.evidence, Evidence), 'INVALID_INPUT', 'evidence')
        _require(isinstance(self.basis, MarginBasis), 'INVALID_INPUT', 'basis')
        _money(self.amount, 'amount', optional=True, signed=self.basis is MarginBasis.NET)
        _money(self.safety_covered, 'safety_covered', optional=True)
        if self.coverage is not None:
            _require(isinstance(self.coverage, tuple) and all(isinstance(item, Coverage) for item in self.coverage),
                     'INVALID_INPUT', 'coverage')
            _unique(self.coverage, 'commitment_id')
        if self.basis is MarginBasis.GROSS:
            _require(not self.coverage and self.safety_covered in (None, ZERO),
                     'INCOMPATIBLE_MARGIN_BASIS', 'Gross margin does not admit already covered deductions.')

    def status_at(self, at):
        status = self.evidence.status_at(at)
        if status is Verification.VALID and self.amount is None:
            return Verification.UNKNOWN
        return status


@dataclass(frozen=True)
class SessionConfig:
    id: str
    account_id: str
    operational_day: date
    margin: MarginObservation | None
    safety: Decimal | None
    net_goal: Decimal | None
    daily_risk: Decimal | None
    trade_risk: Decimal | None
    account_timezone: tzinfo | None = None

    def __post_init__(self):
        _label(self.id, 'id')
        _label(self.account_id, 'account_id')
        _require(type(self.operational_day) is date, 'INVALID_INPUT', 'operational_day')
        clock = self.account_timezone
        _require(clock is None or isinstance(clock, timezone)
                 or (isinstance(clock, ZoneInfo) and bool(clock.key)), 'INVALID_CANONICAL_TIMEZONE',
                 'Provide an identified IANA timezone or an explicit fixed offset.')
        _require(self.margin is None or isinstance(self.margin, MarginObservation),
                 'INVALID_INPUT', 'margin')
        for name in ('safety', 'net_goal', 'daily_risk', 'trade_risk'):
            _money(getattr(self, name), name, optional=True)


@dataclass(frozen=True)
class ConfirmedSession:
    config: SessionConfig
    confirmed_at: datetime
    closed_at: datetime | None = None

    def __post_init__(self):
        _require(isinstance(self.config, SessionConfig), 'INVALID_INPUT', 'config')
        _instant(self.confirmed_at, 'confirmed_at')
        config = self.config
        required = {
            'margin': None if config.margin is None else config.margin.amount,
            'safety': config.safety, 'net_goal': config.net_goal,
            'daily_risk': config.daily_risk, 'trade_risk': config.trade_risk,
        }
        missing = [key for key, value in required.items() if value is None]
        _require(not missing, 'INCOMPLETE_CONFIGURATION', ', '.join(missing))
        clock = config.account_timezone
        _require(clock is not None, 'MISSING_CANONICAL_TIMEZONE', config.account_id)
        opened = _utc(self.confirmed_at)
        _require(config.operational_day == opened.astimezone(clock).date(), 'OPERATIONAL_DAY_MISMATCH',
                 'The operational date must match the account canonical timezone.')
        _require(_utc(config.margin.evidence.recorded_at) <= opened,
                 'INVALID_TIMESTAMP', 'margin.recorded_at')
        if self.closed_at is not None:
            _instant(self.closed_at, 'closed_at')
            _require(_utc(self.closed_at) >= opened, 'INVALID_TIMESTAMP', 'closed_at')


@dataclass(frozen=True)
class SessionBook:
    """Pure transitions over the supplied session history, without storage."""

    sessions: tuple[ConfirmedSession, ...] = ()

    def __post_init__(self):
        _require(isinstance(self.sessions, tuple)
                 and all(isinstance(item, ConfirmedSession) for item in self.sessions),
                 'INVALID_INPUT', 'sessions')
        ids = set()
        days = set()
        previous_by_account = {}
        for session in sorted(self.sessions, key=lambda item: _utc(item.confirmed_at)):
            config = session.config
            account = config.account_id
            day_key = (account, config.operational_day)
            _require(config.id not in ids, 'DUPLICATE_IDENTITY', config.id)
            _require(day_key not in days, 'DAY_ALREADY_CONFIGURED', account)
            previous = previous_by_account.get(account)
            if previous is not None:
                _require(_clock_identity(previous.config.account_timezone) == _clock_identity(config.account_timezone),
                         'CANONICAL_TIMEZONE_MISMATCH', account)
                _require(previous.closed_at is not None
                         and _utc(previous.closed_at) <= _utc(session.confirmed_at),
                         'OVERLAPPING_SESSIONS', account)
            ids.add(config.id)
            days.add(day_key)
            previous_by_account[account] = session

    def confirm(self, config, *, now):
        session = ConfirmedSession(config, now)
        _require(not any(entry.config.id == config.id for entry in self.sessions),
                 'DUPLICATE_IDENTITY', config.id)
        for previous in self.sessions:
            if previous.config.account_id != config.account_id:
                continue
            _require(previous.closed_at is not None, 'SESSION_ACTIVE', config.account_id)
            _require(previous.config.operational_day != config.operational_day,
                     'DAY_ALREADY_CONFIGURED', config.account_id)
            _require(_utc(previous.closed_at) <= _utc(now), 'INVALID_TIMESTAMP', config.account_id)
        return SessionBook((*self.sessions, session)), session

    def close(self, identifier, *, now):
        _instant(now, 'now')
        for index, session in enumerate(self.sessions):
            if session.config.id == identifier:
                _require(session.closed_at is None, 'SESSION_CLOSED', identifier)
                finished = replace(session, closed_at=now)
                return SessionBook((*self.sessions[:index], finished, *self.sessions[index + 1:]))
        raise TreasuryError('UNKNOWN_SESSION', identifier)


@dataclass(frozen=True)
class Allocation:
    risk: Decimal | None
    margin: Decimal | None
    exposure: Decimal | None

    def __post_init__(self):
        for name in ('risk', 'margin', 'exposure'):
            _money(getattr(self, name), name, optional=True)


@dataclass(frozen=True)
class Commitment:
    id: str
    operation_id: str
    pending: Allocation
    opened: Allocation

    def __post_init__(self):
        _label(self.id, 'id')
        _label(self.operation_id, 'operation_id')
        _require(isinstance(self.pending, Allocation) and isinstance(self.opened, Allocation),
                 'INVALID_INPUT', 'Allocations')


@dataclass(frozen=True)
class ConsumedLoss:
    """Already recognized loss magnitude supplied by the future reconciliation layer."""

    id: str
    operation_id: str
    amount: Decimal

    def __post_init__(self):
        _label(self.id, 'id')
        _label(self.operation_id, 'operation_id')
        _money(self.amount, 'amount')


@dataclass(frozen=True)
class RiskProjection:
    daily_limit: Decimal
    operation_limit: Decimal
    consumed: Decimal | None
    opened: Decimal | None
    pending: Decimal | None
    remaining: Decimal | None
    free: Decimal | None
    deficit: Decimal | None
    operation_id: str | None
    operation_consumed: Decimal | None
    operation_opened: Decimal | None
    operation_pending: Decimal | None
    operation_capacity: Decimal | None


@dataclass(frozen=True)
class MarginProjection:
    basis: MarginBasis
    reference_amount: Decimal | None
    safety: Decimal
    pending: Decimal | None
    opened: Decimal | None
    covered_at_reference: Decimal | None
    uncovered: Decimal | None
    safety_covered_at_reference: Decimal | None
    safety_to_deduct: Decimal | None
    remaining: Decimal | None
    usable: Decimal | None
    deficit: Decimal | None
    evidence: Evidence
    validity: Verification


@dataclass(frozen=True)
class ExposureProjection:
    equity: Decimal | None
    evidence: Evidence | None
    validity: Verification
    pending: Decimal | None
    opened: Decimal | None
    internal_ceiling: Decimal | None
    internal_remaining: Decimal | None


@dataclass(frozen=True)
class TreasurySnapshot:
    session: ConfirmedSession
    version: int
    reference_at: datetime
    commitments: tuple[Commitment, ...] | None
    material_pending: tuple[str, ...]
    risk: RiskProjection
    margin: MarginProjection
    exposure: ExposureProjection
    admissibility: str
    reasons: tuple[str, ...]


def _component(commitments, phase, component):
    if commitments is None:
        return None
    return _sum_known(getattr(getattr(item, phase), component) for item in commitments)


def _losses(losses):
    return None if losses is None else _sum_known(item.amount for item in losses)


def _split(remaining):
    if remaining is None:
        return None, None
    return max(ZERO, remaining), max(ZERO, -remaining)


def _risk(config, commitments, losses, operation, blocked):
    pending = _component(commitments, 'pending', 'risk')
    opened = _component(commitments, 'opened', 'risk')
    consumed = _losses(losses)
    used = _sum_known((pending, opened, consumed))
    remaining = None if used is None else config.daily_risk - used
    free, deficit = _split(remaining)

    relevant_commitments = None if commitments is None else tuple(
        item for item in commitments if item.operation_id == operation
    )
    relevant_losses = None if losses is None else tuple(item for item in losses if item.operation_id == operation)
    op_open = _component(relevant_commitments, 'opened', 'risk')
    op_pending = _component(relevant_commitments, 'pending', 'risk')
    op_loss = _losses(relevant_losses)
    op_used = _sum_known((op_open, op_pending, op_loss))
    capacity = None
    if free is not None and op_used is not None and not blocked:
        capacity = min(free, max(ZERO, config.trade_risk - op_used))
    return RiskProjection(config.daily_risk, config.trade_risk, consumed, opened, pending, remaining,
                          free, deficit, operation, op_loss, op_open, op_pending, capacity)


def _margin(observation, safety, commitments, at):
    pending = _component(commitments, 'pending', 'margin')
    opened = _component(commitments, 'opened', 'margin')
    total = _sum_known((pending, opened))
    validity = observation.status_at(at)
    reasons = []
    if validity is not Verification.VALID:
        reasons.append(f'MARGIN_{validity.value}')
    if total is None:
        reasons.append('UNKNOWN_MARGIN_COMMITMENTS')

    if observation.basis is MarginBasis.GROSS:
        covered = ZERO
        uncovered = total
        covered_safety = ZERO
        safety_to_deduct = safety
    else:
        covered_safety = observation.safety_covered
        safety_to_deduct = ZERO if not safety else None
        if covered_safety is not None:
            safety_to_deduct = max(ZERO, safety - covered_safety)
        if safety_to_deduct is None:
            reasons.append('UNKNOWN_SAFETY_RESERVE_COVERAGE')
        covered = None
        uncovered = ZERO if total == ZERO else None
        if observation.coverage is not None:
            by_id = {item.commitment_id: item.amount for item in observation.coverage}
            covered = sum(by_id.values(), ZERO)
            if total is not None:
                uncovered = sum((max(ZERO, item.pending.margin + item.opened.margin - by_id.get(item.id, ZERO))
                                 for item in commitments), ZERO)
        elif total != ZERO:
            reasons.append('UNKNOWN_MARGIN_COVERAGE')

    remaining = None if reasons else observation.amount - safety_to_deduct - uncovered
    usable, deficit = _split(remaining)
    result = MarginProjection(observation.basis, observation.amount, safety, pending, opened, covered,
                              uncovered, covered_safety, safety_to_deduct, remaining, usable, deficit,
                              observation.evidence, validity)
    return result, reasons


def _exposure(equity, commitments, at):
    pending = _component(commitments, 'pending', 'exposure')
    opened = _component(commitments, 'opened', 'exposure')
    status = Verification.UNKNOWN if equity is None else equity.status_at(at)
    amount = None if equity is None else equity.amount
    evidence = None if equity is None else equity.evidence
    ceiling = amount * INTERNAL_EXPOSURE_MULTIPLIER if status is Verification.VALID else None
    used = _sum_known((pending, opened))
    remaining = None if ceiling is None or used is None else ceiling - used
    return ExposureProjection(amount, evidence, status, pending, opened, ceiling, remaining)


def project(session, *, version, at, commitments, consumed_losses, equity,
            margin=None, operation_id=None, material_pending=()):
    """Return an account projection from explicit, complete-or-unknown input groups.

    A tuple means the caller supplied the group; an empty tuple declares no items.
    None leaves the group unknown. This function never authorizes a commitment.
    """
    _require(isinstance(session, ConfirmedSession), 'INVALID_INPUT', 'session')
    _require(type(version) is int and version > 0, 'INVALID_INPUT', 'version')
    _instant(at, 'at')
    _require(_utc(at) >= _utc(session.confirmed_at), 'SNAPSHOT_BEFORE_SESSION', 'at')
    _require(margin is None or isinstance(margin, MarginObservation), 'INVALID_INPUT', 'margin')
    _require(equity is None or isinstance(equity, MoneyObservation), 'INVALID_INPUT', 'equity')
    if operation_id is not None:
        _label(operation_id, 'operation_id')
    for name, group, kind in (('commitments', commitments, Commitment),
                              ('consumed_losses', consumed_losses, ConsumedLoss)):
        if group is not None:
            _require(isinstance(group, tuple) and all(isinstance(item, kind) for item in group),
                     'INVALID_INPUT', name)
            _unique(group, 'id')
    _require(isinstance(material_pending, tuple), 'INVALID_INPUT', 'material_pending')
    for identifier in material_pending:
        _label(identifier, 'material_pending')

    reasons = []
    closed = session.closed_at is not None and _utc(session.closed_at) <= _utc(at)
    if closed:
        reasons.append('SESSION_CLOSED')
    if material_pending:
        reasons.append('MATERIAL_PENDING')

    config = session.config
    observation = config.margin if margin is None else margin
    with localcontext(CONTEXT):
        risk = _risk(config, commitments, consumed_losses, operation_id, closed or bool(material_pending))
        margin_result, margin_reasons = _margin(observation, config.safety, commitments, at)
        exposure = _exposure(equity, commitments, at)
    reasons.extend(margin_reasons)
    if risk.free is None:
        reasons.append('UNKNOWN_RISK')
    if exposure.validity is not Verification.VALID:
        reasons.append(f'EQUITY_{exposure.validity.value}')
    if exposure.opened is None or exposure.pending is None:
        reasons.append('UNKNOWN_COMMITTED_EXPOSURE')
    reasons.append('EXTERNAL_CONSTRAINTS_NOT_EVALUATED')
    return TreasurySnapshot(session, version, at, commitments, material_pending, risk, margin_result,
                            exposure, 'ADMISSIBILITY_UNDETERMINED', tuple(reasons))
