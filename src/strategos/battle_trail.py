"""Read-only reconstruction from canonical records, plus append-only operator notes."""
from __future__ import annotations

from .data_access import run_query as run_query, run_query_many as run_query_many


from collections.abc import Iterator
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from .communication import _decode as _decode
from .json_types import as_list, as_object, as_text
from .geometry_protocol import geometry as geometry
from .treasury_store import FinancialStore as FinancialStore, _dump as _dump, _read_wire as _read_wire


NOTE_TYPES = ('Human observation', 'Interpretation', 'Decision', 'Execution',
              'Financial result', 'Discipline', 'BIASES', 'Non-participation',
              'Documented opportunity', 'Divergence', 'Disputed price')
FORMAT = 'strategos/trail-query/1'


def install(db: sqlite3.Connection) -> None:
    run_query(db, 'create_battle_notes')
    run_query(db, 'trigger_battle_notes_no_update')
    run_query(db, 'trigger_battle_notes_no_delete')


def _instant(value: object) -> datetime | None:
    if value is None:
        return None
    parsed = datetime.fromisoformat(as_text(value))
    if parsed.utcoffset() is None:
        raise ValueError('Provide a date and time with a timezone.')
    return parsed


def chronological_key(row: dict[str, object]) -> tuple[datetime, datetime, object, object, object]:
    fallback = datetime.max.replace(tzinfo=timezone.utc)
    return (_instant(row['occurred_at'] or row['recorded_at'] or row.get('context_at')) or fallback,
            _instant(row['recorded_at']) or fallback, row.get('origin', ''),
            row.get('canonical_order', ()), row['id'])


def _entry(origin: str, identifier: object, nature: object, registered: object, data: object, *, fact: object = None, available: object = None,
           asset: object = None, plan: object = None, revision: object = None, scenarios: object = (), corrects: object = None, refs: object = ()) -> dict[str, object]:
    return dict(id=f'{origin}:{identifier}', origin=origin, record=identifier,
                nature=nature, asset=asset, plan=plan, revision=revision,
                scenarios=list(scenarios) if isinstance(scenarios, (list, tuple)) else [], occurred_at=fact, available_at=available,
                recorded_at=registered, corrects=corrects,
                references=list(dict.fromkeys(refs)) if isinstance(refs, (list, tuple)) else [],
                data=data)


def _operations(db: sqlite3.Connection, session: str) -> Iterator[dict[str, object]]:
    scopes: dict[object, tuple[object, object, object, object]] = {}
    plans: dict[object, object] = {}
    evidence = dict(run_query(db, 'select_evidence', (session,)))
    for raw, registered, batch, position in run_query(db, 'select_messages', (session,)):
        message = as_object(_decode(raw))
        digest = sha256(raw.encode('utf-8')).hexdigest()
        data = as_object(message['data'])
        identifier, kind = message['id'], message['type']
        refs = [value for source in (message, data) for key, value in source.items()
                if key in {'order_id', 'position_id', 'intent_id', 'execucao_id',
                           'plan_id', 'movimento_id'} and value != identifier]
        observation_ids = data.get('observation_ids', [])
        if isinstance(observation_ids, list):
            refs.extend(observation_ids)
        inherited = next((scopes[ref] for ref in refs if ref in scopes and scopes[ref][0]), (None,) * 4)
        plan = message.get('plan_id') or inherited[1]
        asset = data.get('asset') or plans.get(plan) or inherited[0]
        revision = data.get('revision') or message.get('base_revision') or inherited[2]
        if kind in {'REVISION', 'INVALIDATION'}:
            base_revision = message['base_revision']
            assert isinstance(base_revision, int)
            revision = base_revision + 1
        raw_scenarios = data.get('scenarios', [])
        scenarios = [as_object(row)['id'] for row in raw_scenarios] if isinstance(raw_scenarios, list) else []
        if 'scenario_id' in data:
            scenarios = [data['scenario_id']]
        if not scenarios:
            inherited_scenarios = inherited[3]
            scenarios = list(inherited_scenarios) if isinstance(inherited_scenarios, list) else []
        scopes[identifier] = asset, plan, revision, scenarios
        if plan and asset:
            plans[plan] = asset
        if kind == 'OBSERVATION':
            for index, raw_item in enumerate(as_list(data['items']), 1):
                item = as_object(raw_item)
                row = _entry('operational', f'{identifier}/{index}', kind, registered,
                             dict(message=identifier, schema=message['schema'], origin=message['origin'],
                                  created_at=message['created_at'], observacao=item,
                                  evidence=evidence.get(item.get('evidence_id'))),
                             fact=item['observed_at'], asset=item['asset'], corrects=message.get('corrects'))
                yield row | {'sha256_original': digest, 'canonical_order': [batch, position, index]}
        else:
            row = _entry('operational', identifier, kind, registered, message,
                         fact=data.get('timestamp') or data.get('observed_at'), asset=asset, plan=plan,
                         revision=revision, scenarios=scenarios, corrects=message.get('corrects'), refs=refs)
            yield row | {'sha256_original': digest, 'canonical_order': [batch, position]}


