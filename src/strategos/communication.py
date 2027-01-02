"""Candidate offline JSON boundary and in-memory protocol proof."""
from __future__ import annotations

from collections.abc import Iterable
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import NoReturn, cast

from .calculation_transfer import calculate as calculate
from .calculation_transfer_types import LocalProfile as LocalProfile
from .communication_types import (
    Application as Application,
    CommunicationError as CommunicationError,
    Preview as Preview,
    ReviewItem as ReviewItem,
    _State as _State,
)

from .json_types import as_list, as_object, as_text
from .wire import normalize_message as normalize_message


VERSION = 'strategos/1'
RADAR_VERSION = 'strategos/1.1'
OPERATIONS_VERSION = 'strategos/1.2'
_VERSIONS = (VERSION, RADAR_VERSION, OPERATIONS_VERSION)
_OPERATIONAL_TYPES = {'INTENT', 'ORDER', 'FILL', 'CLOSE_PNL'}
_SCHEMA = as_object(json.loads(Path(__file__).with_name('communication.schema.json').read_text(encoding='utf-8')))
_TYPES = {
    as_text(as_object(as_object(as_object(as_object(_SCHEMA['$defs'])[
        as_text(as_object(entry)['$ref']).rsplit('/', 1)[-1]
    ])['properties'])['type'])['const'])
    for entry in as_list(_SCHEMA['oneOf'])
}
_OUTBOUND = {'STATE', 'REPORT', 'PENDING', 'CALCULATION_RESULT'}
_FACTS = {'ORDER', 'FILL', 'CLOSE_PNL'}
_FENCE = re.compile(r'```json[^\S\r\n]*\r?\n(.+?)\r?\n```', re.DOTALL)
_JSON_TYPES = {'object': dict, 'array': list, 'integer': int, 'string': str,
               'boolean': bool, 'null': type(None)}
IDEMPOTENCY_WINDOW = timedelta(minutes=5)


