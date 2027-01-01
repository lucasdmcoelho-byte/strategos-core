"""Pure, deterministic, synthetic-policy-compatible calculation core."""
from dataclasses import dataclass, replace
from decimal import Decimal, Context, localcontext, ROUND_HALF_UP
from math import lcm

SCHEMA_VERSION = 'strategos.core/1.0'
CONTEXT = Context(prec=80, rounding=ROUND_HALF_UP, Emin=-999, Emax=999)


class CalculationError(ValueError):
    """Stable machine-readable code, with human-readable detail."""
    def __init__(self, code, detail):
        self.code = code
        super().__init__(f'{code}:{detail}')


def _fail(code, detail):
    raise CalculationError(code, detail)


def _id(value):
    if type(value) is not str or not value.strip() or len(value) > 200:
        _fail('ENTRADA_INVALIDA', 'id')


def _decimal(value, name, positive=False):
    if type(value) is not Decimal or not value.is_finite():
        _fail('ENTRADA_INVALIDA', name + ' requires finite Decimal')
    parts = value.as_tuple()
    if len(parts.digits) > 18 or not -8 <= parts.exponent <= 12 or value.adjusted() > 17:
        _fail('FORA_DO_DOMINIO_CALCULAVEL', name)
    if value < 0 or (positive and value == 0):
        _fail('ENTRADA_INVALIDA', name)


def _integer(value, name, minimum=1):
    if type(value) is not int or not minimum <= value <= 10**12:
        _fail('ENTRADA_INVALIDA', name)


def _price(value, config):
    _decimal(value, 'price', positive=True)
    with localcontext(CONTEXT):
        if value % config.tick:
            _fail('PRECO_FORA_DA_GRADE', 'price')
        if value > config.max_price:
            _fail('FORA_DO_DOMINIO_CALCULAVEL', 'price')


def _quantity(value, config):
    _integer(value, 'quantity')
    if value % config.lot:
        _fail('QUANTIDADE_FORA_DA_GRADE', 'quantity')
    if value > config.max_quantity:
        _fail('FORA_DO_DOMINIO_CALCULAVEL', 'quantity')


@dataclass(frozen=True)
class Config:
    id: str
    lot: int
    tick: Decimal
    max_quantity: int
    max_price: Decimal

    def __post_init__(self):
        _id(self.id)
        _integer(self.lot, 'lot')
        _decimal(self.tick, 'tick', positive=True)
        _integer(self.max_quantity, 'max_quantity', minimum=self.lot)
        _price(self.max_price, self)


@dataclass(frozen=True)
class Costs:
    id: str
    fixed: Decimal
    bilateral_rate: Decimal

    def __post_init__(self):
        _id(self.id)
        _decimal(self.fixed, 'fixed')
        _decimal(self.bilateral_rate, 'bilateral_rate')
        if self.bilateral_rate >= 1:
            _fail('ENTRADA_INVALIDA', 'bilateral_rate must be below 1')


@dataclass(frozen=True)
class Scenario:
    id: str
    config: Config
    costs: Costs
    direction: int
    entry: Decimal
    exit: Decimal

    def __post_init__(self):
        _id(self.id)
        if type(self.config) is not Config or type(self.costs) is not Costs:
            _fail('ENTRADA_INVALIDA', 'config and costs')
        if type(self.direction) is not int or self.direction not in (1, -1):
            _fail('ENTRADA_INVALIDA', 'direction')
        _price(self.entry, self.config)
        _price(self.exit, self.config)


@dataclass(frozen=True)
class Result:
    schema_version: str
    scenario_id: str
    config_ids: tuple
    quantity: int
    B: Decimal
    C: Decimal
    N: Decimal
    delta_T: Decimal | None
    L: Decimal | None
    reason: str | None


@dataclass(frozen=True)
class FixedProvision:
    """Explicit constant variation across the candidates of a simulation."""
    id: str
    delta: Decimal

    def __post_init__(self):
        _id(self.id)
        if type(self.delta) is not Decimal:
            _fail('ENTRADA_INVALIDA', 'provision.delta requires finite Decimal')
        _decimal(self.delta.copy_abs(), 'provision.delta')

    def amount(self, net):
        return self.delta


