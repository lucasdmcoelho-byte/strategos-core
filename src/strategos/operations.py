"""Manual facts and chronological projections over the local journal."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Context, Decimal, ROUND_HALF_UP, localcontext
from fractions import Fraction
import json

from .communication import (
    OPERATIONS_VERSION as OPERATIONS_VERSION,
    Session as Session,
    _error as _error,
    _reference as _reference,
    _time as _time,
    validate as validate,
)
from .communication_types import Preview, _State
from .json_types import as_object, as_text
from .radar import Radar as Radar, _FACTS as _FACTS

_OPERATIONAL = _FACTS | {'INTENT'}
_ORDER_IDENTITY = ('asset', 'side', 'position_id', 'operation_id', 'position_effect', 'intent_id')


class OperationalSession(Session):
    def _plan_event(self, state: _State, message: dict[str, object], now: datetime) -> tuple[str, ...]:
        effects = super()._plan_event(state, message, now)
        data = as_object(message['data'])
        if message['type'] == 'INTENT' and 'calculation_id' in data:
            identifier = as_text(data['calculation_id'])
            _reference(identifier, state.calculations, '$.data.calculation_id')
            source = state.events[identifier].message
            assert source is not None
            if ((source['plan_id'], source['base_revision'], as_object(source['data'])['scenario_id'])
                    != (message['plan_id'], message['base_revision'], data['scenario_id'])):
                _error('INCOHERENT_REFERENCE', '$.data.calculation_id', 'Calculation belongs to another plan, revision, or scenario.')
        return effects

    def _fact_event(self, state: _State, message: dict[str, object], correction: dict[str, object] | None) -> tuple[str, ...]:
        kind, data = as_text(message['type']), as_object(message['data'])
        if message['schema'] != OPERATIONS_VERSION:
            _error('OPERATIONAL_VERSION_REQUIRED', '$.schema', 'Use the operational 1.2 envelope.')
        if correction:
            if any(event.message is not None and event.message.get('corrects') == correction['id'] for event in state.events.values()):
                _error('STALE_CORRECTION', '$.corrects', 'Link the correction to the effective record.')
            key = 'position_id' if kind == 'CLOSE_PNL' else 'order_id'
            immutable = {
                'ORDER': ('action', *_ORDER_IDENTITY), 'FILL': ('fill_id',), 'CLOSE_PNL': ('fill_id',),
            }[kind]
            corrected = as_object(correction['data'])
            if message[key] != correction[key] or any(data.get(k) != corrected.get(k) for k in immutable):
                _error('INCOHERENT_CORRECTION', '$.corrects', 'Fact identity and links are immutable.')

        if kind == 'ORDER':
            identifier = as_text(message['order_id'])
            if data['action'] == 'register' and not correction:
                if identifier in state.orders:
                    _error('EVENT_CONFLICT', '$.order_id', 'Order already recorded.')
                if 'intent_id' in data:
                    referenced = _reference(data['intent_id'], state.events, '$.data.intent_id')
                    assert hasattr(referenced, 'message')
                    intent = referenced.message
                    assert isinstance(intent, dict)
                    if intent['type'] != 'INTENT' or intent['schema'] != OPERATIONS_VERSION:
                        _error('INCOHERENT_REFERENCE', '$.data.intent_id', 'Provide an operational 1.2 intent.')
                state.orders.add(identifier)
            else:
                _reference(identifier, state.orders, '$.order_id')
        elif kind == 'FILL':
            identifier = as_text(data['fill_id'])
            if identifier in state.fills and not correction:
                _error('EVENT_CONFLICT', '$.data.fill_id', 'Fill already recorded under another message id.')
            state.fills[identifier] = as_text(message['order_id'])
        elif 'fill_id' in data and not correction:
            if any(row.message is not None and row.message['type'] == kind
                   and as_object(row.message['data']).get('fill_id') == data['fill_id'] for row in state.events.values()):
                _error('EVENT_CONFLICT', '$.data.fill_id', 'Result already linked to this fill.')
        return ('OPERATIONAL_FACT_CONFIRMED',)

    def export_state(self, identifier: str, *, now: str, asset: str | None = None, plan_id: str | None = None, **filters: object) -> dict[str, object]:
        detailed = filters.get('detailed', False)
        session = filters.get('session')
        assert isinstance(detailed, bool)
        assert session is None or isinstance(session, str)
        base = super().export_state(identifier, now=now, asset=asset, plan_id=plan_id,
                                    session=session, detailed=detailed)
        payload = as_object(base['data'])
        payload['operational'] = self.operational_projection().export(asset, plan_id)
        base['data'] = payload
        return validate(json.dumps(base, ensure_ascii=False))

    def operational_projection(self) -> _Projection:
        events = [row.message for row in self._state.events.values()
                  if row.message is not None and row.message['schema'] == OPERATIONS_VERSION
                  and row.message['type'] in _OPERATIONAL]
        return _Projection(events, self._state.calculations)


def _hour(event: dict[str, object]) -> object:
    return as_object(event['data']).get('timestamp', event['created_at'])


@dataclass
class _Order:
    message: dict[str, object]
    intent: dict[str, object] | None
    calculation: dict[str, object] | None
    executed: int = 0
    cancellation_requested: bool = False
    cancelled: bool = False
    total: int = field(init=False)
    limit: str = field(init=False)

    def __post_init__(self) -> None:
        data = as_object(self.message['data'])
        quantity = data['quantity']
        limit = data['limit_price']
        assert isinstance(quantity, int) and isinstance(limit, str)
        self.total = quantity
        self.limit = limit

    @property
    def data(self) -> dict[str, object]:
        return as_object(self.message['data'])

    @property
    def admissible(self) -> object:
        return self.calculation.get('admissible') if self.calculation else None

    def export(self) -> dict[str, object]:
        pending = 0 if self.cancelled else max(0, self.total - self.executed)
        if self.cancelled:
            status = 'CANCELLED'
        elif not pending:
            status = 'FILLED'
        elif self.cancellation_requested:
            status = 'CANCEL_REQUESTED'
        else:
            status = 'PARTIAL' if self.executed else 'SENT'
        intent = self.intent or {}
        data = self.data
        return {
            'order_id': self.message['order_id'], 'operation_id': data['operation_id'],
            'position_id': data['position_id'], 'asset': data['asset'], 'side': data['side'],
            'position_effect': data['position_effect'], 'intent_id': data.get('intent_id'),
            'plan_id': intent.get('plan_id'), 'base_revision': intent.get('base_revision'),
            'timestamp': data['timestamp'], 'limit_price': self.limit, 'state': status,
            'total_quantity': self.total, 'executed_quantity': self.executed,
            'pending_quantity': pending, 'admissible_quantity': self.admissible,
            'required_quantity': (self.calculation or {}).get('required'),
            'selected_quantity': as_object(intent.get('data', {})).get('quantity'),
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
    prices: set[object] = field(default_factory=set)
    entry_orders: set[object] = field(default_factory=set)
    reported: list[object] = field(default_factory=list)

    @property
    def open_quantity(self) -> int:
        return self.entries - self.reductions

    def reduce(self, quantity: int, issues: list[str]) -> None:
        remaining = self.open_quantity
        if quantity > remaining:
            issues.append('REDUCTION_ABOVE_POSITION')
        self.reductions += min(quantity, remaining)

    def export(self, identifier: str) -> dict[str, object]:
        display = None
        if not self.unknown_prices:
            mean = self.gross_entries / self.entries
            with localcontext(Context(prec=80, rounding=ROUND_HALF_UP)):
                display = format(Decimal(mean.numerator) / Decimal(mean.denominator), '.8f')
        current_mean = None
        if self.open_quantity and (not self.reductions or len(self.prices) == 1):
            current_mean = display
        return {
            'position_id': identifier, 'operation_id': self.trade, 'asset': self.asset, 'side': self.side,
            'state': 'OPEN' if self.open_quantity else 'CLOSED', 'open_quantity': self.open_quantity,
            'entry_quantity': self.entries, 'reduction_quantity': self.reductions,
            'average_gross_entry_price': display, 'remaining_average_price': current_mean,
            'reported_results': self.reported,
        }


class _Projection:
    def __init__(self, source: list[dict[str, object]], calculations: dict[str, dict[str, object]]) -> None:
        self.events = sorted(source, key=lambda event: _time(_hour(event), '$.timestamp'))
        self.superseded = {event['corrects'] for event in source if 'corrects' in event}
        effective = [event for event in self.events if event['id'] not in self.superseded]
        self.intents = {event['id']: event for event in effective if event['type'] == 'INTENT'}
        self.fills = {as_object(event['data'])['fill_id']: event for event in effective if event['type'] == 'FILL'}
        self.orders: dict[object, _Order] = {}
        self.position_assets: dict[object, object] = {}
        self.positions: dict[object, _Position] = {}
        self.intent_entries: dict[object, int] = {}
        self.issues: dict[object, list[str]] = {}
        self.openings: list[tuple[object, object, object, datetime]] = []

        for event in effective:
            data = as_object(event['data'])
            if event['type'] == 'ORDER' and data['action'] == 'register':
                intent = self.intents.get(data.get('intent_id'))
                calculation = None
                if intent is not None:
                    calculation_id = as_object(intent['data']).get('calculation_id')
                    calculation = calculations.get(as_text(calculation_id)) if calculation_id is not None else None
                self.orders[event['order_id']] = _Order(event, intent, calculation)
                self.position_assets.setdefault(data['position_id'], data['asset'])
        for event in effective:
            issues = self.issues.setdefault(event['id'], [])
            if event['type'] == 'ORDER':
                self._order(event, issues)
            elif event['type'] == 'FILL':
                self._fill(event, issues)
            elif event['type'] == 'CLOSE_PNL':
                self._close(event, issues)

    def _order(self, event: dict[str, object], issues: list[str]) -> None:
        data = as_object(event['data'])
        order = self.orders[event['order_id']]
        action = data['action']
        if action == 'register':
            if order.intent:
                intended = as_object(order.intent['data'])
                if _time(data['timestamp'], '$.timestamp') < _time(order.intent['created_at'], '$.created_at'):
                    issues.append('ORDER_BEFORE_INTENT')
                if any(data[key] != intended[key] for key in ('asset', 'side', 'quantity')) or (
                    Decimal(as_text(data['limit_price'])) != Decimal(as_text(intended['limit_price']))
                ):
                    issues.append('ORDER_INTENT_MISMATCH')
            return
        if _time(data['timestamp'], '$.timestamp') < _time(order.data['timestamp'], '$.timestamp'):
            issues.append('UPDATE_BEFORE_ORDER')
            return
        if order.cancelled:
            issues.append('UPDATE_AFTER_CANCEL')
            return
        if order.executed >= order.total:
            issues.append('UPDATE_ON_FILLED_ORDER')
            return
        if action == 'cancel':
            order.cancelled = True
        elif action == 'request_cancel':
            order.cancellation_requested = True
        else:
            quantity = data.get('quantity', order.total)
            limit = data.get('limit_price', order.limit)
            assert isinstance(quantity, int) and isinstance(limit, str)
            order.total = quantity
            order.limit = limit
            if order.total < order.executed:
                issues.append('AMENDMENT_BELOW_EXECUTED')

    def _fill(self, event: dict[str, object], issues: list[str]) -> None:
        order = self.orders.get(event['order_id'])
        if order is None:
            issues.append('ORDER_NOT_YET_RECORDED')
            return
        order_data, data = order.data, as_object(event['data'])
        quantity = data['quantity']
        assert isinstance(quantity, int)
        price = Decimal(as_text(data['price'])) if data['price'] is not None else None
        limit = Decimal(order.limit)
        if _time(data['timestamp'], '$.timestamp') < _time(order_data['timestamp'], '$.timestamp'):
            issues.append('FILL_BEFORE_ORDER')
        if order.cancelled:
            issues.append('FILL_AFTER_CANCEL')
        order.executed += quantity
        if order.executed > order.total:
            issues.append('FILL_ABOVE_ORDER')
        if price is None:
            issues.append('UNKNOWN_FILL_PRICE')
        elif (order_data['side'] == 'buy' and price > limit) or (order_data['side'] == 'sell' and price < limit):
            issues.append('PRICE_OUTSIDE_ORDER_LIMIT')

        position_id = order_data['position_id']
        side = order_data['side']
        effect = order_data['position_effect']
        position = self.positions.get(position_id)
        if effect != 'reduce' and order.intent:
            identifier = order.intent['id']
            total = self.intent_entries.get(identifier, 0) + quantity
            self.intent_entries[identifier] = total
            selected = as_object(order.intent['data'])['quantity']
            assert isinstance(selected, int)
            if total > selected:
                issues.append('FILL_ABOVE_SELECTED')
            admissible = order.admissible
            if isinstance(admissible, int) and total > admissible:
                issues.append('FILL_ABOVE_ADMISSIBLE')
        if position is None:
            if effect == 'reduce':
                issues.append('REDUCTION_WITHOUT_POSITION')
                return
            if effect == 'increase':
                issues.append('INCREASE_WITHOUT_PRIOR_POSITION')
            position = _Position(as_text(order_data['asset']), as_text(order_data['operation_id']), as_text(side))
            self.positions[position_id] = position
        expected_side = position.side
        if effect == 'reduce':
            expected_side = 'sell' if position.side == 'buy' else 'buy'
        if (position.asset, position.trade, expected_side) != (order_data['asset'], order_data['operation_id'], side):
            issues.append('FILL_INCOHERENT_WITH_POSITION')
            return
        if effect == 'reduce':
            position.reduce(quantity, issues)
        else:
            if position.open_quantity == 0:
                self.openings.append((event['id'], order_data['asset'], position_id,
                                      _time(_hour(event), '$.timestamp')))
            if position.entries and position.open_quantity == 0:
                issues.append('REOPEN_SAME_POSITION')
            elif effect == 'open' and position.entry_orders and event['order_id'] not in position.entry_orders:
                issues.append('OPEN_ON_EXISTING_POSITION')
            position.entry_orders.add(event['order_id'])
            position.entries += quantity
            if price is None:
                position.unknown_prices = True
            else:
                position.gross_entries += Fraction(price) * quantity
                position.prices.add(price)

    def _close(self, event: dict[str, object], issues: list[str]) -> None:
        data = as_object(event['data'])
        position = self.positions.get(event['position_id'])
        if position is None:
            issues.append('EXIT_WITHOUT_POSITION')
            return
        exit_price = None
        if 'fill_id' in data:
            linked = self.fills.get(data['fill_id'])
            owner = self.orders.get(linked['order_id']) if linked else None
            if owner is None:
                issues.append('REFERENCED_FILL_UNRECONCILED')
            elif owner.data['position_id'] != event['position_id'] or owner.data['position_effect'] != 'reduce':
                issues.append('REFERENCED_FILL_INCOHERENT')
            else:
                assert linked is not None
                linked_data = as_object(linked['data'])
                exit_price = linked_data['price']
                if linked_data['quantity'] != data['quantity']:
                    issues.append('RESULT_INCOMPATIBLE_WITH_FILL_QUANTITY')
                if _time(_hour(linked), '$.timestamp') > _time(_hour(event), '$.timestamp'):
                    issues.append('RESULT_BEFORE_FILL')
        else:
            quantity = data['quantity']
            assert isinstance(quantity, int)
            position.reduce(quantity, issues)
        position.reported.append({
            'message_id': event['id'], 'timestamp': data['timestamp'], 'quantity': data['quantity'],
            'pnl': data['pnl'], 'base': data['base'], 'currency': data['currency'], 'fill_id': data.get('fill_id'),
            'exit_price': exit_price,
        })

    def export(self, asset: str | None, plan: str | None) -> dict[str, object]:
        matching_intents = {key for key, intent in self.intents.items()
                            if (asset is None or as_object(intent['data'])['asset'] == asset)
                            and (plan is None or intent['plan_id'] == plan)}
        linked_positions = {row.data['position_id'] for row in self.orders.values()
                            if row.data.get('intent_id') in matching_intents}
        orders = {key: row for key, row in self.orders.items()
                  if (asset is None or row.data['asset'] == asset)
                  and (plan is None or row.data['position_id'] in linked_positions)}
        position_ids = {row.data['position_id'] for row in orders.values()}
        events = []
        for event in self.events:
            data = as_object(event['data'])
            if event['type'] == 'INTENT' and event['id'] in matching_intents:
                symbol = data['asset']
            elif event.get('order_id') in orders:
                symbol = orders[event['order_id']].data['asset']
            elif event.get('position_id') in position_ids:
                symbol = self.position_assets[event['position_id']]
                if asset is not None and symbol != asset:
                    continue
            elif asset is None and plan is None and event['type'] in _FACTS:
                symbol = None
            else:
                continue
            events.append({'message': event, 'timestamp': _hour(event), 'asset': symbol,
                           'pending': self.issues.get(event['id'], []),
                           'superseded': event['id'] in self.superseded})
        return {
            'orders': [row.export() for row in orders.values()],
            'positions': [position.export(as_text(key)) for key, position in self.positions.items()
                         if key in position_ids and (asset is None or position.asset == asset)],
            'events': events,
        }


class Operations(Radar):
    """Persistent manual operations alongside planning, with the same SQLite format."""

    def _make_session(self, calculator: object) -> OperationalSession:
        return OperationalSession(self.session_id, evidence_ids=self._evidence_ids(), calculator=calculator,
                                  wire_version=OPERATIONS_VERSION)

    def _allows_packet(self, message: dict[str, object] | None) -> bool:
        return True

    def _replay_confirmations(self, preview: Preview) -> tuple[str, ...]:
        # These rows entered the journal only after application and confirmation succeeded.
        return tuple(as_text(item.message['id']) for item in preview.items
                     if item.message is not None and item.message['type'] in _FACTS)