def _financial(db: sqlite3.Connection, account: str) -> Iterator[dict[str, object]]:
    FinancialStore._bind(db, lambda: datetime.now(timezone.utc))._read(account)
    assets: dict[object, object] = {}
    financial_session = None
    names = dict(open='FINANCIAL_OPEN', close='FINANCIAL_CLOSE',
                 observation='FINANCIAL_OBSERVATION', reserve='FINANCIAL_AUTHORIZATION',
                 amend='AUTHORIZATION_REVISION', fact='FINANCIAL_FACT',
                 external='EXTERNAL_FINANCIAL_FACT', journal='FINANCIAL_RECONCILIATION',
                 policy='FINANCIAL_POLICY', blocked='FINANCIAL_BLOCK')
    for command, kind, raw, registered, seal, version in run_query(db, 'select_events', (account,)):
        values = _read_wire(json.loads(raw))
        assert isinstance(values, tuple)
        if kind == 'open':
            financial_session = values[0].id
        for index, value in enumerate(values, 1):
            if value is None or (index > 1 and kind not in {'journal', 'observation'}):
                continue
            stamp = getattr(value, 'stamp', None)
            evidence = getattr(value, 'evidence', None)
            commitment = getattr(value, 'commitment_id', None)
            asset = getattr(value, 'asset', None) or assets.get(commitment)
            if kind in {'reserve', 'amend'}:
                assets[value.id] = asset
            fact = (getattr(value, 'occurred_at', None) or getattr(stamp, 'fact_at', None)
                    or getattr(evidence, 'observed_at', None))
            available = getattr(value, 'discovered_at', None) or getattr(stamp, 'discovered_at', None)
            refs = [ref for ref in (commitment, getattr(value, 'id', None), getattr(value, 'operation_id', None),
                                   getattr(getattr(value, 'key', None), 'position', None)) if ref]
            row = _entry('financeiro', f'{command}/{index}', names[kind], registered,
                         dict(seal=seal, financial_session=financial_session, record=json.loads(_dump(value)),
                              context=json.loads(_dump(values[1:])) if kind in {'reserve', 'amend', 'external'} else None),
                         fact=fact.isoformat() if fact else None,
                         available=available.isoformat() if available else None, asset=asset,
                         corrects=getattr(value, 'supersedes', None) or (values[1] if kind == 'policy' else None),
                         refs=refs)
            yield row | {'canonical_order': [version, index]}