@dataclass(frozen=True)
class ProjectedProvision:
    id: str
    rate: Decimal

    def __post_init__(self):
        _id(self.id)
        _decimal(self.rate, 'provision.rate')
        if self.rate >= 1:
            _fail('ENTRADA_INVALIDA', 'provision.rate')

    def amount(self, net):
        return max(Decimal(0), net) * self.rate


@dataclass(frozen=True)
class ObjectiveResult:
    status: str
    reason: str | None = None
    required_quantity: int | None = None
    calculation: Result | None = None


@dataclass(frozen=True)
class DisplacementResult:
    status: str
    reason: str | None = None
    displacement: Decimal | None = None
    exit_price: Decimal | None = None
    calculation: Result | None = None


@dataclass(frozen=True)
class RiskResult:
    status: str
    reason: str | None = None
    risk_quantity: int | None = None
    estimated_loss: Decimal | None = None


@dataclass(frozen=True)
class CapitalResult:
    status: str
    reasons: tuple[str, ...]
    risk_quantity: int | None
    exposure_quantity: int | None
    margin_quantity: int | None
    liquidity_quantity: int | None
    required_quantity: int | None
    admissible_quantity: int | None
    selected_quantity: int | None
    objective_status: str | None
    objective_reason: str | None
    selection_status: str | None
    calculation: Result | None


def _first_true(start, stop, predicate):
    """Find the first true index in a monotone half-open interval, or stop."""
    while start < stop:
        middle = (start + stop) // 2
        if predicate(middle):
            stop = middle
        else:
            start = middle + 1
    return start


def _with_provision(calculation, provision):
    if provision is None:
        return calculation
    with localcontext(CONTEXT):
        delta = provision.amount(calculation.N)
        return replace(calculation, config_ids=(*calculation.config_ids[:2], provision.id),
                       delta_T=delta, L=calculation.N - delta, reason=None)


def _check_provision(provision):
    if provision is not None and type(provision) not in (FixedProvision, ProjectedProvision):
        _fail('ENTRADA_INVALIDA', 'provision')


def validate_new_entry(s: Scenario, *, target: Decimal, invalidation: Decimal,
                       displacement: Decimal) -> None:
    """Check new-entry references. Displacement is favorable BRL per share."""
    if type(s) is not Scenario:
        _fail('ENTRADA_INVALIDA', 'scenario')
    _price(target, s.config)
    _price(invalidation, s.config)
    if type(displacement) is not Decimal or not displacement.is_finite():
        _fail('ENTRADA_INVALIDA', 'displacement requires finite Decimal')
    with localcontext(CONTEXT):
        favorable_move = s.direction * (target - s.entry)
        if favorable_move <= 0 or s.direction * (invalidation - s.entry) >= 0:
            _fail('DIRECAO_INCOERENTE', 'target or invalidation')
        if displacement != favorable_move:
            _fail('ENTRADA_INVALIDA', 'displacement does not match target')


def by_quantity(s: Scenario, quantity: int, *, provision=None) -> Result:
    if type(s) is not Scenario:
        _fail('ENTRADA_INVALIDA', 'scenario')
    _quantity(quantity, s.config)
    with localcontext(CONTEXT):
        gross, cost = _gross_and_cost(s, quantity, s.exit)
        net = gross - cost
        result = Result(SCHEMA_VERSION, s.id, (s.config.id, s.costs.id, None),
                        quantity, gross, cost, net, None, None, 'CONFIGURACAO_PENDENTE:PROVISAO')
        _check_provision(provision)
        return _with_provision(result, provision)


def _gross_and_cost(s, quantity, exit_price):
    gross = quantity * s.direction * (exit_price - s.entry)
    cost = s.costs.fixed + s.costs.bilateral_rate * quantity * (s.entry + exit_price)
    return gross, cost


