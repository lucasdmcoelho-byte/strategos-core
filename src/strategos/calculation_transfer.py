"""Map candidate wire values to the existing calculator with local parameters."""

from dataclasses import dataclass
from decimal import Decimal

from . import (
    SCHEMA_VERSION, CalculationError, Config, Costs, FixedProvision, Scenario,
    by_capital, by_displacement, by_objective, by_quantity, by_risk,
)


@dataclass(frozen=True)
class LocalProfile:
    id: str
    instrument: Config
    costs: Costs
    provision: FixedProvision | None = None
    trade_budget: Decimal | None = None
    daily_budget: Decimal | None = None
    exposure_budget: Decimal | None = None
    margin_quantity: int | None = None
    liquidity_quantity: int | None = None


def synthetic_profile():
    """Opt-in F1 fixture used by the terminal proof and tests."""
    return LocalProfile(
        'synthetic-F1', Config('synthetic-instrument', 100, Decimal('.01'), 1000000, Decimal('1000')),
        Costs('synthetic-costs', Decimal('2'), Decimal('.0001')),
        FixedProvision('synthetic-zero', Decimal('0')),
        Decimal('30'), Decimal('30'), Decimal('4000'), 400, 400,
    )


def _wire(value):
    return None if value is None else format(value, 'f')


def _amounts(result, calculation):
    if calculation is None:
        return
    for key, value in (
        ('gross', calculation.B), ('costs', calculation.C), ('after_costs', calculation.N),
        ('provision', calculation.delta_T), ('after_provision', calculation.L),
    ):
        result[key] = _wire(value)
    result['calculated_quantity'] = calculation.quantity
    if calculation.reason:
        result['reasons'].append(calculation.reason)


def calculate(profile, strategic_scenario, data):
    mode = data['calculation_mode']
    reasons = []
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

    used = {key: data[key] for key in required}
    if mode == 'capital':
        used.update({key: data[key] for key in ('adverse_exit', 'objective', 'selected')
                     if data.get(key) is not None})
    result['premises_used'] = used
    result['configurations'] = [profile.id, profile.instrument.id, profile.costs.id]
    if profile.provision is not None and mode in {'objective', 'displacement', 'capital'}:
        result['configurations'].append(profile.provision.id)

    inputs = {key: Decimal(value) if isinstance(value, str) else value
              for key, value in used.items()}
    entry = inputs['entry']
    calculation = None
    try:
        scenario = Scenario(data['scenario_id'], profile.instrument, profile.costs,
                            1 if strategic_scenario['side'] == 'buy' else -1,
                            entry, inputs.get('exit', entry))
        if mode == 'quantity':
            calculation = by_quantity(scenario, inputs['quantity'])
            result['status'] = 'CALCULATED'
        elif mode == 'objective':
            solution = by_objective(scenario, inputs['objective'], provision=profile.provision)
            result.update(status=solution.status, required=solution.required_quantity)
            calculation = solution.calculation
            if solution.reason:
                reasons.append(solution.reason)
        elif mode == 'displacement':
            solution = by_displacement(scenario, inputs['quantity'], inputs['objective'],
                                       provision=profile.provision)
            result.update(status=solution.status, displacement=_wire(solution.displacement),
                          exit_price=_wire(solution.exit_price))
            calculation = solution.calculation
            if solution.reason:
                reasons.append(solution.reason)
        elif mode == 'risk':
            solution = by_risk(scenario, adverse_exit=inputs['adverse_exit'],
                               trade_budget=profile.trade_budget, daily_budget=profile.daily_budget)
            result.update(status=solution.status, risk_quantity=solution.risk_quantity,
                          estimated_loss=_wire(solution.estimated_loss))
            if solution.reason:
                reasons.append(solution.reason)
        else:
            solution = by_capital(
                scenario, exposure_budget=profile.exposure_budget,
                margin_quantity_limit=profile.margin_quantity, liquidity_quantity_limit=profile.liquidity_quantity,
                adverse_exit=inputs.get('adverse_exit'), trade_budget=profile.trade_budget,
                daily_budget=profile.daily_budget, goal=inputs.get('objective'),
                selected_quantity=inputs.get('selected'), provision=profile.provision,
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
