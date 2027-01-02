"""Opt-in geometry wire protocol, independent from the 1.2 dispatcher."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal, localcontext
import json
from pathlib import Path

from . import CONTEXT as CONTEXT, _decimal as _decimal
from .communication import _check as _check, _decode as _decode, _time as _time, validate as validate
from .json_types import as_object, as_text

VERSION = 'strategos/1.3'
SCHEMA = as_object(json.loads(Path(__file__).with_name('geometry.schema.json').read_text(encoding='utf-8')))


def decode_geometry(raw: str) -> dict[str, object]:
    message = as_object(_decode(raw))
    _check(message, as_object(as_object(SCHEMA['$defs'])['geometry_in']))
    data = as_object(message['data'])
    for name in ('initial_reference', 'target_price'):
        if data[name] is not None:
            _decimal(Decimal(as_text(data[name])), name, positive=True)
    return message


def validate_geometry_state(message: dict[str, object]) -> None:
    baseline = dict(message, schema='strategos/1.2', data={
        key: val for key, val in as_object(message['data']).items() if key != 'geometries'
    })
    validate(json.dumps(baseline, ensure_ascii=False))
    spec = as_object(SCHEMA['$defs'])['geometries']
    def expand(node: object) -> object:
        if isinstance(node, dict):
            if node.get('$ref') == '#/$defs/geometry_in':
                return as_object(SCHEMA['$defs'])['geometry_in']
            return {k: expand(v) for k, v in node.items()}
        if isinstance(node, list):
            return [expand(v) for v in node]
        return node
    expanded = expand(spec)
    assert isinstance(expanded, dict)
    _check(as_object(message['data'])['geometries'], expanded)


def geometry(side: str | None, reference: Decimal | None, target: Decimal | None, observations: list[dict[str, object]], now: datetime) -> dict[str, object]:
    prices = [row for row in observations if row['field'] == 'price' and row['unit'] == 'BRL/share']
    ordered = sorted(prices, key=lambda row: datetime.fromisoformat(as_text(row['observed_at'])), reverse=True)
    current = next((row for row in ordered if datetime.fromisoformat(as_text(row['observed_at'])) <= now
                    < datetime.fromisoformat(as_text(row['valid_until'])) and row.get('value') is not None
                    and Decimal(as_text(row['value'])) > 0), None)
    expired = any(datetime.fromisoformat(as_text(row['valid_until'])) <= now for row in ordered)
    price = Decimal(as_text(current['value'])) if current else None
    result: dict[str, object] = {'reference': reference, 'target': target, 'price': price, 'observation': current or (ordered[0] if ordered else None),
              'total': None, 'traveled': None, 'remaining': None, 'percent': None,
              'state': 'EXPIRED' if price is None and expired else 'UNKNOWN'}
    if side not in {'buy', 'sell'} or reference is None or target is None or price is None:
        return result
    direction = 1 if side == 'buy' else -1
    with localcontext(CONTEXT):
        total = (target - reference) * direction * 100
        traveled = (price - reference) * direction * 100
        if total <= 0:
            return result | {'state': 'INCOMPATIBLE_OBJECTIVE'}
        state = ('EXCEEDED' if traveled > total else 'REACHED' if traveled == total
                 else 'ADVERSE' if traveled < 0 else 'IN_PROGRESS')
        return result | dict(total=total, traveled=traveled, remaining=max(Decimal(0), total - traveled),
                             percent=traveled * 100 / total, state=state)

