"""Map candidate wire values to the existing calculator with local parameters."""
from __future__ import annotations


from dataclasses import dataclass
from decimal import Decimal

from . import (
    SCHEMA_VERSION, CalculationError, Config, Costs, FixedProvision, Scenario,
    by_capital, by_displacement, by_objective, by_quantity, by_risk,
)
from typing import cast

from .calculation_transfer_types import LocalProfile as LocalProfile
from .calculation_types import Result as Result




def synthetic_profile() -> LocalProfile:
    """Opt-in F1 fixture used by the terminal proof and tests."""
    return LocalProfile(
        'synthetic-F1', Config('synthetic-instrument', 100, Decimal('.01'), 1000000, Decimal('1000')),
        Costs('synthetic-costs', Decimal('2'), Decimal('.0001')),
        FixedProvision('synthetic-zero', Decimal('0')),
        Decimal('30'), Decimal('30'), Decimal('4000'), 400, 400,
    )


def _wire(value: Decimal | None) -> str | None:
    return None if value is None else format(value, 'f')


def _amounts(result: dict[str, object], calculation: Result | None) -> None:
    if calculation is None:
        return
    for key, value in (
        ('gross', calculation.B), ('costs', calculation.C), ('after_costs', calculation.N),
        ('provision', calculation.delta_T), ('after_provision', calculation.L),
    ):
        result[key] = _wire(value)
    result['calculated_quantity'] = calculation.quantity
    if calculation.reason:
        reasons = result['reasons']
        assert isinstance(reasons, list)
        reasons.append(calculation.reason)


def calculate(profile: LocalProfile | None, strategic_scenario: dict[str, object], data: dict[str, object]) -> dict[str, object]:
    mode = data['calculation_mode']
    assert isinstance(mode, str)
    reasons: list[str] = []
    result = dict(scenario_id=data['scenario_id'], calculation_mode=mode, version=SCHEMA_VERSION,
                  currency='BRL', price_unit='BRL/share', side=strategic_scenario['side'], configurations=[],
                  premises_used={}, status='UNDETERMINED', reasons=reasons)
    if profile is None:
        reasons.append('PENDING_CONFIGURATION:LOCAL_PROFILE')
    if strategic_scenario['side'] == 'neutral':
        reasons.append('INSUFFICIENT_DATA:DIRECTION')

    required = {
        'quantity': ('entry', 'exit', 'quantity'),
        'objective': ('entry', 'exit', 'objective'),
        'displacement': ('entry', 'quantity', 'objective'),
        'risk': ('entry', 'adverse_exit'),
        'capital': ('entry', 'exit'),
    }[mode]
    reasons.extend(f'INSUFFICIENT_DATA:{key.upper()}' for key in required if data.get(key) is None)
    if reasons:
        return result
    assert profile is not None

    used = {key: data[key] for key in required}
    if mode == 'capital':
        used.update({key: data[key] for key in ('adverse_exit', 'objective', 'selected')
                     if data.get(key) is not None})
    result['premises_used'] = used
    result['configurations'] = [profile.id, profile.instrument.id, profile.costs.id]
    if profile.provision is not None and mode in {'objective', 'displacement', 'capital'}:
        configurations = result['configurations']
        assert isinstance(configurations, list)
        configurations.append(profile.provision.id)

    inputs = {key: Decimal(value) if isinstance(value, str) else value
              for key, value in used.items()}
    entry = cast(Decimal, inputs['entry'])
    calculation = None
    try:
        scenario_id = data['scenario_id']
        assert isinstance(scenario_id, str)
        exit_price = inputs.get('exit', entry)
        assert isinstance(exit_price, Decimal)
        scenario = Scenario(scenario_id, profile.instrument, profile.costs,
                            1 if strategic_scenario['side'] == 'buy' else -1,
                            entry, exit_price)
        if mode == 'quantity':
            quantity = inputs['quantity']
            assert isinstance(quantity, int)
            calculation = by_quantity(scenario, quantity)
            result['status'] = 'CALCULATED'
        elif mode == 'objective':
            objective = inputs['objective']
            assert isinstance(objective, Decimal)
            objective_solution = by_objective(scenario, objective, provision=profile.provision)
            result.update(status=objective_solution.status, required=objective_solution.required_quantity)
            calculation = objective_solution.calculation
            if objective_solution.reason:
                reasons.append(objective_solution.reason)
        elif mode == 'displacement':
            quantity = inputs['quantity']
            objective = inputs['objective']
            assert isinstance(quantity, int) and isinstance(objective, Decimal)
            displacement_solution = by_displacement(scenario, quantity, objective,
                                       provision=profile.provision)
            result.update(status=displacement_solution.status, displacement=_wire(displacement_solution.displacement),
                          exit_price=_wire(displacement_solution.exit_price))
            calculation = displacement_solution.calculation
            if displacement_solution.reason:
                reasons.append(displacement_solution.reason)
        elif mode == 'risk':
            adverse = inputs['adverse_exit']
            assert isinstance(adverse, Decimal)
            risk_solution = by_risk(scenario, adverse_exit=adverse,
                               trade_budget=profile.trade_budget, daily_budget=profile.daily_budget)
            result.update(status=risk_solution.status, risk_quantity=risk_solution.risk_quantity,
                          estimated_loss=_wire(risk_solution.estimated_loss))
            if risk_solution.reason:
                reasons.append(risk_solution.reason)
        else:
            adverse_exit = inputs.get('adverse_exit')
            goal = inputs.get('objective')
            selected = inputs.get('selected')
            assert adverse_exit is None or isinstance(adverse_exit, Decimal)
            assert goal is None or isinstance(goal, Decimal)
            assert selected is None or isinstance(selected, int)
            solution = by_capital(
                scenario, exposure_budget=profile.exposure_budget,
                margin_quantity_limit=profile.margin_quantity, liquidity_quantity_limit=profile.liquidity_quantity,
                adverse_exit=adverse_exit, trade_budget=profile.trade_budget,
                daily_budget=profile.daily_budget, goal=goal,
                selected_quantity=selected, provision=profile.provision,
            )
            result.update(status=solution.status, required=solution.required_quantity,
                          admissible=solution.admissible_quantity, selected=solution.selected_quantity,
                          risk_quantity=solution.risk_quantity, objective_status=solution.objective_status,
                          selection_status=solution.selection_status)
            reasons.extend(solution.reasons)
            if solution.objective_reason:
                reasons.append(solution.objective_reason)
            if solution.objective_status == 'GOAL_INCOMPATIBLE':
                reasons.append(solution.objective_status)
            if solution.selection_status == 'SELECTED_QUANTITY_EXCESS':
                reasons.append(solution.selection_status)
            calculation = solution.calculation
        _amounts(result, calculation)
    except CalculationError as error:
        result['status'] = error.code
        reasons.append(str(error))
    return result
