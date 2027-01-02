"""Participation evidence for the existing 1.2 ANTES scenario fields."""
from __future__ import annotations


from datetime import datetime
from decimal import Decimal
import operator


COMPARISONS = {'eq': operator.eq, 'gt': operator.gt, 'gte': operator.ge,
               'lt': operator.lt, 'lte': operator.le}


def anticipatory_participation(case: dict[str, object], prices: object, observations: list[dict[str, object]], now: datetime) -> bool:
    strategy = case.get('strategy', {})
    conditions = [condition for condition in case['conditions'] if condition['required']]
    if (case['state'] != 'waiting' or strategy.get('stance') != 'BEFORE'
            or not strategy.get('analytical_invalidation') or not strategy.get('exit_price')
            or not strategy.get('financial_stop') or not prices or not conditions or not case['entry']):
        return False
    market = {row['field']: row for row in observations
              if row.get('value') is not None and datetime.fromisoformat(row['observed_at']) <= now
              < datetime.fromisoformat(row['valid_until'])}
    price = market.get('price')
    if not price or price['unit'] != 'BRL/share':
        return False
    entry = case['entry']
    lower, upper = Decimal(entry['minimum']), Decimal(entry['maximum'])
    if not lower <= Decimal(price['value']) <= upper:
        return False
    stop, exit_price = Decimal(strategy['financial_stop']), Decimal(strategy['exit_price'])
    if not (prices.adverse.exit <= stop < lower <= upper < exit_price if case['side'] == 'buy'
            else exit_price < lower <= upper < stop <= prices.adverse.exit):
        return False

    def satisfied(condition: dict[str, object]) -> bool:
        if condition['mode'] != 'objective':
            return False
        row = market.get(condition['field'])
        if not row or row['unit'] != condition['unit']:
            return False
        if condition.get('valid_until') and datetime.fromisoformat(condition['valid_until']) <= now:
            return False
        value = Decimal(row['value'])
        command = condition['operator']
        if command == 'range':
            return Decimal(condition['minimum']) <= value <= Decimal(condition['maximum'])
        return COMPARISONS[command](value, Decimal(condition['value']))

    # All explicitly required checks remain required for this narrower authorization route.
    return all(satisfied(condition) for condition in conditions)