def _content_hash(message: dict[str, object]) -> str:
    # Include the message id. Two intents with the same sizing fields are distinct
    # decisions; only an exact duplicate packet inside the window is collapsed.
    canonical = json.dumps(message, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return sha256(canonical.encode('utf-8')).hexdigest()


def _error(code: str, path: str, detail: str) -> NoReturn:
    raise CommunicationError(code, path, detail)


def _time(value: object, path: str) -> datetime:
    pattern = as_text(as_object(as_object(_SCHEMA['$defs'])['time'])['pattern'])
    if (type(value) is not str or not re.fullmatch(pattern, value)
            or value.endswith('-00:00')):
        _error('INVALID_TIMESTAMP', path, 'Provide a date and time with a known timezone.')
    text = as_text(value)
    if text[-1] != 'Z' and (int(text[-5:-3]) >= 24 or int(text[-2:]) >= 60):
        _error('INVALID_TIMESTAMP', path, 'Invalid timezone offset.')
    try:
        return datetime.fromisoformat(text.replace('Z', '+00:00'))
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
    text = as_text(raw).strip()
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
        reference = as_text(spec['$ref']).rsplit('/', 1)[-1]
        _check(value, as_object(as_object(_SCHEMA['$defs'])[reference]), path)
        return
    if 'anyOf' in spec:
        if value is not None:
            _check(value, as_object(as_list(spec['anyOf'])[0]), path)
        return
    if 'oneOf' in spec:
        for branch in as_list(spec['oneOf']):
            try:
                _check(value, as_object(branch), path)
                return
            except CommunicationError:
                continue
        _error('INVALID_VALUE', path, 'No schema variant matches.')
    if 'type' in spec and type(value) is not _JSON_TYPES[as_text(spec['type'])]:
        _error('INVALID_TYPE', path, f'Expected type: {spec["type"]}.')
    if 'const' in spec and (type(value) is not type(spec['const']) or value != spec['const']):
        _error('INVALID_VALUE', path, 'Value incompatible with the version or category.')
    if 'enum' in spec and value not in as_list(spec['enum']):
        _error('INVALID_VALUE', path, f'Allowed values: {spec["enum"]}.')
    if 'properties' in spec:
        properties = as_object(spec['properties'])
        mapping = as_object(value)
        for key in mapping:
            field = as_text(key)
            if field not in properties:
                _error('UNKNOWN_FIELD', f'{path}.{field}', 'Field outside the candidate contract.')
        for required_key in as_list(spec['required']):
            if as_text(required_key) not in mapping:
                _error('REQUIRED_FIELD', f'{path}.{required_key}', 'Required field missing.')
        for key, child in mapping.items():
            field = as_text(key)
            _check(child, as_object(properties[field]), f'{path}.{field}')
    if 'items' in spec:
        items = as_list(value)
        minimum_items = spec['minItems']
        assert isinstance(minimum_items, int)
        if len(items) < minimum_items:
            _error('INVALID_VALUE', path, 'Not enough items.')
        for index, child in enumerate(items):
            _check(child, as_object(spec['items']), f'{path}[{index}]')
    if 'minimum' in spec or 'maximum' in spec:
        assert isinstance(value, int)
        if 'minimum' in spec:
            minimum = spec['minimum']
            assert isinstance(minimum, int)
            if value < minimum:
                _error('INVALID_VALUE', path, 'Integer outside the allowed domain.')
        if 'maximum' in spec:
            maximum = spec['maximum']
            assert isinstance(maximum, int)
            if value > maximum:
                _error('INVALID_VALUE', path, 'Integer outside the allowed domain.')
    if 'format' in spec:
        _time(value, path)
    if 'pattern' in spec:
        pattern = as_text(spec['pattern'])
        text = as_text(value)
        matches = re.fullmatch(pattern, text) if pattern.startswith('^') else re.search(pattern, text)
        if not matches:
            _error('INVALID_VALUE', path, 'Format incompatible with the schema.')
    if 'minLength' in spec or 'maxLength' in spec:
        length = len(as_text(value))
        if 'minLength' in spec:
            minimum_length = spec['minLength']
            assert isinstance(minimum_length, int)
            if length < minimum_length:
                _error('INVALID_VALUE', path, 'Length outside the allowed domain.')
        if 'maxLength' in spec:
            maximum_length = spec['maxLength']
            assert isinstance(maximum_length, int)
            if length > maximum_length:
                _error('INVALID_VALUE', path, 'Length outside the allowed domain.')


def _required(data: dict[str, object], keys: tuple[str, ...]) -> None:
    for key in keys:
        if key not in data:
            _error('REQUIRED_FIELD', f'$.data.{key}', 'Field required for this operation.')


def _compare_limits(lower: object, upper: object) -> None:
    if Decimal(as_text(lower)) > Decimal(as_text(upper)):
        _error('INVALID_RANGE', '$.data', 'Lower bound is greater than the upper bound.')


def _validate_values(message: dict[str, object]) -> None:
    kind, data = as_text(message['type']), as_object(message['data'])
    if kind == 'STATE' and 'operational' in data and message['schema'] != OPERATIONS_VERSION:
        _error('OPERATIONAL_VERSION_REQUIRED', '$.schema', 'Operational context requires version 1.2.')
    regions = data.get('regions', ())
    assert isinstance(regions, (list, tuple))
    for region in regions:
        if region is not None:
            bounds = as_object(region)
            _compare_limits(bounds['minimum'], bounds['maximum'])
    scenarios: set[object] = set()
    for raw_scenario in as_list(data.get('scenarios', [])):
        scenario = as_object(raw_scenario)
        if scenario['id'] in scenarios:
            _error('DUPLICATE_ID', '$.data.scenarios', 'Duplicate scenario id in the plan.')
        scenarios.add(scenario['id'])
        region = scenario['entry']
        if region is not None:
            bounds = as_object(region)
            _compare_limits(bounds['minimum'], bounds['maximum'])
        conditions: set[object] = set()
        for raw_condition in as_list(scenario['conditions']):
            condition = as_object(raw_condition)
            if condition['id'] in conditions:
                _error('DUPLICATE_ID', '$.data.scenarios.conditions', 'Duplicate condition id.')
            conditions.add(condition['id'])
            if condition.get('operator') == 'range':
                _compare_limits(condition['minimum'], condition['maximum'])
    raw_scenarios = data.get('scenarios', ())
    scenario_rows = as_list(raw_scenarios) if isinstance(raw_scenarios, list) else []
    for strategy_value in [data.get('strategy', {}), *(
        as_object(item).get('strategy', {}) for item in scenario_rows
    )]:
        strategy = as_object(strategy_value)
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
        if data['costs'] is not None and Decimal(as_text(data['costs'])) < 0:
            _error('INVALID_VALUE', '$.data.costs', 'Reported cost must be non-negative.')


def validate(raw: str) -> dict[str, object]:
    """Validate a standalone message. Session and authority checks follow in preview."""
    decoded = _decode(raw)
    if type(decoded) is not dict:
        _error('INVALID_SCHEMA', '$', 'The packet must be a single JSON object.')
    message = as_object(decoded)
    if message.get('schema') not in _VERSIONS:
        _error('INVALID_SCHEMA', '$.schema', 'Incompatible version.')
    kind = message.get('type')
    if type(kind) is not str or kind not in _TYPES:
        _error('INVALID_SCHEMA', '$.type', 'Unknown category.')
    definition = f'v12{kind}' if message['schema'] == OPERATIONS_VERSION and kind in _OPERATIONAL_TYPES else kind
    _check(message, as_object(as_object(_SCHEMA['$defs'])[definition]))
    typed = message
    _validate_values(typed)
    return typed


def _timestamp_order(earlier: datetime, later: datetime, path: str) -> None:
    if earlier > later:
        _error('INVALID_TEMPORAL_ORDER', path, 'Timestamp is later than the allowed mark.')


def _reference(value: object, collection: object, path: str) -> object:
    if not isinstance(collection, (dict, set, frozenset, list, tuple)):
        raise TypeError('collection')
    if value not in collection:
        _error('UNKNOWN_REFERENCE', path, f'Unknown reference: {value}.')
    return collection[value] if isinstance(collection, dict) else value


def _check_temporality(message: dict[str, object], now: datetime) -> datetime:
    data = as_object(message['data'])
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


def _strategy_updates(state: _State, plan_id: object, data: dict[str, object], *, frozen_originals: bool) -> None:
    """Stage explicit A/B/C updates and retain the latest revision per namespace."""
    updates: dict[tuple[str, str | None, str], dict[str, object]] = {}
    owner = as_text(plan_id)
    scopes: list[tuple[str | None, dict[str, object]]] = [(None, as_object(data.get('strategy', {})))]
    scenarios = data.get('scenarios', ())
    if isinstance(scenarios, list):
        for raw in scenarios:
            row = as_object(raw)
            scopes.append((as_text(row['id']), as_object(row.get('strategy', {}))))
    for scenario_id, strategy in scopes:
        records = strategy.get('abc_records', ())
        if not isinstance(records, (list, tuple)):
            continue
        for raw_record in records:
            record = as_object(raw_record)
            key = (owner, scenario_id, as_text(record['id']))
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
                revision = record['revision']
                previous_revision = previous['revision']
                assert isinstance(revision, int) and isinstance(previous_revision, int)
                valid = (record['type'] == previous['type']
                         and record.get('previous_revision') == previous_revision
                         and revision == previous_revision + 1)
            if not valid:
                _error('INCOMPATIBLE_ABC_REVISION', '$.data.strategy.abc_records',
                       'Use initial revision 1 or link the immediately previous revision.')
            updates[key] = record
    state.abc.update(updates)


def _merge_strategy(state: _State, plan_id: object, scenario_id: str | None, previous: dict[str, object], update: dict[str, object]) -> dict[str, object]:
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
        _check(session_id, as_object(as_object(_SCHEMA['$defs'])['id']), '$.session')
        self._session_id = session_id
        self._evidence = frozenset(evidence_ids)
        self._positions = frozenset(position_ids)
        self._calculator = calculator
        if wire_version not in _VERSIONS:
            _error('INVALID_SCHEMA', '$.schema', 'Unknown export version.')
        self._wire_version = wire_version
        self._state = _State()

    def _register_evidence_ids(self, identifiers: object) -> None:
        assert isinstance(identifiers, Iterable)
        self._evidence = self._evidence.union(as_text(item) for item in identifiers)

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
        assert isinstance(confirmed_ids, Iterable)
        confirmed = frozenset(as_text(item) for item in confirmed_ids)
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
        items: list[ReviewItem] = []
        assert isinstance(originals, Iterable)
        for original in originals:
            assert isinstance(original, str)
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

    def _stage(self, state: _State, original: str, message: dict[str, object], now: datetime, confirmed: frozenset[str] | None) -> tuple[str, ...] | None:
        identifier, kind, data = as_text(message['id']), as_text(message['type']), as_object(message['data'])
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
            previous_event = _reference(message['corrects'], state.events, '$.corrects')
            assert isinstance(previous_event, ReviewItem) and previous_event.message is not None
            correction = previous_event.message
            if correction['type'] != kind:
                _error('INCOHERENT_CORRECTION', '$.corrects', 'A correction must keep the category.')
            _timestamp_order(_time(correction['created_at'], '$.corrects'), created, '$.created_at')
        evidence_rows = data.get('evidence', ())
        if isinstance(evidence_rows, (list, tuple)):
            for evidence in evidence_rows:
                _reference(evidence, self._evidence, '$.data.evidence')
        if kind in {'PLAN', 'REVISION'}:
            scenario_rows = data.get('scenarios', ())
            if isinstance(scenario_rows, list):
                for raw_scenario in scenario_rows:
                    scenario = as_object(raw_scenario)
                    for raw_condition in as_list(scenario['conditions']):
                        condition = as_object(raw_condition)
                        condition_evidence = condition.get('evidence', ())
                        if isinstance(condition_evidence, (list, tuple)):
                            for evidence in condition_evidence:
                                _reference(evidence, self._evidence, '$.data.scenarios.conditions.evidence')
        if kind in {'PLAN', 'REVISION', 'INVALIDATION', 'EVALUATION', 'INTENT', 'CALCULATION_REQUEST'}:
            effects = self._plan_event(state, message, now)
        elif kind == 'OBSERVATION':
            effects = self._observation_event(state, message, correction, created, now)
        elif kind in _FACTS:
            effects = self._fact_event(state, message, correction)
        elif kind == 'PRIORITIZATION':
            asset = as_text(data['asset'])
            prior = state.priorities.get(asset)
            if prior and created < _time(prior['created_at'], '$.data.priorities'):
                _error('STALE_DATA', '$.created_at', 'A more recent priority already exists on the Radar.')
            state.priorities[asset] = data | {
                'message_id': identifier, 'origin': message['origin'], 'created_at': message['created_at'],
            }
            effects = ('PRIORITY_DECLARED',)
        elif kind == 'QUERY':
            filters = as_object(data.get('filters', {}))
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

    def _plan_event(self, state: _State, message: dict[str, object], now: datetime) -> tuple[str, ...]:
        kind, data = as_text(message['type']), as_object(message['data'])
        raw_plan_id = message.get('plan_id')
        frozen = self._wire_version != VERSION or message['schema'] != VERSION
        if kind == 'PLAN':
            plan_id = as_text(raw_plan_id)
            if plan_id in state.plans:
                _error('EVENT_CONFLICT', '$.plan_id', 'An existing plan requires a revision message.')
            _strategy_updates(state, plan_id, data, frozen_originals=frozen)
            state.plans[plan_id] = (message, data, 1, 'active')
            return ('PLAN_PROPOSED',)
        if raw_plan_id is None:
            return ('INTENT_SIMULATED',)
        plan_id = as_text(raw_plan_id)
        stored = _reference(plan_id, state.plans, '$.plan_id')
        assert isinstance(stored, tuple)
        previous, current, revision, status = stored
        assert isinstance(previous, dict) and isinstance(current, dict)
        assert isinstance(revision, int) and isinstance(status, str)
        if message['base_revision'] != revision:
            _error('STALE_REVISION', '$.base_revision', f'Current revision: {revision}. Export the current state.')
        if 'snapshot_id' in data and data['snapshot_id'] != state.snapshot_id:
            _error('STALE_SNAPSHOT', '$.data.snapshot_id', 'Export the current state.')
        _timestamp_order(_time(previous['created_at'], '$.plan_id'),
                         _time(message['created_at'], '$.created_at'), '$.created_at')
        if kind == 'REVISION':
            frozen = frozen or any(
                event.message is not None and event.message.get('plan_id') == plan_id
                and event.message['schema'] != VERSION
                for event in state.events.values()
            )
            _strategy_updates(state, plan_id, data, frozen_originals=frozen)
            changed = current | {key: value for key, value in data.items()
                                 if key not in {'reason', 'snapshot_id'}}
            if 'strategy' in data:
                changed['strategy'] = _merge_strategy(
                    state, plan_id, None, as_object(current.get('strategy', {})), as_object(data['strategy']),
                )
            if 'scenarios' in data:
                prior = {as_text(as_object(row)['id']): as_object(row) for row in as_list(current['scenarios'])}
                changed['scenarios'] = [
                    row | {'strategy': _merge_strategy(
                        state, plan_id, as_text(row['id']),
                        as_object(prior.get(as_text(row['id']), {}).get('strategy', {})),
                        as_object(row.get('strategy', {})),
                    )}
                    if 'strategy' in row or 'strategy' in prior.get(as_text(row['id']), {}) else row
                    for row in (as_object(item) for item in as_list(data['scenarios']))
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
            scenarios = {as_text(as_object(scenario)['id']): as_object(scenario) for scenario in as_list(current['scenarios'])}
            scenario = as_object(_reference(data['scenario_id'], scenarios, '$.data.scenario_id'))
            if kind == 'CALCULATION_REQUEST':
                calculator = self._calculator
                assert calculator is None or isinstance(calculator, LocalProfile)
                state.calculations[as_text(message['id'])] = calculate(calculator, scenario, data)
                return ('CALCULATION_SIMULATED',)
            if kind == 'INTENT':
                if (scenario['side'] == 'neutral' or scenario['entry'] is None
                        or scenario.get('missing_data') or scenario['state'] in
                        {'investigating', 'no_opportunity', 'inconclusive', 'invalidated', 'expired', 'exhausted'}):
                    _error('INCOMPLETE_SCENARIO', '$.data.scenario_id', 'Scenario lacks premises for an intent.')
                if data['side'] != scenario['side']:
                    _error('INCOHERENT_REFERENCE', '$.data.side', 'Side differs from the scenario.')
            if kind == 'EVALUATION':
                conditions = {as_text(as_object(condition)['id']): as_object(condition) for condition in as_list(scenario['conditions'])}
                condition = as_object(_reference(data['condition_id'], conditions, '$.data.condition_id'))
                if 'valid_until' in condition and _time(condition['valid_until'], '$.data.valid_until') <= now:
                    _error('EXPIRED_DATA', '$.data.condition_id', 'Condition expired.')
                observation_ids = data.get('observation_ids', ())
                assert isinstance(observation_ids, (list, tuple))
                for event_id in observation_ids:
                    referenced = _reference(event_id, state.events, '$.data.observation_ids')
                    assert isinstance(referenced, ReviewItem) and referenced.message is not None
                    event = referenced.message
                    observed = _time(data['observed_at'], '$.data.observed_at')
                    event_data = as_object(event['data'])
                    if event['type'] != 'OBSERVATION' or not any(
                        as_object(row)['asset'] == current['asset'] and 'value' in as_object(row)
                        and _time(as_object(row)['observed_at'], '$.data.observation_ids') <= observed
                        and now < _time(as_object(row)['valid_until'], '$.data.observation_ids')
                        for row in as_list(event_data['items'])
                    ):
                        _error('INCOHERENT_REFERENCE', '$.data.observation_ids',
                               'Evaluation requires a current observation of the same asset.')
        return ('EVALUATION_RECORDED',) if kind == 'EVALUATION' else ('INTENT_SIMULATED',)

    def _observation_event(self, state: _State, message: dict[str, object], correction: dict[str, object] | None, created: datetime, now: datetime) -> tuple[str, ...]:
        effects: list[str] = []
        keys: set[tuple[str, str]] = set()
        staged_rows: dict[tuple[str, str], dict[str, object]] = {}
        original_keys: set[tuple[object, object]] = set()
        if correction:
            original_keys = {(as_object(row)['asset'], as_object(row)['field']) for row in as_list(as_object(correction['data'])['items'])}
        for raw_row in as_list(as_object(message['data'])['items']):
            row = as_object(raw_row)
            key = (as_text(row['asset']), as_text(row['field']))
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

    def _fact_event(self, state: _State, message: dict[str, object], correction: dict[str, object] | None) -> tuple[str, ...]:
        if message['schema'] == OPERATIONS_VERSION:
            _error('OPERATIONAL_FACT_REQUIRES_MODE', '$.schema', 'Open operational recording mode.')
        kind, data = as_text(message['type']), as_object(message['data'])
        key = 'position_id' if kind == 'CLOSE_PNL' else 'order_id'
        entity = as_text(message[key])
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
            fill = as_text(data['fill_id'])
            if correction and as_object(correction['data'])['fill_id'] != fill:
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

    def _export(self, kind: str, identifier: str, now: str, data: dict[str, object], **references: object) -> dict[str, object]:
        _time(now, '$.now')
        message = {'schema': self._wire_version, 'id': identifier, 'type': kind, 'session': self._session_id,
                   'created_at': now, 'origin': 'strategos', 'data': data, **references}
        return validate(json.dumps(message, ensure_ascii=False))

    def _export_with_references(self, kind: str, identifier: str, now: str, data: dict[str, object]) -> dict[str, object]:
        result = self._export(kind, identifier, now, data)
        for reference in as_list(as_object(result['data'])['references']):
            _reference(reference, self._state.events, '$.data.references')
        return result

    def export_report(self, identifier: str, *, now: str, summary: str, references: list[str],
                      calculations: list[dict[str, object]] | None = None) -> dict[str, object]:
        data: dict[str, object] = {'snapshot_id': self._state.snapshot_id, 'summary': summary, 'references': references}
        if calculations is not None:
            data['calculations'] = calculations
        return self._export_with_references('REPORT', identifier, now, data)

    def export_pending(self, identifier: str, *, now: str, question: str, reason: str,
                       references: list[str]) -> dict[str, object]:
        data: dict[str, object] = {'snapshot_id': self._state.snapshot_id, 'question': question, 'reason': reason,
                'references': references}
        return self._export_with_references('PENDING', identifier, now, data)

    def export_calculation(self, request_id: str, identifier: str, *, now: str) -> dict[str, object]:
        result = as_object(_reference(request_id, self._state.calculations, '$.data.request_id'))
        request = self._state.events[request_id].message
        assert request is not None
        return self._export('CALCULATION_RESULT', identifier, now,
                            result | {'request_id': request_id},
                            plan_id=request['plan_id'], base_revision=request['base_revision'])

    def _plan_context(self, key: str, plan: tuple[dict[str, object], dict[str, object], int, str], history: list[dict[str, object]]) -> dict[str, object]:
        current, revision = plan[1:3]
        linked_ids = dict.fromkeys(
            identifier for event in history if event['type'] == 'EVALUATION'
            for identifier in as_list(as_object(event['data']).get('observation_ids', []))
        )
        linked: list[dict[str, object]] = []
        for identifier in linked_ids:
            event = self._state.events[as_text(identifier)].message
            assert event is not None
            rows = [row for row in as_list(as_object(event['data'])['items']) if as_object(row)['asset'] == current['asset']]
            projection = {name: event[name] for name in ('id', 'origin', 'created_at', 'corrects') if name in event}
            linked.append(projection | {'items': rows})
        return {'plan_id': key, 'revision': revision, 'current': current | {'revision': revision},
                'history': history, 'referenced_observations': linked}

    def export_state(self, identifier: str, *, now: str, asset: str | None = None, plan_id: str | None = None,
                     session: str | None = None, detailed: bool = False) -> dict[str, object]:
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
        records: list[dict[str, object]] = []
        context_history: dict[str, list[dict[str, object]]] = {key: [] for key in selected}
        observations = [row for row in state.observations.values()
                        if (asset is None and plan_id is None) or row['asset'] in assets]
        observation_ids = {row['message_id'] for row in observations}
        for identifier_in_state, record in state.events.items():
            assert record.message is not None
            owner = record.message.get('plan_id')
            kind = record.message['type']
            if isinstance(owner, str) and owner in selected and kind in {'PLAN', 'REVISION', 'INVALIDATION', 'EVALUATION'}:
                context_history[owner].append(record.message)
            if (asset is not None or plan_id is not None) and owner not in selected:
                is_priority = kind == 'PRIORITIZATION' and as_object(record.message['data'])['asset'] in assets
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
