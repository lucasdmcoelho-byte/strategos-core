"""Manual facts and chronological projections over the local journal."""

from dataclasses import dataclass, field
from decimal import Context, Decimal, ROUND_HALF_UP, localcontext
from fractions import Fraction
import json

from .communication import OPERATIONS_VERSION, Session, _error, _reference, _time, validate
from .radar import Radar, _FACTS


_OPERATIONAL = _FACTS | {'INTENCAO'}
_ORDER_IDENTITY = ('ativo', 'lado', 'posicao_id', 'operacao_id', 'efeito_posicao', 'intencao_id')


class OperationalSession(Session):
    def _plan_event(self, state, message, now):
        effects = super()._plan_event(state, message, now)
        data = message['dados']
        if message['tipo'] == 'INTENCAO' and 'calculo_id' in data:
            identifier = data['calculo_id']
            _reference(identifier, state.calculations, '$.dados.calculo_id')
            source = state.events[identifier].message
            if ((source['plano_id'], source['revisao_base'], source['dados']['cenario_id'])
                    != (message['plano_id'], message['revisao_base'], data['cenario_id'])):
                _error('REFERENCIA_INCOERENTE', '$.dados.calculo_id', 'Cálculo de outro plano, revisão ou cenário.')
        return effects

    def _fact_event(self, state, message, correction):
        kind, data = message['tipo'], message['dados']
        if message['schema'] != OPERATIONS_VERSION:
            _error('VERSAO_OPERACIONAL_EXIGIDA', '$.schema', 'Use o envelope operacional 1.2.')
        if correction:
            if any(event.message.get('corrige') == correction['id'] for event in state.events.values()):
                _error('CORRECAO_DESATUALIZADA', '$.corrige', 'Vincule a correção ao registro efetivo.')
            key = 'posicao_id' if kind == 'ENCERRAMENTO_PL' else 'ordem_id'
            immutable = {
                'ORDEM': ('acao', *_ORDER_IDENTITY), 'FILL': ('fill_id',), 'ENCERRAMENTO_PL': ('fill_id',),
            }[kind]
            if message[key] != correction[key] or any(data.get(k) != correction['dados'].get(k) for k in immutable):
                _error('CORRECAO_INCOERENTE', '$.corrige', 'A identidade e os vínculos do fato são imutáveis.')

        if kind == 'ORDEM':
            identifier = message['ordem_id']
            if data['acao'] == 'registrar' and not correction:
                if identifier in state.orders:
                    _error('CONFLITO_DE_EVENTO', '$.ordem_id', 'Ordem já registrada.')
                if 'intencao_id' in data:
                    intent = _reference(data['intencao_id'], state.events, '$.dados.intencao_id').message
                    if intent['tipo'] != 'INTENCAO' or intent['schema'] != OPERATIONS_VERSION:
                        _error('REFERENCIA_INCOERENTE', '$.dados.intencao_id', 'Informe uma intenção operacional 1.2.')
                state.orders.add(identifier)
            else:
                _reference(identifier, state.orders, '$.ordem_id')
        elif kind == 'FILL':
            identifier = data['fill_id']
            if identifier in state.fills and not correction:
                _error('CONFLITO_DE_EVENTO', '$.dados.fill_id', 'Execução já registrada sob outro ID de mensagem.')
            state.fills[identifier] = message['ordem_id']
        elif 'fill_id' in data and not correction:
            if any(row.message['tipo'] == kind
                   and row.message['dados'].get('fill_id') == data['fill_id'] for row in state.events.values()):
                _error('CONFLITO_DE_EVENTO', '$.dados.fill_id', 'Resultado já vinculado a este FILL.')
        return ('FATO_OPERACIONAL_CONFIRMADO',)

    def export_state(self, identifier, *, now, ativo=None, plano_id=None, **filters):
        base = super().export_state(identifier, now=now, ativo=ativo, plano_id=plano_id, **filters)
        base['dados']['operacional'] = self.operational_projection().export(ativo, plano_id)
        return validate(json.dumps(base, ensure_ascii=False))

    def operational_projection(self):
        events = [row.message for row in self._state.events.values()
                  if row.message['schema'] == OPERATIONS_VERSION and row.message['tipo'] in _OPERATIONAL]
        return _Projection(events, self._state.calculations)


