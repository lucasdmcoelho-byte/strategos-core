"""Pure treasury projections. Domain records live in treasury_types."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal, localcontext

from .settings import CONTEXT as CONTEXT, INTERNAL_EXPOSURE_MULTIPLIER as INTERNAL_EXPOSURE_MULTIPLIER, ZERO as ZERO
from .treasury_types import (
    Allocation as Allocation,
    Commitment as Commitment,
    ConfirmedSession as ConfirmedSession,
    ConsumedLoss as ConsumedLoss,
    Coverage as Coverage,
    Evidence as Evidence,
    ExposureProjection as ExposureProjection,
    MarginBasis as MarginBasis,
    MarginObservation as MarginObservation,
    MarginProjection as MarginProjection,
    MoneyObservation as MoneyObservation,
    RiskDataState as RiskDataState,
    RiskProjection as RiskProjection,
    SessionBook as SessionBook,
    SessionConfig as SessionConfig,
    TreasuryError as TreasuryError,
    TreasurySnapshot as TreasurySnapshot,
    Verification as Verification,
    _clock_identity as _clock_identity,
    _instant as _instant,
    _label as _label,
    _money as _money,
    _require as _require,
    _sum_known as _sum_known,
    _unique as _unique,
    _utc as _utc,
    risk_data_state as risk_data_state,
)


def _component(commitments: tuple[Commitment, ...] | None, phase: str, component: str) -> Decimal | None:
    if commitments is None:
        return None
    return _sum_known(getattr(getattr(item, phase), component) for item in commitments)


def _losses(losses: tuple[ConsumedLoss, ...] | None) -> Decimal | None:
    return None if losses is None else _sum_known(item.amount for item in losses)


def _known_margin(item: Commitment) -> Decimal:
    assert item.pending.margin is not None and item.opened.margin is not None
    return item.pending.margin + item.opened.margin


def _split(remaining: Decimal | None) -> tuple[Decimal | None, Decimal | None]:
    if remaining is None:
        return None, None
    return max(ZERO, remaining), max(ZERO, -remaining)


def _risk(config: SessionConfig, commitments: tuple[Commitment, ...] | None,
          losses: tuple[ConsumedLoss, ...] | None, operation: str | None, blocked: bool) -> RiskProjection:
    pending = _component(commitments, 'pending', 'risk')
    opened = _component(commitments, 'opened', 'risk')
    consumed = _losses(losses)
    used = _sum_known((pending, opened, consumed))
    assert config.daily_risk is not None and config.trade_risk is not None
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


def _margin(observation: MarginObservation, safety: Decimal, commitments: tuple[Commitment, ...] | None,
            at: datetime) -> tuple[MarginProjection, list[str]]:
    pending = _component(commitments, 'pending', 'margin')
    opened = _component(commitments, 'opened', 'margin')
    total = _sum_known((pending, opened))
    validity = observation.status_at(at)
    reasons: list[str] = []
    if validity is not Verification.VALID:
        reasons.append(f'MARGIN_{validity.value}')
    if total is None:
        reasons.append('UNKNOWN_MARGIN_COMMITMENTS')

    if observation.basis is MarginBasis.GROSS:
        covered: Decimal | None = ZERO
        uncovered: Decimal | None = total
        covered_safety: Decimal | None = ZERO
        safety_to_deduct: Decimal | None = safety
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
                assert commitments is not None
                uncovered = sum((max(ZERO, _known_margin(item) - by_id.get(item.id, ZERO))
                                 for item in commitments), ZERO)
        elif total != ZERO:
            reasons.append('UNKNOWN_MARGIN_COVERAGE')

    remaining = None if reasons or observation.amount is None or safety_to_deduct is None or uncovered is None else (
        observation.amount - safety_to_deduct - uncovered
    )
    usable, deficit = _split(remaining)
    result = MarginProjection(observation.basis, observation.amount, safety, pending, opened, covered,
                              uncovered, covered_safety, safety_to_deduct, remaining, usable, deficit,
                              observation.evidence, validity)
    return result, reasons


def _exposure(equity: MoneyObservation | None, commitments: tuple[Commitment, ...] | None,
              at: datetime) -> ExposureProjection:
    pending = _component(commitments, 'pending', 'exposure')
    opened = _component(commitments, 'opened', 'exposure')
    status = Verification.UNKNOWN if equity is None else equity.status_at(at)
    amount = None if equity is None else equity.amount
    evidence = None if equity is None else equity.evidence
    ceiling = amount * INTERNAL_EXPOSURE_MULTIPLIER if status is Verification.VALID and amount is not None else None
    used = _sum_known((pending, opened))
    remaining = None if ceiling is None or used is None else ceiling - used
    return ExposureProjection(amount, evidence, status, pending, opened, ceiling, remaining)


def project(session: ConfirmedSession, *, version: int, at: datetime,
            commitments: tuple[Commitment, ...] | None, consumed_losses: tuple[ConsumedLoss, ...] | None,
            equity: MoneyObservation | None, margin: MarginObservation | None = None,
            operation_id: str | None = None, material_pending: tuple[str, ...] = ()) -> TreasurySnapshot:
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

    reasons: list[str] = []
    closed = session.closed_at is not None and _utc(session.closed_at) <= _utc(at)
    if closed:
        reasons.append('SESSION_CLOSED')
    if material_pending:
        reasons.append('MATERIAL_PENDING')

    config = session.config
    observation = config.margin if margin is None else margin
    assert observation is not None and config.safety is not None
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
