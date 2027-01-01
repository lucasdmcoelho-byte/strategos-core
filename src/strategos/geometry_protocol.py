"""Opt-in geometry wire protocol, independent from the 1.2 dispatcher."""
from datetime import datetime
from decimal import Decimal, localcontext
import json
from pathlib import Path

from . import CONTEXT, _decimal
from .communication import _check, _decode, _time, validate

VERSION = 'strategos/1.3'
SCHEMA = json.loads(Path(__file__).with_name('geometry.schema.json').read_text(encoding='utf-8'))


def decode_geometry(raw):
    message = _decode(raw)
    _check(message, SCHEMA['$defs']['entrada'])
    data = message['dados']
    for name in ('referencia_inicial', 'preco_objetivo'):
        if data[name] is not None:
            _decimal(Decimal(data[name]), name, positive=True)
    return message


def validate_geometry_state(message):
    baseline = dict(message, schema='strategos/1.2', dados={
        key: val for key, val in message['dados'].items() if key != 'geometrias'
    })
    validate(json.dumps(baseline, ensure_ascii=False))
    spec = SCHEMA['$defs']['geometrias']
    def expand(node):
        if isinstance(node, dict):
            if node.get('$ref') == '#/$defs/entrada':
                return SCHEMA['$defs']['entrada']
            return {k: expand(v) for k, v in node.items()}
        if isinstance(node, list):
            return [expand(v) for v in node]
        return node
    _check(message['dados']['geometrias'], expand(spec))


def geometry(side, reference, target, observations, now):
    prices = [row for row in observations if row['campo'] == 'preco' and row['unidade'] == 'BRL/acao']
    ordered = sorted(prices, key=lambda row: datetime.fromisoformat(row['observado_em']), reverse=True)
    current = next((row for row in ordered if datetime.fromisoformat(row['observado_em']) <= now
                    < datetime.fromisoformat(row['validade']) and row.get('valor') is not None
                    and Decimal(row['valor']) > 0), None)
    expired = any(datetime.fromisoformat(row['validade']) <= now for row in ordered)
    price = Decimal(current['valor']) if current else None
    result = {'reference': reference, 'target': target, 'price': price, 'observation': current or (ordered[0] if ordered else None),
              'total': None, 'traveled': None, 'remaining': None, 'percent': None,
              'state': 'VENCIDO' if price is None and expired else 'DESCONHECIDO'}
    if side not in {'compra', 'venda'} or reference is None or target is None or price is None:
        return result
    direction = 1 if side == 'compra' else -1
    with localcontext(CONTEXT):
        total = (target - reference) * direction * 100
        traveled = (price - reference) * direction * 100
        if total <= 0:
            return result | {'state': 'OBJETIVO_INCOMPATÍVEL'}
        state = ('ULTRAPASSADO' if traveled > total else 'ALCANÇADO' if traveled == total
                 else 'CONTRÁRIO' if traveled < 0 else 'EM PERCURSO')
        return result | dict(total=total, traveled=traveled, remaining=max(Decimal(0), total - traveled),
                             percent=traveled * 100 / total, state=state)