def _entries(db: sqlite3.Connection, account: str, session: str) -> Iterator[dict[str, object]]:
    operations = list(_operations(db, session))
    by_id = {row['record']: row for row in operations if row['asset']}
    links = {ref: by_id[identifier] for identifier, financial, movement in run_query(db, 'select_integration_fact_events_2', (account,))
             if identifier in by_id for ref in (financial, movement) if ref}
    for identifier, commitment in run_query(db, 'select_integration_reservation_events', (account,)):
        if identifier in by_id:
            links[commitment] = by_id[identifier]
    divergences = []
    for identifier, reason, resolved in run_query(db, 'select_integration_fact_events', (account,)):
        if identifier in by_id:
            source = by_id[identifier]
            divergences.append(_entry('conciliacao', identifier, 'FINANCIAL_DIVERGENCE', source['recorded_at'],
                                      dict(original_reason=reason, current_resolution_link=resolved),
                                      fact=source['occurred_at'], asset=source['asset'], plan=source['plan'],
                                      revision=source['revision'], scenarios=source['scenarios'],
                                      refs=[source['id'], *([resolved] if resolved else [])]))
    yield from operations
    yield from divergences
    integrations = {command: (payload, version) for command, payload, version in run_query(db, 'select_integration_commands', (account,))}
    for row in _financial(db, account):
        command = as_text(row['record']).rsplit('/', 1)[0]
        integration = integrations.get(command)
        if integration and row['nature'] in {'FINANCIAL_AUTHORIZATION', 'AUTHORIZATION_REVISION'}:
            payload = as_object(row['data'])
            payload['financial_version'] = integration[1]
            payload['integrated_input'] = json.loads(integration[0])
            row['data'] = payload
        references = row['references']
        assert isinstance(references, list)
        link = next((links[ref] for ref in (as_text(row['record']).rsplit('/', 1)[0], *references)
                     if ref in links), None)
        if link:
            row.update({key: link[key] for key in ('asset', 'plan', 'revision', 'scenarios')})
            references.append(link['id'])
        yield row
    for sequence, asset, raw in run_query(db, 'select_integration_prices', (account,)):
        values = json.loads(raw)
        proof = values[3]['value']
        yield _entry('precificacao', sequence, 'COSTS_AND_SCENARIOS', proof['recorded_at']['value'],
                     dict(evidence=proof, direction=values[2], instrument=values[4], costs=values[5],
                          ideal=values[6], conservative=values[7], adverse=values[8], parameters=values[9:]),
                     fact=proof['observed_at']['value'], asset=asset)
    geometries = []
    for identifier, asset, plan, revision, scenario, initial, target, source, observed, registered, expires, raw in run_query(db, 'select_integration_geometry', (account, session)):
        message = _decode(raw) if raw else None
        geometries.append(_entry('geometry', identifier, 'GEOMETRY', registered,
                                 dict(reference=initial, objective=target, source=source, valid_until=expires, message=message),
                                 fact=observed, asset=asset, plan=plan, revision=revision, scenarios=[scenario],
                                 corrects=as_object(message).get('corrects') if message else None))
    yield from geometries
    yield from _movement(operations, geometries)
    for identifier, registered, raw in run_query(db, 'select_battle_notes', (session,)):
        note = json.loads(raw)
        yield _entry('operator' if note['nature'] != 'FINANCIAL_BLOCK' else 'strategos',
                     identifier, note['nature'], registered, note, fact=note.get('occurred_at'),
                     available=note.get('available_at'), asset=note.get('asset'), plan=note.get('plan'),
                     revision=note.get('revision'), scenarios=note.get('scenarios', ()),
                     corrects=note.get('corrects'), refs=note.get('references', ()))


