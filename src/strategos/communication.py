"""Candidate offline JSON boundary and in-memory protocol proof."""
from __future__ import annotations


from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import re

from .calculation_transfer import calculate as calculate
from .communication_types import Application as Application, CommunicationError as CommunicationError, Preview as Preview, ReviewItem as ReviewItem, _State as _State
from .json_types import JsonObject as JsonObject
from .wire import normalize_message as normalize_message


VERSION = 'strategos/1'
RADAR_VERSION = 'strategos/1.1'
OPERATIONS_VERSION = 'strategos/1.2'
_VERSIONS = (VERSION, RADAR_VERSION, OPERATIONS_VERSION)
_OPERATIONAL_TYPES = {'INTENT', 'ORDER', 'FILL', 'CLOSE_PNL'}
_SCHEMA = json.loads(Path(__file__).with_name('communication.schema.json').read_text(encoding='utf-8'))
_TYPES = {
    _SCHEMA['$defs'][entry['$ref'].rsplit('/', 1)[-1]]['properties']['type']['const']
    for entry in _SCHEMA['oneOf']
}
_OUTBOUND = {'STATE', 'REPORT', 'PENDING', 'CALCULATION_RESULT'}
_FACTS = {'ORDER', 'FILL', 'CLOSE_PNL'}
_FENCE = re.compile(r'```json[^\S\r\n]*\r?\n(.+?)\r?\n```', re.DOTALL)
_JSON_TYPES = {'object': dict, 'array': list, 'integer': int, 'string': str,
               'boolean': bool, 'null': type(None)}
IDEMPOTENCY_WINDOW = timedelta(minutes=5)


