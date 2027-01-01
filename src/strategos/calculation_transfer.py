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
        ('bruto', calculation.B), ('custos', calculation.C), ('apos_custos', calculation.N),
        ('provisao', calculation.delta_T), ('apos_provisao', calculation.L),
    ):
        result[key] = _wire(value)
    result['quantidade_calculada'] = calculation.quantity
    if calculation.reason:
        result['motivos'].append(calculation.reason)


def calculate(profile, strategic_scenario, data):
    mode = data['modalidade']
    reasons = []
    result = dict(cenario_id=data['cenario_id'], modalidade=mode, versao=SCHEMA_VERSION,
                  moeda='BRL', unidade_preco='BRL/acao', lado=strategic_scenario['lado'], configuracoes=[],
                  premissas_utilizadas={}, status='INDETERMINADO', motivos=reasons)
    if profile is None:
        reasons.append('CONFIGURACAO_PENDENTE:PERFIL_LOCAL')
    if strategic_scenario['lado'] == 'neutro':
        reasons.append('DADOS_INSUFICIENTES:DIRECAO')

    required = {
        'quantidade': ('entrada', 'saida', 'quantidade'),
        'objetivo': ('entrada', 'saida', 'objetivo'),
        'deslocamento': ('entrada', 'quantidade', 'objetivo'),
        'risco': ('entrada', 'saida_adversa'),
        'capital': ('entrada', 'saida'),
    }[mode]
    reasons.extend(f'DADOS_INSUFICIENTES:{key.upper()}' for key in required if data.get(key) is None)
    if reasons:
        return result

    used = {key: data[key] for key in required}
    if mode == 'capital':
        used.update({key: data[key] for key in ('saida_adversa', 'objetivo', 'selecionada')
                     if data.get(key) is not None})
    result['premissas_utilizadas'] = used
    result['configuracoes'] = [profile.id, profile.instrument.id, profile.costs.id]
    if profile.provision is not None and mode in {'objetivo', 'deslocamento', 'capital'}:
        result['configuracoes'].append(profile.provision.id)

    inputs = {key: Decimal(value) if isinstance(value, str) else value
              for key, value in used.items()}
    entry = inputs['entrada']
    calculation = None
    try:
        scenario = Scenario(data['cenario_id'], profile.instrument, profile.costs,
                            1 if strategic_scenario['lado'] == 'compra' else -1,
                            entry, inputs.get('saida', entry))
        if mode == 'quantidade':
            calculation = by_quantity(scenario, inputs['quantidade'])
            result['status'] = 'CALCULADO'
        elif mode == 'objetivo':
            solution = by_objective(scenario, inputs['objetivo'], provision=profile.provision)
            result.update(status=solution.status, requerida=solution.required_quantity)
            calculation = solution.calculation
            if solution.reason:
                reasons.append(solution.reason)
        elif mode == 'deslocamento':
            solution = by_displacement(scenario, inputs['quantidade'], inputs['objetivo'],
                                       provision=profile.provision)
            result.update(status=solution.status, deslocamento=_wire(solution.displacement),
                          preco_saida=_wire(solution.exit_price))
            calculation = solution.calculation
            if solution.reason:
                reasons.append(solution.reason)
        elif mode == 'risco':
            solution = by_risk(scenario, adverse_exit=inputs['saida_adversa'],
                               trade_budget=profile.trade_budget, daily_budget=profile.daily_budget)
            result.update(status=solution.status, quantidade_risco=solution.risk_quantity,
                          perda_estimada=_wire(solution.estimated_loss))
            if solution.reason:
                reasons.append(solution.reason)
        else:
            solution = by_capital(
                scenario, exposure_budget=profile.exposure_budget,
                margin_quantity_limit=profile.margin_quantity, liquidity_quantity_limit=profile.liquidity_quantity,
                adverse_exit=inputs.get('saida_adversa'), trade_budget=profile.trade_budget,
                daily_budget=profile.daily_budget, goal=inputs.get('objetivo'),
                selected_quantity=inputs.get('selecionada'), provision=profile.provision,
            )
            result.update(status=solution.status, requerida=solution.required_quantity,
                          admissivel=solution.admissible_quantity, selecionada=solution.selected_quantity,
                          quantidade_risco=solution.risk_quantity, objetivo_status=solution.objective_status,
                          selecao_status=solution.selection_status)
            reasons.extend(solution.reasons)
            if solution.objective_reason:
                reasons.append(solution.objective_reason)
            if solution.objective_status == 'META_INCOMPATIVEL':
                reasons.append(solution.objective_status)
            if solution.selection_status == 'QUANTIDADE_SELECIONADA_EXCEDENTE':
                reasons.append(solution.selection_status)
            calculation = solution.calculation
        _amounts(result, calculation)
    except CalculationError as error:
        result['status'] = error.code
        reasons.append(str(error))
    return result