def _movement(operations: list[dict[str, object]], geometries: list[dict[str, object]]) -> Iterator[dict[str, object]]:
    """Derive movement at registration, without applying references retroactively."""
    plans: dict[object, tuple[object, dict[object, dict[str, object]], object, object]] = {}
    bases: dict[tuple[object, object, object, object], dict[str, object]] = {}
    observations: dict[object, dict[str, object]] = {}
    for row in sorted(operations + geometries, key=lambda item: _instant(item['recorded_at']) or datetime.min.replace(tzinfo=timezone.utc)):
        registered = row['recorded_at']
        now = _instant(registered)
        plan, asset = row['plan'], row['asset']
        kind, data = row['nature'], row['data']
        if kind in {'PLAN', 'REVISION', 'INVALIDATION'} and plan:
            details = as_object(as_object(data)['data'])
            previous, cases, validity, _ = plans.get(plan, (None, {}, None, None))
            revision = details.get('revision', row['revision'])
            cases = ({as_object(case)['id']: as_object(case) for case in as_list(details['scenarios'])} if 'scenarios' in details else cases)
            plans[plan] = (previous if kind == 'INVALIDATION' else revision, cases,
                           details.get('valid_until', validity),
                           'invalidated' if kind == 'INVALIDATION' else 'active')
        elif kind == 'GEOMETRY':
            scenarios = row['scenarios']
            assert isinstance(scenarios, list)
            bases[asset, plan, row['revision'], scenarios[0]] = row
        elif kind == 'OBSERVATION' and as_object(as_object(data)['observation'])['field'] == 'price':
            observation = as_object(as_object(data)['observation'])
            previous = observations.get(asset)
            previous_at = _instant(previous['occurred_at']) if previous else None
            valid_until = _instant(observation['valid_until'])
            occurred = _instant(row['occurred_at'])
            if ('value' not in observation or valid_until is None or now is None or valid_until <= now
                    or (previous_at and occurred is not None and occurred < previous_at)):
                continue
            observations[asset] = row
        else:
            continue
        for (owner, plan_id, revision, scenario), base in bases.items():
            if asset != owner or (plan and plan != plan_id) or (kind == 'GEOMETRY' and base is not row):
                continue
            current, cases, validity, state = plans.get(plan_id, (None, {}, None, None))
            if current != revision or scenario not in cases:
                continue
            case = cases[scenario]
            point = observations.get(asset)
            prices = [as_object(as_object(point['data'])['observation']) | {'link': point['id']}] if point else []
            base_data = as_object(base['data'])
            initial = base_data['reference']
            target = base_data['objective']
            initial = Decimal(as_text(initial)) if initial is not None else None
            target = Decimal(as_text(target)) if target is not None else None
            forced = None
            if state == 'invalidated' or case.get('state') == 'invalidated':
                forced = 'INVALIDATED'
            elif now is not None and any(
                (parsed := _instant(value)) is not None and parsed <= now
                for value in (validity, base_data['valid_until']) if value
            ):
                forced = 'EXPIRED'
            assert now is not None
            side = case.get('side')
            motion = geometry(as_text(side) if forced is None and side is not None else None, initial, target, prices, now)
            if forced:
                motion['state'] = forced
            refs = [row['id'], base['id']]
            observed_motion = motion['observation']
            if isinstance(observed_motion, dict) and 'link' in observed_motion:
                refs.append(observed_motion['link'])
            yield _entry('derivado', f"{base['record']}@{row['id']}", 'GEOMETRY_PROGRESS', None,
                         {key: str(value) if isinstance(value, Decimal) else value for key, value in motion.items()},
                         asset=asset, plan=plan_id, revision=revision, scenarios=[scenario], refs=refs) | {
                             'context_at': registered}


def _note_assets(row: dict[str, object], asset: str) -> bool:
    assets = as_object(row['data']).get('assets', ())
    return isinstance(assets, (list, tuple)) and asset in assets


def query(db: sqlite3.Connection, session: str, *, asset: str | None = None, plan: str | None = None, scenario: str | None = None, nature: str | None = None, selected: object = None,
          day: str | None = None, known_at: str | None = None, zone: timezone | ZoneInfo = timezone.utc, limit: int = 200) -> dict[str, object]:
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError('The limit must be between 1 and 1,000 records.')
    binding = run_query(db, 'select_integration_accounts', (session,)).fetchone()
    if binding is None:
        raise ValueError('Unknown operational session.')
    selected_ids = frozenset(selected) if isinstance(selected, (list, tuple, set, frozenset)) else None
    rows = sorted(_entries(db, binding[0], session), key=chronological_key)
    selected_day = date.fromisoformat(day) if day else None
    cutoff = _instant(known_at)
    excluded = 0
    if cutoff:
        eligible = []
        for row in rows:
            registered = _instant(row['recorded_at'])
            if registered is None or registered >= cutoff or row['origin'] == 'conciliacao':
                excluded += 1
                continue
            available = _instant(row['available_at'])
            if available and available >= cutoff:
                excluded += 1
                continue
            # A committed local record was accessible by its registration instant.
            eligible.append(row)
        rows = eligible
    rows = [row for row in rows
            if (not asset or row['asset'] == asset or (row['origin'] == 'operator'
                                                       and _note_assets(row, asset)))
            and (not plan or row['plan'] == plan)
            and (not scenario or (isinstance(row['scenarios'], list) and scenario in row['scenarios']))
            and (not nature or row['nature'] == nature)
            and (selected_day is None or chronological_key(row)[0].astimezone(zone).date() == selected_day)
            and (selected_ids is None or row['id'] in selected_ids)]
    result = dict(format=FORMAT, session=session, total=len(rows), truncated=len(rows) > limit,
                  registros=rows[-limit:])
    if cutoff:
        result.update(known_at_cutoff=known_at, records_outside_cutoff=excluded)
    return result


