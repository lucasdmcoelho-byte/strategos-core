"""Pure calculation functions. Records and validators live in calculation_types."""
from dataclasses import replace
from decimal import Decimal, ROUND_HALF_UP, localcontext
from math import lcm

from collections.abc import Callable

from .calculation_types import (
    CalculationError as CalculationError,
    CapitalResult as CapitalResult,
    Config as Config,
    Costs as Costs,
    DisplacementResult as DisplacementResult,
    FixedProvision as FixedProvision,
    ObjectiveResult as ObjectiveResult,
    ProjectedProvision as ProjectedProvision,
    Provision as Provision,
    Result as Result,
    RiskResult as RiskResult,
    Scenario as Scenario,
    _decimal as _decimal,
    _fail as _fail,
    _integer as _integer,
    _price as _price,
    _quantity as _quantity,
)
from .settings import CONTEXT as CONTEXT, SCHEMA_VERSION as SCHEMA_VERSION


def _first_true(start: int, stop: int, predicate: Callable[[int], bool]) -> int:
    """Find the first true index in a monotone half-open interval, or stop."""
    while start < stop:
        middle = (start + stop) // 2
        if predicate(middle):
            stop = middle
        else:
            start = middle + 1
    return start


def _with_provision(calculation: Result, provision: Provision | None) -> Result:
    if provision is None:
        return calculation
    with localcontext(CONTEXT):
        delta = provision.amount(calculation.N)
        return replace(calculation, config_ids=(*calculation.config_ids[:2], provision.id),
                       delta_T=delta, L=calculation.N - delta, reason=None)


def _check_provision(provision: object) -> None:
    if provision is not None and type(provision) not in (FixedProvision, ProjectedProvision):
        _fail('INVALID_INPUT', 'provision')


def validate_new_entry(s: Scenario, *, target: Decimal, invalidation: Decimal,
                       displacement: Decimal) -> None:
    """Check new-entry references. Displacement is favorable BRL per share."""
    if type(s) is not Scenario:
        _fail('INVALID_INPUT', 'scenario')
    _price(target, s.config)
    _price(invalidation, s.config)
    if type(displacement) is not Decimal or not displacement.is_finite():
        _fail('INVALID_INPUT', 'displacement requires finite Decimal')
    with localcontext(CONTEXT):
        favorable_move = s.direction * (target - s.entry)
        if favorable_move <= 0 or s.direction * (invalidation - s.entry) >= 0:
            _fail('INCOHERENT_DIRECTION', 'target or invalidation')
        if displacement != favorable_move:
            _fail('INVALID_INPUT', 'displacement does not match target')


def by_quantity(s: Scenario, quantity: int, *, provision: Provision | None = None) -> Result:
    if type(s) is not Scenario:
        _fail('INVALID_INPUT', 'scenario')
    _quantity(quantity, s.config)
    with localcontext(CONTEXT):
        gross, cost = _gross_and_cost(s, quantity, s.exit)
        net = gross - cost
        result = Result(SCHEMA_VERSION, s.id, (s.config.id, s.costs.id, None),
                        quantity, gross, cost, net, None, None, 'PENDING_CONFIGURATION:PROVISION')
        _check_provision(provision)
        return _with_provision(result, provision)


def _net_at_least(calculation: Result, goal: Decimal) -> bool:
    assert calculation.L is not None
    return calculation.L >= goal


def _gross_and_cost(s: Scenario, quantity: int, exit_price: Decimal) -> tuple[Decimal, Decimal]:
    gross = quantity * s.direction * (exit_price - s.entry)
    cost = s.costs.fixed + s.costs.bilateral_rate * quantity * (s.entry + exit_price)
    return gross, cost


def by_objective(s: Scenario, goal: Decimal | None = None, *,
                 provision: FixedProvision | None = None) -> ObjectiveResult:
    if type(s) is not Scenario:
        _fail('INVALID_INPUT', 'scenario')
    _check_provision(provision)
    if goal is None:
        return ObjectiveResult('UNDETERMINED', 'INSUFFICIENT_DATA:OBJECTIVE')
    _decimal(goal, 'goal', positive=True)
    if provision is None:
        return ObjectiveResult('UNDETERMINED', 'PENDING_CONFIGURATION:PROVISION')

    lot = s.config.lot
    with localcontext(CONTEXT):
        first = _with_provision(by_quantity(s, lot), provision)
        assert first.L is not None
        if first.L >= goal:
            return ObjectiveResult('CALCULATED', required_quantity=lot, calculation=first)
        unit_net = s.direction * (s.exit - s.entry) - s.costs.bilateral_rate * (s.entry + s.exit)
        if unit_net <= 0:
            return ObjectiveResult('NO_SOLUTION', 'NON_INCREASING_RESULT')

        stop = s.config.max_quantity // lot + 1
        index = _first_true(
            2, stop, lambda i: _net_at_least(by_quantity(s, i * lot, provision=provision), goal),
        )
        if index == stop:
            return ObjectiveResult('OUTSIDE_CALCULABLE_DOMAIN', 'QUANTITY_LIMIT')
        quantity = index * lot
        return ObjectiveResult('CALCULATED', required_quantity=quantity,
                               calculation=_with_provision(by_quantity(s, quantity), provision))


