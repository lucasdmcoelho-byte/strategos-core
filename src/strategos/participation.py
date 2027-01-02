"""Participation evidence for the existing 1.2 ANTES scenario fields."""

from datetime import datetime
from decimal import Decimal
import operator
from typing import Protocol

from .json_types import as_list, as_object, as_text


COMPARISONS = {'eq': operator.eq, 'gt': operator.gt, 'gte': operator.ge,
               'lt': operator.lt, 'lte': operator.le}


class _Adverse(Protocol):
    @property
    def exit(self) -> Decimal: ...


class _Prices(Protocol):
    @property
    def adverse(self) -> _Adverse: ...


def anticipatory_participation(case: dict[str, object], prices: _Prices | None,
                               observations: list[dict[str, object]], now: datetime) -> bool:
    strategy = as_object(case.get('strategy', {}))
    conditions = [as_object(condition) for condition in as_list(case['conditions']) if as_object(condition)['required']]
    if (case['state'] != 'waiting' or strategy.get('stance') != 'BEFORE'
            or not strategy.get('analytical_invalidation') or not strategy.get('exit_price')
            or not strategy.get('financial_stop') or not prices or not conditions or not case['entry']):
        return False
    market = {as_text(row['field']): row for row in observations
              if row.get('value') is not None and datetime.fromisoformat(as_text(row['observed_at'])) <= now
              < datetime.fromisoformat(as_text(row['valid_until']))}
    price = market.get('price')
    if not price or price['unit'] != 'BRL/share':
        return False
    entry = as_object(case['entry'])
    lower, upper = Decimal(as_text(entry['minimum'])), Decimal(as_text(entry['maximum']))
    if not lower <= Decimal(as_text(price['value'])) <= upper:
        return False
    stop, exit_price = Decimal(as_text(strategy['financial_stop'])), Decimal(as_text(strategy['exit_price']))
    if not (prices.adverse.exit <= stop < lower <= upper < exit_price if case['side'] == 'buy'
            else exit_price < lower <= upper < stop <= prices.adverse.exit):
        return False

    def satisfied(condition: dict[str, object]) -> bool:
        if condition['mode'] != 'objective':
            return False
        row = market.get(as_text(condition['field']))
        if not row or row['unit'] != condition['unit']:
            return False
        if condition.get('valid_until') and datetime.fromisoformat(as_text(condition['valid_until'])) <= now:
            return False
        value = Decimal(as_text(row['value']))
        command = as_text(condition['operator'])
        if command == 'range':
            return Decimal(as_text(condition['minimum'])) <= value <= Decimal(as_text(condition['maximum']))
        return bool(COMPARISONS[command](value, Decimal(as_text(condition['value']))))

    # All explicitly required checks remain required for this narrower authorization route.
    return all(satisfied(condition) for condition in conditions)