def read_context(database: str | Path, session: str, *, asset: str | None = None, plan: str | None = None, scenario: str | None = None, nature: str | None = None,
                 selected: object = None, day: str | None = None, known_at: str | None = None, zone: timezone | ZoneInfo = timezone.utc, limit: int = 100) -> dict[str, object]:
    """Open a scoped context extract without creating or modifying any table."""
    if not any((asset, plan, nature, selected)):
        raise ValueError('A consulta externa exige asset, plan, nature ou registros selecionados.')
    db = sqlite3.connect(Path(database).resolve().as_uri() + '?mode=ro', uri=True)
    try:
        run_query(db, 'pragma_query_only_on')
        run_query(db, 'begin')
        return query(db, session, asset=asset, plan=plan, scenario=scenario, nature=nature,
                     selected=selected, day=day, known_at=known_at, zone=zone, limit=limit)
    finally:
        db.close()


def append_note(db: sqlite3.Connection, session: str, identifier: str, registered: str, nature: str, text: str, *, reference: str | None = None, corrects: str | None = None,
                fact: str | None = None, available: str | None = None, evidence: dict[str, object] | None = None, assets: tuple[str, ...] = ()) -> str:
    if nature not in (*NOTE_TYPES, 'FINANCIAL_BLOCK') or not text.strip():
        raise ValueError('Select the nature and write the observation.')
    fact_time, available_time, registration = map(_instant, (fact, available, registered))
    known = [value for value in (fact_time, available_time, registration) if value is not None]
    if known != sorted(known):
        raise ValueError('Check the order of occurrence, availability, and record.')
    if evidence is not None:
        required = ('identifier', 'origin', 'scope')
        if not all(isinstance(evidence.get(key), str) and as_text(evidence[key]).strip() for key in required):
            raise ValueError('Identify the evidence, its origin, and its scope.')
        digest = evidence.get('sha256')
        if digest is not None and (not isinstance(digest, str) or len(digest) != 64 or any(char not in '0123456789abcdef' for char in digest)):
            raise ValueError('Provide a 64-character hexadecimal SHA-256.')
        _instant(evidence.get('informed_at'))
    rows = as_list(query(db, session, selected=[ref for ref in (reference, corrects) if ref])['records'])
    refs = {as_object(row)['id']: as_object(row) for row in rows}
    parent = refs.get(corrects)
    if (reference and reference not in refs) or (corrects and (not parent or parent['origin'] != 'operator'
                                                               or parent['nature'] != nature)):
        raise ValueError('The related record or note to correct does not belong to this context.')
    if parent and reference and any(parent[key] != refs[reference][key] for key in ('asset', 'plan', 'revision')):
        raise ValueError('A correction must keep the original note scope.')
    if nature == 'Documented opportunity' and not (reference or evidence or parent):
        raise ValueError('Link the opportunity to a record or documentary evidence.')
    owner: dict[str, object] = parent or refs.get(reference) or {}
    if parent:
        parent_assets = as_object(parent['data']).get('assets', ())
        assert isinstance(parent_assets, (tuple, list))
        assets = tuple(as_text(item) for item in parent_assets)
    if (not isinstance(assets, (tuple, list)) or len(assets) > 6
            or any(not isinstance(asset, str) or not asset.strip() for asset in assets)):
        raise ValueError('Select valid assets for the note.')
    body: dict[str, object] = dict(nature=nature, text=text.strip(), references=[reference] if reference else [],
                corrects=corrects, occurred_at=fact, available_at=available, evidence=evidence,
                **{key: owner[key] for key in ('asset', 'plan', 'revision', 'scenarios') if key in owner})
    if nature == 'Documented opportunity':
        body['realized_result'] = None
    if assets:
        body['assets'] = sorted(set(assets))
    raw = json.dumps(body, sort_keys=True, ensure_ascii=False)
    existing = run_query(db, 'select_battle_notes_2', (session, identifier)).fetchone()
    if existing:
        if existing[0] != raw:
            raise ValueError('A different record already exists with that identifier.')
        return identifier
    run_query(db, 'insert_battle_notes', (session, identifier, registered, raw))
    return identifier