def _hour(event):
    return event['dados'].get('horario', event['criado_em'])


@dataclass
class _Order:
    message: dict
    intent: dict | None
    calculation: dict | None
    executed: int = 0
    cancellation_requested: bool = False
    cancelled: bool = False
    total: int = field(init=False)
    limit: str = field(init=False)

    def __post_init__(self):
        self.total = self.message['dados']['quantidade']
        self.limit = self.message['dados']['preco_limite']

    @property
    def data(self):
        return self.message['dados']

    @property
    def admissible(self):
        return self.calculation.get('admissivel') if self.calculation else None

    def export(self):
        pending = 0 if self.cancelled else max(0, self.total - self.executed)
        if self.cancelled:
            status = 'CANCELADA'
        elif not pending:
            status = 'EXECUTADA'
        elif self.cancellation_requested:
            status = 'CANCELAMENTO_SOLICITADO'
        else:
            status = 'PARCIAL' if self.executed else 'ENVIADA'
        intent = self.intent or {}
        data = self.data
        return {
            'ordem_id': self.message['ordem_id'], 'operacao_id': data['operacao_id'],
            'posicao_id': data['posicao_id'], 'ativo': data['ativo'], 'lado': data['lado'],
            'efeito_posicao': data['efeito_posicao'], 'intencao_id': data.get('intencao_id'),
            'plano_id': intent.get('plano_id'), 'revisao_base': intent.get('revisao_base'),
            'horario': data['horario'], 'preco_limite': self.limit, 'estado': status,
            'quantidade_total': self.total, 'quantidade_executada': self.executed,
            'quantidade_pendente': pending, 'quantidade_admissivel': self.admissible,
            'quantidade_requerida': (self.calculation or {}).get('requerida'),
            'quantidade_selecionada': intent.get('dados', {}).get('quantidade'),
        }


@dataclass
class _Position:
    asset: str
    trade: str
    side: str
    entries: int = 0
    reductions: int = 0
    gross_entries: Fraction = field(default_factory=Fraction)
    unknown_prices: bool = False
    prices: set = field(default_factory=set)
    entry_orders: set = field(default_factory=set)
    reported: list = field(default_factory=list)

    @property
    def open_quantity(self):
        return self.entries - self.reductions

    def reduce(self, quantity, issues):
        remaining = self.open_quantity
        if quantity > remaining:
            issues.append('REDUCAO_ACIMA_DA_POSICAO')
        self.reductions += min(quantity, remaining)

    def export(self, identifier):
        display = None
        if not self.unknown_prices:
            mean = self.gross_entries / self.entries
            with localcontext(Context(prec=80, rounding=ROUND_HALF_UP)):
                display = format(Decimal(mean.numerator) / Decimal(mean.denominator), '.8f')
        current_mean = None
        if self.open_quantity and (not self.reductions or len(self.prices) == 1):
            current_mean = display
        return {
            'posicao_id': identifier, 'operacao_id': self.trade, 'ativo': self.asset, 'lado': self.side,
            'estado': 'ABERTA' if self.open_quantity else 'ENCERRADA', 'quantidade_aberta': self.open_quantity,
            'quantidade_entradas': self.entries, 'quantidade_reducoes': self.reductions,
            'preco_medio_bruto_entradas': display, 'preco_medio_remanescente': current_mean,
            'resultados_informados': self.reported,
        }