def by_objective(s: Scenario, goal: Decimal | None = None, *,
                 provision: FixedProvision | None = None) -> ObjectiveResult:
    if type(s) is not Scenario:
        _fail('ENTRADA_INVALIDA', 'scenario')
    _check_provision(provision)
    if goal is None:
        return ObjectiveResult('INDETERMINADO', 'DADOS_INSUFICIENTES:OBJETIVO')
    _decimal(goal, 'goal', positive=True)
    if provision is None:
        return ObjectiveResult('INDETERMINADO', 'CONFIGURACAO_PENDENTE:PROVISAO')

    lot = s.config.lot
    with localcontext(CONTEXT):
        first = _with_provision(by_quantity(s, lot), provision)
        if first.L >= goal:
            return ObjectiveResult('CALCULADO', required_quantity=lot, calculation=first)
        unit_net = s.direction * (s.exit - s.entry) - s.costs.bilateral_rate * (s.entry + s.exit)
        if unit_net <= 0:
            return ObjectiveResult('SEM_SOLUCAO', 'RESULTADO_NAO_CRESCENTE')

        stop = s.config.max_quantity // lot + 1
        index = _first_true(
            2, stop, lambda i: by_quantity(s, i * lot, provision=provision).L >= goal,
        )
        if index == stop:
            return ObjectiveResult('FORA_DO_DOMINIO_CALCULAVEL', 'LIMITE_DE_QUANTIDADE')
        quantity = index * lot
        return ObjectiveResult('CALCULADO', required_quantity=quantity,
                               calculation=_with_provision(by_quantity(s, quantity), provision))


def _supported_exit_at_or_beyond(price, config, direction):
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
    if result.as_tuple().exponent > 12:
        result = result.quantize(Decimal('1'))
    return result