def _supported_exit_at_or_beyond(price: Decimal, config: Config, direction: int) -> Decimal | None:
    """Find the next tick representable under the price precision limits."""
    units = int(price.scaleb(8))
    tick = int(config.tick.scaleb(8))
    ceiling = int(config.max_price.scaleb(8))
    while 0 < units <= ceiling:
        digits = len(str(units))
        lower = 10 ** (digits - 1)
        upper = min(10 ** digits - 1, ceiling)
        # Within a magnitude band, larger prices need trailing zeroes
        # to fit the 18-digit coefficient allowed by _decimal.
        step = lcm(tick, 10 ** max(0, digits - 18))
        if direction == 1:
            candidate = ((units + step - 1) // step) * step
            if candidate <= upper:
                break
            units = upper + 1
        else:
            candidate = (units // step) * step
            if candidate >= lower:
                break
            units = lower - 1
    else:
        return None

    result = Decimal(candidate).scaleb(-8).normalize()
    exponent = result.as_tuple().exponent
    if isinstance(exponent, int) and exponent > 12:
        result = result.quantize(Decimal('1'))
    return result


def by_displacement(s: Scenario, quantity: int | None = None, goal: Decimal | None = None, *,
                    provision: FixedProvision | None = None) -> DisplacementResult:
    if type(s) is not Scenario:
        _fail('INVALID_INPUT', 'scenario')
    _check_provision(provision)
    if quantity is not None:
        _quantity(quantity, s.config)
    if goal is not None:
        _decimal(goal, 'goal', positive=True)
    if quantity is None:
        return DisplacementResult('UNDETERMINED', 'INSUFFICIENT_DATA:QUANTITY')
    if goal is None:
        return DisplacementResult('UNDETERMINED', 'INSUFFICIENT_DATA:OBJECTIVE')
    if provision is None:
        return DisplacementResult('UNDETERMINED', 'PENDING_CONFIGURATION:PROVISION')

    with localcontext(CONTEXT):
        tick = s.config.tick
        # With a bilateral rate below 1, net strictly increases along
        # favorable ticks for both directions.
        distance = s.config.max_price - s.entry if s.direction == 1 else s.entry - tick
        stop = int(distance // tick) + 1

        def meets_goal(index: int) -> bool:
            price = s.entry + s.direction * index * tick
            gross, cost = _gross_and_cost(s, quantity, price)
            net = gross - cost
            return net - provision.amount(net) >= goal

        index = _first_true(1, stop, meets_goal)
        if index < stop:
            threshold = s.entry + s.direction * index * tick
            price = _supported_exit_at_or_beyond(threshold, s.config, s.direction)
            if price is not None:
                candidate = replace(s, exit=price)
                calculation = _with_provision(by_quantity(candidate, quantity), provision)
                return DisplacementResult('CALCULATED', displacement=s.direction * (price - s.entry),
                                          exit_price=price, calculation=calculation)
        if s.direction == -1:
            return DisplacementResult('NO_SOLUTION', 'POSITIVE_PRICE_LIMIT')
        return DisplacementResult('OUTSIDE_CALCULABLE_DOMAIN', 'PRICE_LIMIT')


def by_risk(s: Scenario, *, adverse_exit: Decimal | None = None,
            trade_budget: Decimal | None = None,
            daily_budget: Decimal | None = None) -> RiskResult:
    """Size against an explicit adverse exit and usable budgets in BRL."""
    if type(s) is not Scenario:
        _fail('INVALID_INPUT', 'scenario')
    if trade_budget is not None:
        _decimal(trade_budget, 'trade_budget')
    if daily_budget is not None:
        _decimal(daily_budget, 'daily_budget')
    if adverse_exit is None:
        return RiskResult('UNDETERMINED', 'INSUFFICIENT_DATA:ADVERSE_EXIT')

    adverse = replace(s, exit=adverse_exit)
    with localcontext(CONTEXT):
        if s.direction * (adverse.exit - s.entry) > 0:
            _fail('INCOHERENT_DIRECTION', 'adverse_exit')
        if trade_budget is None:
            return RiskResult('UNDETERMINED', 'PENDING_CONFIGURATION:TRADE_RISK')
        if daily_budget is None:
            return RiskResult('UNDETERMINED', 'PENDING_CONFIGURATION:DAILY_RISK')

        budget = min(trade_budget, daily_budget)
        lot = s.config.lot

        def loss(index: int) -> Decimal:
            return max(Decimal(0), -by_quantity(adverse, index * lot).N)

        # On an adverse or flat exit, loss is nondecreasing with size.
        first_excess = _first_true(1, s.config.max_quantity // lot + 1,
                                   lambda i: loss(i) > budget)
        last_allowed = first_excess - 1
        return RiskResult('CALCULATED', risk_quantity=last_allowed * lot,
                          estimated_loss=loss(last_allowed) if last_allowed else Decimal(0))


def by_capital(
    s: Scenario, *,
    exposure_budget: Decimal | None = None,
    margin_quantity_limit: int | None = None,
    liquidity_quantity_limit: int | None = None,
    adverse_exit: Decimal | None = None,
    trade_budget: Decimal | None = None,
    daily_budget: Decimal | None = None,
    goal: Decimal | None = None,
    selected_quantity: int | None = None,
    provision: FixedProvision | None = None,
    adverse_entry: Decimal | None = None,
    exposure_entry: Decimal | None = None,
) -> CapitalResult:
    """Intersect upper bounds. Exposure is in BRL and other caps are in shares."""
    if type(s) is not Scenario:
        _fail('INVALID_INPUT', 'scenario')
    _check_provision(provision)
    if selected_quantity is not None:
        _quantity(selected_quantity, s.config)

    reasons: list[str] = []
    lot = s.config.lot
    max_lots = s.config.max_quantity // lot
    exposure_quantity: int | None = None
    if exposure_budget is None:
        reasons.append('PENDING_CONFIGURATION:EXPOSURE')
    else:
        _decimal(exposure_budget, 'exposure_budget')
        price = s.entry if exposure_entry is None else exposure_entry
        _price(price, s.config)
        with localcontext(CONTEXT):
            exposure_lots = int(exposure_budget // (lot * price))
            exposure_quantity = min(max_lots, exposure_lots) * lot

    margin_quantity: int | None = None
    if margin_quantity_limit is None:
        reasons.append('PENDING_CONFIGURATION:MARGIN')
    else:
        _integer(margin_quantity_limit, 'margin_quantity_limit', minimum=0)
        margin_quantity = min(max_lots, margin_quantity_limit // lot) * lot

    liquidity_quantity: int | None = None
    if liquidity_quantity_limit is None:
        reasons.append('INSUFFICIENT_DATA:LIQUIDITY')
    else:
        _integer(liquidity_quantity_limit, 'liquidity_quantity_limit', minimum=0)
        liquidity_quantity = min(max_lots, liquidity_quantity_limit // lot) * lot

    risk_scenario = s if adverse_entry is None else replace(s, entry=adverse_entry)
    risk = by_risk(risk_scenario, adverse_exit=adverse_exit, trade_budget=trade_budget, daily_budget=daily_budget)
    if risk.reason is not None:
        reasons.append(risk.reason)

    admissible: int | None = None
    calculation: Result | None = None
    status = 'ADMISSIBILITY_UNDETERMINED'
    if not reasons:
        assert exposure_quantity is not None and margin_quantity is not None
        assert liquidity_quantity is not None and risk.risk_quantity is not None
        admissible = min(exposure_quantity, margin_quantity, liquidity_quantity, risk.risk_quantity)
        status = 'CALCULATED'
        if admissible > 0:
            calculation = _with_provision(by_quantity(s, admissible), provision)

    selection_status: str | None = None
    if selected_quantity is not None:
        if admissible is None:
            selection_status = 'ADMISSIBILITY_UNDETERMINED'
        elif selected_quantity > admissible:
            selection_status = 'SELECTED_QUANTITY_EXCESS'
        else:
            selection_status = 'SELECTED_QUANTITY_ADMISSIBLE'

    required: int | None = None
    objective_status: str | None = None
    objective_reason: str | None = None
    if goal is not None:
        objective = by_objective(s, goal, provision=provision)
        required = objective.required_quantity
        objective_status = objective.status
        objective_reason = objective.reason
        if required is not None:
            if admissible is None:
                objective_status = 'ADMISSIBILITY_UNDETERMINED'
            elif required > admissible:
                objective_status = 'GOAL_INCOMPATIBLE'
            else:
                objective_status = 'GOAL_COMPATIBLE'

    return CapitalResult(
        status=status, reasons=tuple(reasons), risk_quantity=risk.risk_quantity,
        exposure_quantity=exposure_quantity, margin_quantity=margin_quantity,
        liquidity_quantity=liquidity_quantity, required_quantity=required,
        admissible_quantity=admissible, selected_quantity=selected_quantity,
        objective_status=objective_status, objective_reason=objective_reason,
        selection_status=selection_status, calculation=calculation,
    )


def display(value: Decimal) -> str:
    with localcontext(CONTEXT):
        return format(value.quantize(Decimal('.01'), rounding=ROUND_HALF_UP), '.2f')