class _Projection:
    def __init__(self, source, calculations):
        self.events = sorted(source, key=lambda event: _time(_hour(event), '$.horario'))
        self.superseded = {event['corrige'] for event in source if 'corrige' in event}
        effective = [event for event in self.events if event['id'] not in self.superseded]
        self.intents = {event['id']: event for event in effective if event['tipo'] == 'INTENCAO'}
        self.fills = {event['dados']['fill_id']: event for event in effective if event['tipo'] == 'FILL'}
        self.orders = {}
        self.position_assets = {}
        self.positions = {}
        self.intent_entries = {}
        self.issues = {}
        self.openings = []

        for event in effective:
            data = event['dados']
            if event['tipo'] == 'ORDEM' and data['acao'] == 'registrar':
                intent = self.intents.get(data.get('intencao_id'))
                calculation = calculations.get(intent['dados'].get('calculo_id')) if intent else None
                self.orders[event['ordem_id']] = _Order(event, intent, calculation)
                self.position_assets.setdefault(data['posicao_id'], data['ativo'])
        for event in effective:
            issues = self.issues.setdefault(event['id'], [])
            if event['tipo'] == 'ORDEM':
                self._order(event, issues)
            elif event['tipo'] == 'FILL':
                self._fill(event, issues)
            elif event['tipo'] == 'ENCERRAMENTO_PL':
                self._close(event, issues)

    def _order(self, event, issues):
        data = event['dados']
        order = self.orders[event['ordem_id']]
        action = data['acao']
        if action == 'registrar':
            if order.intent:
                intended = order.intent['dados']
                if _time(data['horario'], '$.horario') < _time(order.intent['criado_em'], '$.criado_em'):
                    issues.append('ORDEM_ANTERIOR_A_INTENCAO')
                if any(data[key] != intended[key] for key in ('ativo', 'lado', 'quantidade')) or (
                    Decimal(data['preco_limite']) != Decimal(intended['preco_limite'])
                ):
                    issues.append('ORDEM_DIVERGENTE_DA_INTENCAO')
            return
        if _time(data['horario'], '$.horario') < _time(order.data['horario'], '$.horario'):
            issues.append('ATUALIZACAO_ANTERIOR_A_ORDEM')
            return
        if order.cancelled:
            issues.append('ATUALIZACAO_APOS_CANCELAMENTO')
            return
        if order.executed >= order.total:
            issues.append('ATUALIZACAO_COM_ORDEM_EXECUTADA')
            return
        if action == 'cancelar':
            order.cancelled = True
        elif action == 'solicitar_cancelamento':
            order.cancellation_requested = True
        else:
            order.total = data.get('quantidade', order.total)
            order.limit = data.get('preco_limite', order.limit)
            if order.total < order.executed:
                issues.append('ALTERACAO_ABAIXO_DA_EXECUCAO')

    def _fill(self, event, issues):
        order = self.orders.get(event['ordem_id'])
        if order is None:
            issues.append('ORDEM_AINDA_NAO_REGISTRADA')
            return
        order_data, data = order.data, event['dados']
        quantity = data['quantidade']
        price = Decimal(data['preco']) if data['preco'] is not None else None
        limit = Decimal(order.limit)
        if _time(data['horario'], '$.horario') < _time(order_data['horario'], '$.horario'):
            issues.append('EXECUCAO_ANTERIOR_A_ORDEM')
        if order.cancelled:
            issues.append('EXECUCAO_APOS_CANCELAMENTO')
        order.executed += quantity
        if order.executed > order.total:
            issues.append('EXECUCAO_ACIMA_DA_ORDEM')
        if price is None:
            issues.append('PRECO_EXECUCAO_DESCONHECIDO')
        elif (order_data['lado'] == 'compra' and price > limit) or (order_data['lado'] == 'venda' and price < limit):
            issues.append('PRECO_FORA_DO_LIMITE_DA_ORDEM')

        position_id = order_data['posicao_id']
        side = order_data['lado']
        effect = order_data['efeito_posicao']
        position = self.positions.get(position_id)
        if effect != 'reduzir' and order.intent:
            identifier = order.intent['id']
            total = self.intent_entries.get(identifier, 0) + quantity
            self.intent_entries[identifier] = total
            if total > order.intent['dados']['quantidade']:
                issues.append('EXECUCAO_ACIMA_DA_SELECIONADA')
            if order.admissible is not None and total > order.admissible:
                issues.append('EXECUCAO_ACIMA_DA_ADMISSIVEL')
        if position is None:
            if effect == 'reduzir':
                issues.append('REDUCAO_SEM_POSICAO')
                return
            if effect == 'aumentar':
                issues.append('AUMENTO_SEM_POSICAO_ANTERIOR')
            position = _Position(order_data['ativo'], order_data['operacao_id'], side)
            self.positions[position_id] = position
        expected_side = position.side
        if effect == 'reduzir':
            expected_side = 'venda' if position.side == 'compra' else 'compra'
        if (position.asset, position.trade, expected_side) != (order_data['ativo'], order_data['operacao_id'], side):
            issues.append('EXECUCAO_INCOERENTE_COM_POSICAO')
            return
        if effect == 'reduzir':
            position.reduce(quantity, issues)
        else:
            if position.open_quantity == 0:
                self.openings.append((event['id'], order_data['ativo'], position_id,
                                      _time(_hour(event), '$.horario')))
            if position.entries and position.open_quantity == 0:
                issues.append('REABERTURA_MESMA_POSICAO')
            elif effect == 'abrir' and position.entry_orders and event['ordem_id'] not in position.entry_orders:
                issues.append('ABERTURA_EM_POSICAO_EXISTENTE')
            position.entry_orders.add(event['ordem_id'])
            position.entries += quantity
            if price is None:
                position.unknown_prices = True
            else:
                position.gross_entries += Fraction(price) * quantity
                position.prices.add(price)

    def _close(self, event, issues):
        data = event['dados']
        position = self.positions.get(event['posicao_id'])
        if position is None:
            issues.append('ENCERRAMENTO_SEM_POSICAO')
            return
        exit_price = None
        if 'fill_id' in data:
            linked = self.fills.get(data['fill_id'])
            owner = self.orders.get(linked['ordem_id']) if linked else None
            if owner is None:
                issues.append('FILL_REFERENCIADO_NAO_CONCILIADO')
            elif owner.data['posicao_id'] != event['posicao_id'] or owner.data['efeito_posicao'] != 'reduzir':
                issues.append('FILL_REFERENCIADO_INCOERENTE')
            else:
                exit_price = linked['dados']['preco']
                if linked['dados']['quantidade'] != data['quantidade']:
                    issues.append('RESULTADO_INCOMPATIVEL_COM_QUANTIDADE_DO_FILL')
                if _time(_hour(linked), '$.horario') > _time(_hour(event), '$.horario'):
                    issues.append('RESULTADO_ANTERIOR_A_EXECUCAO')
        else:
            position.reduce(data['quantidade'], issues)
        position.reported.append({
            'mensagem_id': event['id'], 'horario': data['horario'], 'quantidade': data['quantidade'],
            'pl': data['pl'], 'base': data['base'], 'moeda': data['moeda'], 'fill_id': data.get('fill_id'),
            'preco_saida': exit_price,
        })

    def export(self, asset, plan):
        matching_intents = {key for key, intent in self.intents.items()
                            if (asset is None or intent['dados']['ativo'] == asset)
                            and (plan is None or intent['plano_id'] == plan)}
        linked_positions = {row.data['posicao_id'] for row in self.orders.values()
                            if row.data.get('intencao_id') in matching_intents}
        orders = {key: row for key, row in self.orders.items()
                  if (asset is None or row.data['ativo'] == asset)
                  and (plan is None or row.data['posicao_id'] in linked_positions)}
        position_ids = {row.data['posicao_id'] for row in orders.values()}
        events = []
        for event in self.events:
            data = event['dados']
            if event['tipo'] == 'INTENCAO' and event['id'] in matching_intents:
                symbol = data['ativo']
            elif event.get('ordem_id') in orders:
                symbol = orders[event['ordem_id']].data['ativo']
            elif event.get('posicao_id') in position_ids:
                symbol = self.position_assets[event['posicao_id']]
                if asset is not None and symbol != asset:
                    continue
            elif asset is None and plan is None and event['tipo'] in _FACTS:
                symbol = None
            else:
                continue
            events.append({'mensagem': event, 'horario': _hour(event), 'ativo': symbol,
                           'pendencias': self.issues.get(event['id'], []),
                           'substituido': event['id'] in self.superseded})
        return {
            'ordens': [row.export() for row in orders.values()],
            'posicoes': [position.export(key) for key, position in self.positions.items()
                         if key in position_ids and (asset is None or position.asset == asset)],
            'eventos': events,
        }


class Operations(Radar):
    """Persistent manual operations alongside planning, with the same SQLite format."""

    def _make_session(self, calculator):
        return OperationalSession(self.session_id, evidence_ids=self._evidence_ids(), calculator=calculator,
                                  wire_version=OPERATIONS_VERSION)

    def _allows_packet(self, message):
        return True

    def _replay_confirmations(self, preview):
        # These rows entered the journal only after application and confirmation succeeded.
        return tuple(item.message['id'] for item in preview.items if item.message['tipo'] in _FACTS)
