"""Participation evidence for the existing 1.2 ANTES scenario fields."""

from datetime import datetime
from decimal import Decimal
import operator


COMPARISONS = {'eq': operator.eq, 'gt': operator.gt, 'gte': operator.ge,
               'lt': operator.lt, 'lte': operator.le}


def anticipatory_participation(case, prices, observations, now):
    strategy = case.get('estrategia', {})
    conditions = [condition for condition in case['condicoes'] if condition['obrigatoria']]
    if (case['estado'] != 'aguardando' or strategy.get('postura') != 'ANTES'
            or not strategy.get('invalida_analitica') or not strategy.get('preco_saida')
            or not strategy.get('stop_financeiro') or not prices or not conditions or not case['entrada']):
        return False
    market = {row['campo']: row for row in observations
              if row.get('valor') is not None and datetime.fromisoformat(row['observado_em']) <= now
              < datetime.fromisoformat(row['validade'])}
    price = market.get('preco')
    if not price or price['unidade'] != 'BRL/acao':
        return False
    entry = case['entrada']
    lower, upper = Decimal(entry['minimo']), Decimal(entry['maximo'])
    if not lower <= Decimal(price['valor']) <= upper:
        return False
    stop, exit_price = Decimal(strategy['stop_financeiro']), Decimal(strategy['preco_saida'])
    if not (prices.adverse.exit <= stop < lower <= upper < exit_price if case['lado'] == 'compra'
            else exit_price < lower <= upper < stop <= prices.adverse.exit):
        return False

    def satisfied(condition):
        if condition['modo'] != 'objetiva':
            return False
        row = market.get(condition['campo'])
        if not row or row['unidade'] != condition['unidade']:
            return False
        if condition.get('validade') and datetime.fromisoformat(condition['validade']) <= now:
            return False
        value = Decimal(row['valor'])
        command = condition['operador']
        if command == 'intervalo':
            return Decimal(condition['minimo']) <= value <= Decimal(condition['maximo'])
        return COMPARISONS[command](value, Decimal(condition['valor']))

    # All explicitly required checks remain required for this narrower authorization route.
    return all(satisfied(condition) for condition in conditions)