def _content_hash(message: JsonObject) -> str:
    # Include the message id. Two intents with the same sizing fields are distinct
    # decisions; only an exact duplicate packet inside the window is collapsed.
    canonical = json.dumps(message, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return sha256(canonical.encode('utf-8')).hexdigest()




def _error(code: str, path: str, detail: str) -> None:
    raise CommunicationError(code, path, detail)


def _time(value: object, path: str) -> datetime:
    if (type(value) is not str or not re.fullmatch(_SCHEMA['$defs']['time']['pattern'], value)
            or value.endswith('-00:00')):
        _error('INVALID_TIMESTAMP', path, 'Provide a date and time with a known timezone.')
    if value[-1] != 'Z' and (int(value[-5:-3]) >= 24 or int(value[-2:]) >= 60):
        _error('INVALID_TIMESTAMP', path, 'Invalid timezone offset.')
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        _error('INVALID_TIMESTAMP', path, 'Invalid date, time, or timezone.')


def _pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            _error('INVALID_JSON', '$', f'Duplicate JSON key: {key!r}.')
        result[key] = value
    return result


def _constant(value: str) -> None:
    _error('INVALID_JSON', '$', f'Invalid JSON constant: {value}.')


def _decode(raw: object) -> object:
    if type(raw) is not str:
        _error('INVALID_JSON', '$', 'Provide JSON text.')
    text = raw.strip()
    block = _FENCE.fullmatch(text)
    if block:
        text = block[1]
    try:
        message = json.loads(text, object_pairs_hook=_pairs, parse_constant=_constant)
        json.dumps(message, ensure_ascii=False, allow_nan=False).encode('utf-8')
        if isinstance(message, dict):
            try:
                return normalize_message(message)
            except ValueError as error:
                _error('INVALID_JSON', '$', str(error))
        return message
    except CommunicationError:
        raise
    except (ValueError, OverflowError, RecursionError) as error:
        _error('INVALID_JSON', '$', str(error))


def _check(value: object, spec: dict[str, object], path: str = '$') -> None:
    """Evaluate the JSON Schema keywords used by the bundled candidate."""
    if '$ref' in spec:
        _check(value, _SCHEMA['$defs'][spec['$ref'].rsplit('/', 1)[-1]], path)
        return
    if 'anyOf' in spec:
        if value is not None:
            _check(value, spec['anyOf'][0], path)
        return
    if 'oneOf' in spec:
        for branch in spec['oneOf']:
            try:
                _check(value, branch, path)
                return
            except CommunicationError:
                continue
        _error('INVALID_VALUE', path, 'No schema variant matches.')
    if 'type' in spec and type(value) is not _JSON_TYPES[spec['type']]:
        _error('INVALID_TYPE', path, f'Expected type: {spec["type"]}.')
    if 'const' in spec and (type(value) is not type(spec['const']) or value != spec['const']):
        _error('INVALID_VALUE', path, 'Value incompatible with the version or category.')
    if 'enum' in spec and value not in spec['enum']:
        _error('INVALID_VALUE', path, f'Allowed values: {spec["enum"]}.')
    if 'properties' in spec:
        for key in value:
            if key not in spec['properties']:
                _error('UNKNOWN_FIELD', f'{path}.{key}', 'Field outside the candidate contract.')
        for key in spec['required']:
            if key not in value:
                _error('REQUIRED_FIELD', f'{path}.{key}', 'Required field missing.')
        for key, child in value.items():
            _check(child, spec['properties'][key], f'{path}.{key}')
    if 'items' in spec:
        if len(value) < spec['minItems']:
            _error('INVALID_VALUE', path, 'Not enough items.')
        for index, child in enumerate(value):
            _check(child, spec['items'], f'{path}[{index}]')
    if ('minimum' in spec and value < spec['minimum']
            or 'maximum' in spec and value > spec['maximum']):
        _error('INVALID_VALUE', path, 'Integer outside the allowed domain.')
    if 'format' in spec:
        _time(value, path)
    if 'pattern' in spec:
        pattern = spec['pattern']
        matches = re.fullmatch(pattern, value) if pattern.startswith('^') else re.search(pattern, value)
        if not matches:
            _error('INVALID_VALUE', path, 'Format incompatible with the schema.')
    if ('minLength' in spec and len(value) < spec['minLength']
            or 'maxLength' in spec and len(value) > spec['maxLength']):
        _error('INVALID_VALUE', path, 'Length outside the allowed domain.')


def _required(data: JsonObject, keys: tuple[str, ...]) -> None:
    for key in keys:
        if key not in data:
            _error('REQUIRED_FIELD', f'$.data.{key}', 'Field required for this operation.')


def _compare_limits(lower: object, upper: object) -> None:
    if Decimal(lower) > Decimal(upper):
        _error('INVALID_RANGE', '$.data', 'Lower bound is greater than the upper bound.')


def _validate_values(message: JsonObject) -> None:
    kind, data = message['type'], message['data']
    if kind == 'STATE' and 'operational' in data and message['schema'] != OPERATIONS_VERSION:
        _error('OPERATIONAL_VERSION_REQUIRED', '$.schema', 'Operational context requires version 1.2.')
    for region in data.get('regions', ()):
        if region is not None:
            _compare_limits(region['minimum'], region['maximum'])
    scenarios = set()
    for scenario in data.get('scenarios', ()):
        if scenario['id'] in scenarios:
            _error('DUPLICATE_ID', '$.data.scenarios', 'Duplicate scenario id in the plan.')
        scenarios.add(scenario['id'])
        region = scenario['entry']
        if region is not None:
            _compare_limits(region['minimum'], region['maximum'])
        conditions = set()
        for condition in scenario['conditions']:
            if condition['id'] in conditions:
                _error('DUPLICATE_ID', '$.data.scenarios.conditions', 'Duplicate condition id.')
            conditions.add(condition['id'])
            if condition.get('operator') == 'range':
                _compare_limits(condition['minimum'], condition['maximum'])
    for strategy in [data.get('strategy', {}), *(
        item.get('strategy', {}) for item in data.get('scenarios', ())
    )]:
        if 'information_cutoff' in strategy:
            _timestamp_order(_time(strategy['information_cutoff'], '$.data.strategy.information_cutoff'),
                             _time(message['created_at'], '$.created_at'),
                             '$.data.strategy.information_cutoff')
        if any(strategy.get(key) is not None for key in ('exit_price', 'financial_stop')):
            if 'price_unit' not in strategy:
                _error('REQUIRED_FIELD', '$.data.strategy.price_unit', 'Provide BRL/share.')
    if kind == 'INTENT':
        if data['order_type'] == 'limit' and data.get('limit_price') is None:
            _error('INSUFFICIENT_DATA', '$.data.limit_price', 'Provide the proposal limit price.')
        if data['order_type'] == 'market' and data.get('limit_price') is not None:
            _error('INVALID_VALUE', '$.data.limit_price', 'A market intent does not use a limit price.')
        if (('plan_id' in message) != ('base_revision' in message)
                or ('plan_id' not in message and 'scenario_id' in data)):
            _error('INSUFFICIENT_DATA', '$.plan_id', 'A reference requires a plan and base revision.')
    if kind == 'ORDER' and data['action'] == 'register':
        _required(data, ('asset', 'side', 'quantity', 'limit_price', 'unit'))
    if kind == 'ORDER' and message['schema'] == OPERATIONS_VERSION:
        metadata = {'position_id', 'operation_id', 'position_effect', 'asset', 'side', 'intent_id'}
        if data['action'] == 'register':
            _required(data, ('position_id', 'operation_id', 'position_effect'))
        elif metadata.intersection(data):
            _error('FIELD_NOT_ALLOWED', '$.data', 'An update preserves the order identity.')
        else:
            changing = {'quantity', 'limit_price'}.intersection(data)
            if (data['action'] == 'amend') != bool(changing):
                _error('INVALID_VALUE', '$.data', 'Quantity or price applies only to an amendment.')
    if kind in {'FILL', 'CLOSE_PNL'} and 'costs' in data:
        _required(data, ('currency',))
        if data['costs'] is not None and Decimal(data['costs']) < 0:
            _error('INVALID_VALUE', '$.data.costs', 'Reported cost must be non-negative.')


def validate(raw: str) -> JsonObject:
    """Validate a standalone message. Session and authority checks follow in preview."""
    message = _decode(raw)
    if type(message) is not dict:
        _error('INVALID_SCHEMA', '$', 'The packet must be a single JSON object.')
    if message.get('schema') not in _VERSIONS:
        _error('INVALID_SCHEMA', '$.schema', 'Incompatible version.')
    kind = message.get('type')
    if type(kind) is not str or kind not in _TYPES:
        _error('INVALID_SCHEMA', '$.type', 'Unknown category.')
    definition = f'v12{kind}' if message['schema'] == OPERATIONS_VERSION and kind in _OPERATIONAL_TYPES else kind
    _check(message, _SCHEMA['$defs'][definition])
    _validate_values(message)
    return message










def _timestamp_order(earlier: datetime, later: datetime, path: str) -> None:
    if earlier > later:
        _error('INVALID_TEMPORAL_ORDER', path, 'Timestamp is later than the allowed mark.')


def _reference(value: object, collection: object, path: str) -> object:
    if value not in collection:
        _error('UNKNOWN_REFERENCE', path, f'Unknown reference: {value}.')
    return collection[value] if isinstance(collection, dict) else value


def _check_temporality(message: JsonObject, now: datetime) -> datetime:
    data = message['data']
    created = _time(message['created_at'], '$.created_at')
    if created > now:
        _error('FUTURE_DATA', '$.created_at', 'Message is later than the validation time.')
    if 'observed_at' in data:
        _timestamp_order(_time(data['observed_at'], '$.data.observed_at'), created,
                         '$.data.observed_at')
    if 'timestamp' in data:
        _timestamp_order(_time(data['timestamp'], '$.data.timestamp'), created, '$.data.timestamp')
    if 'valid_until' in data:
        validity = _time(data['valid_until'], '$.data.valid_until')
        _timestamp_order(created, validity, '$.data.valid_until')
        if validity <= now:
            _error('EXPIRED_DATA', '$.data.valid_until', 'Message validity has expired.')
    return created


def _strategy_updates(state: _State, plan_id: object, data: JsonObject, *, frozen_originals: bool) -> None:
    """Stage explicit A/B/C updates and retain the latest revision per namespace."""
    updates = {}
    scopes = [(None, data.get('strategy', {}))]
    scopes.extend((row['id'], row.get('strategy', {})) for row in data.get('scenarios', ()))
    for scenario_id, strategy in scopes:
        for record in strategy.get('abc_records', ()):
            key = (plan_id, scenario_id, record['id'])
            if key in updates:
                _error('DUPLICATE_ID', '$.data.strategy.abc_records', 'Duplicate A/B/C id.')
            previous = state.abc.get(key)
            if frozen_originals and previous is not None and previous['type'] in {'A', 'B'}:
                if record != previous:
                    _error('FROZEN_ABC_ORIGINAL', '$.data.strategy.abc_records',
                           'Keep the A/B original and record updates as C.')
                updates[key] = previous
                continue
            if previous is None:
                valid = record['revision'] == 1 and 'previous_revision' not in record
            else:
                valid = (record['type'] == previous['type']
                         and record.get('previous_revision') == previous['revision']
                         and record['revision'] == previous['revision'] + 1)
            if not valid:
                _error('INCOMPATIBLE_ABC_REVISION', '$.data.strategy.abc_records',
                       'Use initial revision 1 or link the immediately previous revision.')
            updates[key] = record
    state.abc.update(updates)


def _merge_strategy(state: _State, plan_id: object, scenario_id: str | None, previous: JsonObject, update: JsonObject) -> JsonObject:
    strategy = previous | update
    if 'abc_records' in update:
        strategy['abc_records'] = [
            record for (owner, scope, _), record in state.abc.items()
            if owner == plan_id and scope == scenario_id
        ]
    return strategy


class Session:
    """In-memory synthetic state. The caller supplies the clock and human decisions."""

    def __init__(self, session_id: str, *, evidence_ids: tuple[str, ...] | list[str] = (), position_ids: tuple[str, ...] | list[str] = (), calculator: object = None,
                 wire_version: str = VERSION) -> None:
        _check(session_id, _SCHEMA['$defs']['id'], '$.session')
        self._session_id = session_id
        self._evidence = frozenset(evidence_ids)
        self._positions = frozenset(position_ids)
        self._calculator = calculator
        if wire_version not in _VERSIONS:
            _error('INVALID_SCHEMA', '$.schema', 'Unknown export version.')
        self._wire_version = wire_version
        self._state = _State()

    def _register_evidence_ids(self, identifiers: object) -> None:
        self._evidence = self._evidence.union(identifiers)

    def preview(self, originals: object, *, now: str) -> Preview:
        review, _ = self._evaluate(originals, _time(now, '$.now'))
        return review

    def apply(self, preview: Preview, *, authorized: bool, now: str, confirmed_ids: object = ()) -> Application:
        if not preview.valid:
            return Application(False, preview.items)
        if authorized is not True:
            return Application(False, tuple(
                replace(item, status='REJECTED', code='AUTHORIZATION_REQUIRED', path='$',
                        detail='Authorize application outside the JSON.')
                for item in preview.items
            ))
        if isinstance(confirmed_ids, str):
            _error('INVALID_TYPE', '$.confirmations', 'Provide a collection of confirmed ids.')
        confirmed = frozenset(confirmed_ids)
        updated, staged = self._evaluate(
            (item.original for item in preview.items), _time(now, '$.now'), confirmed,
        )
        if not updated.valid:
            return Application(False, updated.items)
        if any(item.status != 'ALREADY_APPLIED' for item in updated.items):
            changed_effect = any((before.status, before.effects) != (after.status, after.effects)
                                 for before, after in zip(preview.items, updated.items))
            if preview.base_version != updated.base_version or changed_effect:
                return Application(False, tuple(
                    replace(item, status='REJECTED', code='STALE_PREVIEW', path='$',
                            detail='Generate a new preview before applying.')
                    for item in updated.items
                ))
        self._state = staged
        return Application(True, tuple(
            replace(item, status='APPLIED') if item.status != 'ALREADY_APPLIED' else item
            for item in updated.items
        ))

    def _evaluate(self, originals: object, now: datetime, confirmed: frozenset[str] | None = None) -> tuple[Preview, _State]:
        staged = deepcopy(self._state)
        items = []
        for original in originals:
            message = None
            try:
                message = validate(original)
                effects = self._stage(staged, original, message, now, confirmed)
                if effects is None:
                    status = 'ALREADY_APPLIED'
                elif message['type'] in _FACTS:
                    status = 'CONFIRMATION_REQUIRED'
                else:
                    status = 'READY'
                item = ReviewItem(original, status, deepcopy(message), effects=effects or ())
            except CommunicationError as error:
                item = ReviewItem(original, 'REJECTED', message, error.code, error.path, error.detail)
            items.append(item)
        return Preview(tuple(items), self._state.version), staged

    def _stage(self, state: _State, original: str, message: JsonObject, now: datetime, confirmed: frozenset[str] | None) -> tuple[str, ...] | None:
        identifier, kind, data = message['id'], message['type'], message['data']
        if message['session'] != self._session_id:
            _error('SESSION_MISMATCH', '$.session', 'The message belongs to another session.')
        if kind in _OUTBOUND:
            _error('DIRECTION_NOT_ALLOWED', '$.type', 'Category reserved for export.')
        previous = state.events.get(identifier) or state.queries.get(identifier)
        if previous is not None:
            if message != previous.message:
                _error('EVENT_CONFLICT', '$.id', 'Id already associated with different content.')
            return None
        digest = _content_hash(message)
        receipt = state.receipts.get(digest)
        if receipt is not None and now - receipt <= IDEMPOTENCY_WINDOW:
            return None
        created = _check_temporality(message, now)
        if kind in _FACTS and confirmed is not None and identifier not in confirmed:
            _error('HUMAN_CONFIRMATION_REQUIRED', '$.id', 'Confirm the fact outside the JSON.')
        correction = None
        if 'corrects' in message:
            correction = _reference(message['corrects'], state.events, '$.corrects').message
            if correction['type'] != kind:
                _error('INCOHERENT_CORRECTION', '$.corrects', 'A correction must keep the category.')
            _timestamp_order(_time(correction['created_at'], '$.corrects'), created, '$.created_at')
        for evidence in data.get('evidence', ()):
            _reference(evidence, self._evidence, '$.data.evidence')
        if kind in {'PLAN', 'REVISION'}:
            for scenario in data.get('scenarios', ()):
                for condition in scenario['conditions']:
                    for evidence in condition.get('evidence', ()):
                        _reference(evidence, self._evidence, '$.data.scenarios.conditions.evidence')
        if kind in {'PLAN', 'REVISION', 'INVALIDATION', 'EVALUATION', 'INTENT', 'CALCULATION_REQUEST'}:
            effects = self._plan_event(state, message, now)
        elif kind == 'OBSERVATION':
            effects = self._observation_event(state, message, correction, created, now)
        elif kind in _FACTS:
            effects = self._fact_event(state, message, correction)
        elif kind == 'PRIORITIZATION':
            prior = state.priorities.get(data['asset'])
            if prior and created < _time(prior['created_at'], '$.data.priorities'):
                _error('STALE_DATA', '$.created_at', 'A more recent priority already exists on the Radar.')
            state.priorities[data['asset']] = data | {
                'message_id': identifier, 'origin': message['origin'], 'created_at': message['created_at'],
            }
            effects = ('PRIORITY_DECLARED',)
        elif kind == 'QUERY':
            filters = data.get('filters', {})
            for key, collection in (('plan_id', state.plans), ('order_id', state.orders),
                                    ('position_id', self._positions)):
                if key in filters:
                    _reference(filters[key], collection, f'$.data.filters.{key}')
            effects = ('READ_ONLY_QUERY',)
            state.queries[identifier] = ReviewItem(original, 'APPLIED', message, effects=effects)
            return effects
        else:
            effects = ('DESCRIPTIVE_MEMORY',)

        state.events[identifier] = ReviewItem(original, 'APPLIED', message, effects=effects)
        state.receipts[_content_hash(message)] = now
        state.version += 1
        return effects

    def _plan_event(self, state: _State, message: JsonObject, now: datetime) -> tuple[str, ...]:
        kind, data = message['type'], message['data']
        plan_id = message.get('plan_id')
        frozen = self._wire_version != VERSION or message['schema'] != VERSION
        if kind == 'PLAN':
            if plan_id in state.plans:
                _error('EVENT_CONFLICT', '$.plan_id', 'An existing plan requires a revision message.')
            _strategy_updates(state, plan_id, data, frozen_originals=frozen)
            state.plans[plan_id] = (message, data, 1, 'active')
            return ('PLAN_PROPOSED',)
        if plan_id is None:
            return ('INTENT_SIMULATED',)
        previous, current, revision, status = _reference(plan_id, state.plans, '$.plan_id')
        if message['base_revision'] != revision:
            _error('STALE_REVISION', '$.base_revision', f'Current revision: {revision}. Export the current state.')
        if 'snapshot_id' in data and data['snapshot_id'] != state.snapshot_id:
            _error('STALE_SNAPSHOT', '$.data.snapshot_id', 'Export the current state.')
        _timestamp_order(_time(previous['created_at'], '$.plan_id'),
                         _time(message['created_at'], '$.created_at'), '$.created_at')
        if kind == 'REVISION':
            frozen = frozen or any(
                event.message.get('plan_id') == plan_id and event.message['schema'] != VERSION
                for event in state.events.values()
            )
            _strategy_updates(state, plan_id, data, frozen_originals=frozen)
            changed = current | {key: value for key, value in data.items()
                                 if key not in {'reason', 'snapshot_id'}}
            if 'strategy' in data:
                changed['strategy'] = _merge_strategy(
                    state, plan_id, None, current.get('strategy', {}), data['strategy'],
                )
            if 'scenarios' in data:
                prior = {row['id']: row for row in current['scenarios']}
                changed['scenarios'] = [
                    row | {'strategy': _merge_strategy(
                        state, plan_id, row['id'], prior.get(row['id'], {}).get('strategy', {}),
                        row.get('strategy', {}),
                    )}
                    if 'strategy' in row or 'strategy' in prior.get(row['id'], {}) else row
                    for row in data['scenarios']
                ]
            state.plans[plan_id] = (message, changed, revision + 1, 'active')
            return ('PLAN_REVISED',)
        if kind == 'INVALIDATION':
            state.plans[plan_id] = (message, current | {'valid_until': data['valid_until']},
                                    revision + 1, 'invalidated')
            return ('PLAN_INVALIDATED',)
        if status == 'invalidated' or _time(current['valid_until'], '$.data.valid_until') <= now:
            _error('INACTIVE_PLAN', '$.plan_id', 'Plan invalidated or expired.')
        if kind == 'INTENT' and data['asset'] != current['asset']:
            _error('INCOHERENT_REFERENCE', '$.data.asset', 'Asset differs from the plan.')
        if 'scenario_id' in data:
            scenarios = {scenario['id']: scenario for scenario in current['scenarios']}
            scenario = _reference(data['scenario_id'], scenarios, '$.data.scenario_id')
            if kind == 'CALCULATION_REQUEST':
                state.calculations[message['id']] = calculate(self._calculator, scenario, data)
                return ('CALCULATION_SIMULATED',)
            if kind == 'INTENT':
                if (scenario['side'] == 'neutral' or scenario['entry'] is None
                        or scenario.get('missing_data') or scenario['state'] in
                        {'investigating', 'no_opportunity', 'inconclusive', 'invalidated', 'expired', 'exhausted'}):
                    _error('INCOMPLETE_SCENARIO', '$.data.scenario_id', 'Scenario lacks premises for an intent.')
                if data['side'] != scenario['side']:
                    _error('INCOHERENT_REFERENCE', '$.data.side', 'Side differs from the scenario.')
            if kind == 'EVALUATION':
                conditions = {condition['id']: condition for condition in scenario['conditions']}
                condition = _reference(data['condition_id'], conditions, '$.data.condition_id')
                if 'valid_until' in condition and _time(condition['valid_until'], '$.data.valid_until') <= now:
                    _error('EXPIRED_DATA', '$.data.condition_id', 'Condition expired.')
                for event_id in data.get('observation_ids', ()):
                    event = _reference(event_id, state.events, '$.data.observation_ids').message
                    observed = _time(data['observed_at'], '$.data.observed_at')
                    if event['type'] != 'OBSERVATION' or not any(
                        row['asset'] == current['asset'] and 'value' in row
                        and _time(row['observed_at'], '$.data.observation_ids') <= observed
                        and now < _time(row['valid_until'], '$.data.observation_ids')
                        for row in event['data']['items']
                    ):
                        _error('INCOHERENT_REFERENCE', '$.data.observation_ids',
                               'Evaluation requires a current observation of the same asset.')
        return ('EVALUATION_RECORDED',) if kind == 'EVALUATION' else ('INTENT_SIMULATED',)

    def _observation_event(self, state: _State, message: JsonObject, correction: JsonObject | None, created: datetime, now: datetime) -> tuple[str, ...]:
        effects = []
        keys = set()
        staged_rows = {}
        original_keys = set()
        if correction:
            original_keys = {(row['asset'], row['field']) for row in correction['data']['items']}
        for row in message['data']['items']:
            key = (row['asset'], row['field'])
            if key in keys:
                _error('DUPLICATE_ID', '$.data.items', 'The same asset field is repeated in the batch.')
            keys.add(key)
            if correction and key not in original_keys:
                _error('INCOHERENT_CORRECTION', '$.corrects', 'Asset or field missing from the original.')
            if row.get('evidence_id') is not None:
                _reference(row['evidence_id'], self._evidence, '$.data.items.evidence_id')
            observed = _time(row['observed_at'], '$.data.items.observed_at')
            validity = _time(row['valid_until'], '$.data.items.valid_until')
            _timestamp_order(observed, created, '$.data.items.observed_at')
            _timestamp_order(observed, validity, '$.data.items.valid_until')
            prior = state.observations.get(key)
            if prior and row['unit'] != prior['unit']:
                _error('INCOHERENT_UNIT', '$.data.items.unit', 'Unit differs from the recorded field.')
            if row['field'] in {'price', 'vwap'} and row['unit'] != 'BRL/share':
                _error('INCOHERENT_UNIT', '$.data.items.unit', 'Price and VWAP use BRL per share.')
            if 'value' not in row:
                effects.append('FIELD_PRESERVED')
            elif prior and observed < _time(prior['observed_at'], '$.data.items.observed_at'):
                effects.append('LATE_OBSERVATION')
            elif validity <= now:
                effects.append('EXPIRED_OBSERVATION')
            else:
                if prior and observed == _time(prior['observed_at'], '$.data.items.observed_at'):
                    if message.get('corrects') != prior['message_id']:
                        _error('OBSERVATION_CONFLICT', '$.data.items.observed_at',
                               'The same instant requires a correction linked to the current observation.')
                staged_rows[key] = row | {'message_id': message['id']}
                effects.append('OBSERVATION_UPDATED')
        state.observations.update(staged_rows)
        return tuple(effects)

    def _fact_event(self, state: _State, message: JsonObject, correction: JsonObject | None) -> tuple[str, ...]:
        if message['schema'] == OPERATIONS_VERSION:
            _error('OPERATIONAL_FACT_REQUIRES_MODE', '$.schema', 'Open operational recording mode.')
        kind, data = message['type'], message['data']
        key = 'position_id' if kind == 'CLOSE_PNL' else 'order_id'
        entity = message[key]
        if correction and correction[key] != entity:
            _error('INCOHERENT_CORRECTION', '$.corrects', 'A correction must keep the reference.')
        if kind == 'ORDER':
            if data['action'] == 'register' and not correction:
                if entity in state.orders:
                    _error('EVENT_CONFLICT', '$.order_id', 'Order identifier already recorded.')
                state.orders.add(entity)
            else:
                _reference(entity, state.orders, '$.order_id')
        elif kind == 'FILL':
            _reference(entity, state.orders, '$.order_id')
            fill = data['fill_id']
            if correction and correction['data']['fill_id'] != fill:
                _error('INCOHERENT_CORRECTION', '$.data.fill_id', 'Fill identifier mismatch.')
            if fill in state.fills and not correction:
                _error('EVENT_CONFLICT', '$.data.fill_id', 'Fill identifier already recorded.')
            state.fills[fill] = entity
        else:
            _reference(entity, self._positions, '$.position_id')
        return ('SYNTHETIC_FACT_RECORD',)

    def applied_records(self) -> tuple[ReviewItem, ...]:
        """Return original state events and validation outcomes, in application order."""
        return deepcopy(tuple(self._state.events.values()))

    def _export(self, kind: str, identifier: str, now: str, data: JsonObject, **references: object) -> JsonObject:
        _time(now, '$.now')
        message = {'schema': self._wire_version, 'id': identifier, 'type': kind, 'session': self._session_id,
                   'created_at': now, 'origin': 'strategos', 'data': data, **references}
        return validate(json.dumps(message, ensure_ascii=False))

    def _export_with_references(self, kind: str, identifier: str, now: str, data: JsonObject) -> JsonObject:
        result = self._export(kind, identifier, now, data)
        for reference in result['data']['references']:
            _reference(reference, self._state.events, '$.data.references')
        return result

    def export_report(self, identifier: str, *, now: str, summary: str, references: list[str],
                      calculations: list[JsonObject] | None = None) -> JsonObject:
        data = {'snapshot_id': self._state.snapshot_id, 'summary': summary, 'references': references}
        if calculations is not None:
            data['calculations'] = calculations
        return self._export_with_references('REPORT', identifier, now, data)

    def export_pending(self, identifier: str, *, now: str, question: str, reason: str,
                       references: list[str]) -> JsonObject:
        data = {'snapshot_id': self._state.snapshot_id, 'question': question, 'reason': reason,
                'references': references}
        return self._export_with_references('PENDING', identifier, now, data)

    def export_calculation(self, request_id: str, identifier: str, *, now: str) -> JsonObject:
        result = _reference(request_id, self._state.calculations, '$.data.request_id')
        request = self._state.events[request_id].message
        return self._export('CALCULATION_RESULT', identifier, now,
                            result | {'request_id': request_id},
                            plan_id=request['plan_id'], base_revision=request['base_revision'])

    def _plan_context(self, key: str, plan: tuple[JsonObject, JsonObject, int, str], history: list[JsonObject]) -> JsonObject:
        current, revision = plan[1:3]
        linked_ids = dict.fromkeys(
            identifier for event in history if event['type'] == 'EVALUATION'
            for identifier in event['data'].get('observation_ids', ())
        )
        linked = []
        for identifier in linked_ids:
            event = self._state.events[identifier].message
            rows = [row for row in event['data']['items'] if row['asset'] == current['asset']]
            projection = {key: event[key] for key in ('id', 'origin', 'created_at', 'corrects') if key in event}
            linked.append(projection | {'items': rows})
        return {'plan_id': key, 'revision': revision, 'current': current | {'revision': revision},
                'history': history, 'referenced_observations': linked}

    def export_state(self, identifier: str, *, now: str, asset: str | None = None, plan_id: str | None = None,
                     session: str | None = None, detailed: bool = False) -> JsonObject:
        instant = _time(now, '$.now')
        state = self._state
        if session is not None and session != self._session_id:
            _error('SESSION_MISMATCH', '$.session', 'Recovery is limited to the local session.')
        if plan_id is not None:
            _reference(plan_id, state.plans, '$.plan_id')
        detailed = detailed or any(value is not None for value in (asset, plan_id, session))
        selected = {key: plan for key, plan in state.plans.items()
                    if (plan_id is None or key == plan_id) and (asset is None or plan[1]['asset'] == asset)}
        assets = {plan[1]['asset'] for plan in selected.values()}
        if asset is not None and plan_id is None:
            assets.add(asset)
        plans = [
            {'plan_id': plan_id, 'asset': data['asset'], 'revision': revision,
             'state': 'expired' if status == 'active' and
             _time(data['valid_until'], '$.data.valid_until') <= instant else status,
             'message_id': message['id'], 'valid_until': data['valid_until']}
            for plan_id, (message, data, revision, status) in selected.items()
        ]
        records = []
        context_history = {key: [] for key in selected}
        observations = [row for row in state.observations.values()
                        if (asset is None and plan_id is None) or row['asset'] in assets]
        observation_ids = {row['message_id'] for row in observations}
        for identifier_in_state, record in state.events.items():
            owner = record.message.get('plan_id')
            kind = record.message['type']
            if owner in selected and kind in {'PLAN', 'REVISION', 'INVALIDATION', 'EVALUATION'}:
                context_history[owner].append(record.message)
            if (asset is not None or plan_id is not None) and owner not in selected:
                is_priority = kind == 'PRIORITIZATION' and record.message['data']['asset'] in assets
                if identifier_in_state not in observation_ids and not is_priority:
                    continue
            item = {'id': identifier_in_state, 'type': record.message['type'],
                    'effects': list(record.effects)}
            for key in ('corrects', 'plan_id', 'base_revision', 'order_id', 'position_id'):
                if key in record.message:
                    item[key] = record.message[key]
            records.append(item)
        data = {'snapshot_id': state.snapshot_id, 'version': state.version, 'plans': plans,
                'observations': observations, 'records': records}
        if detailed:
            data['context'] = [
                self._plan_context(key, plan, context_history[key]) for key, plan in selected.items()
            ]
        if self._wire_version != VERSION:
            data['priorities'] = [priority for asset, priority in state.priorities.items()
                                   if (asset is None and plan_id is None) or asset in assets]
        return self._export('STATE', identifier, now, data)
