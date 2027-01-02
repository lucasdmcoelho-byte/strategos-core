"""Treasury enums, data classes, and domain validators."""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone, tzinfo
from decimal import Decimal
from enum import Enum
from zoneinfo import ZoneInfo

from .calculation_types import CalculationError as CalculationError, _decimal as _decimal
from .settings import ZERO as ZERO

class TreasuryError(ValueError):
    def __init__(self, code: str, detail: str) -> None:
        self.code = code
        self.detail = detail
        super().__init__(f'{code}: {detail}')


def _require(condition: object, code: str, detail: str) -> None:
    if not condition:
        raise TreasuryError(code, detail)


def _money(value: object, name: str, *, optional: bool = False, signed: bool = False) -> None:
    if value is None and optional:
        return
    try:
        magnitude = value.copy_abs() if signed and isinstance(value, Decimal) else value
        _decimal(magnitude, name)
    except CalculationError as error:
        raise TreasuryError(error.code, name) from error


def _label(value: object, name: str) -> None:
    _require(type(value) is str and bool(value.strip()) and len(value) <= 200, 'INVALID_INPUT', name)


def _instant(value: object, name: str) -> None:
    _require(isinstance(value, datetime) and value.utcoffset() is not None, 'INVALID_TIMESTAMP', name)


def _utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc)


def _clock_identity(clock: tzinfo | None) -> tuple[str, object]:
    if isinstance(clock, ZoneInfo):
        return ('iana', clock.key)
    if clock is None:
        return ('fixed', None)
    return ('fixed', clock.utcoffset(None))


def _unique(items: Iterable[object], attr: str) -> None:
    keys = [getattr(item, attr) for item in items]
    _require(len(keys) == len(set(keys)), 'DUPLICATE_IDENTITY', attr)


def _sum_known(values: Iterable[Decimal | None]) -> Decimal | None:
    known = tuple(values)
    if any(value is None for value in known):
        return None
    return sum((value for value in known if value is not None), ZERO)


def risk_data_state(evidence: Evidence | None, at: datetime, amount: object = ...) -> RiskDataState:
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

    def __post_init__(self) -> None:
        for name in ('id', 'origin', 'version', 'validity_criterion'):
            _label(getattr(self, name), name)
        _instant(self.observed_at, 'observed_at')
        _instant(self.recorded_at, 'recorded_at')
        _require(_utc(self.observed_at) <= _utc(self.recorded_at), 'INVALID_TIMESTAMP', 'recorded_at')
        if self.valid_until is not None:
            _instant(self.valid_until, 'valid_until')
            _require(_utc(self.observed_at) < _utc(self.valid_until), 'INVALID_TIMESTAMP', 'valid_until')
        _require(isinstance(self.verification, Verification), 'INVALID_INPUT', 'verification')

    def status_at(self, at: datetime) -> Verification:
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

    def __post_init__(self) -> None:
        _require(isinstance(self.evidence, Evidence), 'INVALID_INPUT', 'evidence')
        _money(self.amount, 'amount', optional=True)

    def status_at(self, at: datetime) -> Verification:
        status = self.evidence.status_at(at)
        if status is Verification.VALID and self.amount is None:
            return Verification.UNKNOWN
        return status

@dataclass(frozen=True)
class Coverage:
    commitment_id: str
    amount: Decimal

    def __post_init__(self) -> None:
        _label(self.commitment_id, 'commitment_id')
        _money(self.amount, 'amount')

@dataclass(frozen=True)
class MarginObservation:
    evidence: Evidence
    basis: MarginBasis
    amount: Decimal | None
    coverage: tuple[Coverage, ...] | None = None
    safety_covered: Decimal | None = None

    def __post_init__(self) -> None:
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

    def status_at(self, at: datetime) -> Verification:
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

    def __post_init__(self) -> None:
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

    def __post_init__(self) -> None:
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
        assert clock is not None and config.margin is not None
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

    def __post_init__(self) -> None:
        _require(isinstance(self.sessions, tuple)
                 and all(isinstance(item, ConfirmedSession) for item in self.sessions),
                 'INVALID_INPUT', 'sessions')
        ids = set()
        days = set()
        previous_by_account: dict[str, ConfirmedSession] = {}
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

    def confirm(self, config: SessionConfig, *, now: datetime) -> tuple[SessionBook, ConfirmedSession]:
        session = ConfirmedSession(config, now)
        _require(not any(entry.config.id == config.id for entry in self.sessions),
                 'DUPLICATE_IDENTITY', config.id)
        for previous in self.sessions:
            if previous.config.account_id != config.account_id:
                continue
            _require(previous.closed_at is not None, 'SESSION_ACTIVE', config.account_id)
            assert previous.closed_at is not None
            _require(previous.config.operational_day != config.operational_day,
                     'DAY_ALREADY_CONFIGURED', config.account_id)
            _require(_utc(previous.closed_at) <= _utc(now), 'INVALID_TIMESTAMP', config.account_id)
        return SessionBook((*self.sessions, session)), session

    def close(self, identifier: str, *, now: datetime) -> SessionBook:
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

    def __post_init__(self) -> None:
        for name in ('risk', 'margin', 'exposure'):
            _money(getattr(self, name), name, optional=True)

@dataclass(frozen=True)
class Commitment:
    id: str
    operation_id: str
    pending: Allocation
    opened: Allocation

    def __post_init__(self) -> None:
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

    def __post_init__(self) -> None:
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