def by_displacement(s: Scenario, quantity: int | None = None, goal: Decimal | None = None, *,
                    provision: FixedProvision | None = None) -> DisplacementResult:
    if type(s) is not Scenario:
        _fail('ENTRADA_INVALIDA', 'scenario')
    _check_provision(provision)
    if quantity is not None:
        _quantity(quantity, s.config)
    if goal is not None:
        _decimal(goal, 'goal', positive=True)
    if quantity is None:
        return DisplacementResult('INDETERMINADO', 'DADOS_INSUFICIENTES:QUANTIDADE')
    if goal is None:
        return DisplacementResult('INDETERMINADO', 'DADOS_INSUFICIENTES:OBJETIVO')
    if provision is None:
        return DisplacementResult('INDETERMINADO', 'CONFIGURACAO_PENDENTE:PROVISAO')

    with localcontext(CONTEXT):
        tick = s.config.tick
        # With a bilateral rate below 1, net strictly increases along
        # favorable ticks for both directions.
        distance = s.config.max_price - s.entry if s.direction == 1 else s.entry - tick
        stop = int(distance // tick) + 1

        def meets_goal(index):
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
                return DisplacementResult('CALCULADO', displacement=s.direction * (price - s.entry),
                                          exit_price=price, calculation=calculation)
        if s.direction == -1:
            return DisplacementResult('SEM_SOLUCAO', 'LIMITE_DE_PRECO_POSITIVO')
        return DisplacementResult('FORA_DO_DOMINIO_CALCULAVEL', 'LIMITE_DE_PRECO')


def by_risk(s: Scenario, *, adverse_exit: Decimal | None = None,
            trade_budget: Decimal | None = None,
            daily_budget: Decimal | None = None) -> RiskResult:
    """Size against an explicit adverse exit and usable budgets in BRL."""
    if type(s) is not Scenario:
        _fail('ENTRADA_INVALIDA', 'scenario')
    if trade_budget is not None:
        _decimal(trade_budget, 'trade_budget')
    if daily_budget is not None:
        _decimal(daily_budget, 'daily_budget')
    if adverse_exit is None:
        return RiskResult('INDETERMINADO', 'DADOS_INSUFICIENTES:SAIDA_ADVERSA')

    adverse = replace(s, exit=adverse_exit)
    with localcontext(CONTEXT):
        if s.direction * (adverse.exit - s.entry) > 0:
            _fail('DIRECAO_INCOERENTE', 'adverse_exit')
        if trade_budget is None:
            return RiskResult('INDETERMINADO', 'CONFIGURACAO_PENDENTE:RISCO_POR_OPERACAO')
        if daily_budget is None:
            return RiskResult('INDETERMINADO', 'CONFIGURACAO_PENDENTE:RISCO_DIARIO')

        budget = min(trade_budget, daily_budget)
        lot = s.config.lot

        def loss(index):
            return max(Decimal(0), -by_quantity(adverse, index * lot).N)

        # On an adverse or flat exit, loss is nondecreasing with size.
        first_excess = _first_true(1, s.config.max_quantity // lot + 1,
                                   lambda i: loss(i) > budget)
        last_allowed = first_excess - 1
        return RiskResult('CALCULADO', risk_quantity=last_allowed * lot,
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
        _fail('ENTRADA_INVALIDA', 'scenario')
    _check_provision(provision)
    if selected_quantity is not None:
        _quantity(selected_quantity, s.config)

    reasons = []
    lot = s.config.lot
    max_lots = s.config.max_quantity // lot
    exposure_quantity = None
    if exposure_budget is None:
        reasons.append('CONFIGURACAO_PENDENTE:EXPOSICAO')
    else:
        _decimal(exposure_budget, 'exposure_budget')
        price = s.entry if exposure_entry is None else exposure_entry
        _price(price, s.config)
        with localcontext(CONTEXT):
            exposure_lots = int(exposure_budget // (lot * price))
            exposure_quantity = min(max_lots, exposure_lots) * lot

    margin_quantity = None
    if margin_quantity_limit is None:
        reasons.append('CONFIGURACAO_PENDENTE:MARGEM')
    else:
        _integer(margin_quantity_limit, 'margin_quantity_limit', minimum=0)
        margin_quantity = min(max_lots, margin_quantity_limit // lot) * lot

    liquidity_quantity = None
    if liquidity_quantity_limit is None:
        reasons.append('DADOS_INSUFICIENTES:LIQUIDEZ')
    else:
        _integer(liquidity_quantity_limit, 'liquidity_quantity_limit', minimum=0)
        liquidity_quantity = min(max_lots, liquidity_quantity_limit // lot) * lot

    risk_scenario = s if adverse_entry is None else replace(s, entry=adverse_entry)
    risk = by_risk(risk_scenario, adverse_exit=adverse_exit, trade_budget=trade_budget, daily_budget=daily_budget)
    if risk.reason is not None:
        reasons.append(risk.reason)

    admissible = None
    calculation = None
    status = 'ADMISSIBILIDADE_INDETERMINADA'
    if not reasons:
        admissible = min(exposure_quantity, margin_quantity, liquidity_quantity, risk.risk_quantity)
        status = 'CALCULADO'
        if admissible > 0:
            calculation = _with_provision(by_quantity(s, admissible), provision)

    selection_status = None
    if selected_quantity is not None:
        if admissible is None:
            selection_status = 'ADMISSIBILIDADE_INDETERMINADA'
        elif selected_quantity > admissible:
            selection_status = 'QUANTIDADE_SELECIONADA_EXCEDENTE'
        else:
            selection_status = 'QUANTIDADE_SELECIONADA_ADMISSIVEL'

    required = None
    objective_status = None
    objective_reason = None
    if goal is not None:
        objective = by_objective(s, goal, provision=provision)
        required = objective.required_quantity
        objective_status = objective.status
        objective_reason = objective.reason
        if required is not None:
            if admissible is None:
                objective_status = 'ADMISSIBILIDADE_INDETERMINADA'
            elif required > admissible:
                objective_status = 'META_INCOMPATIVEL'
            else:
                objective_status = 'META_COMPATIVEL'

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
