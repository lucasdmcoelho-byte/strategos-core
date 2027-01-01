"""Read-only reconstruction from canonical records, plus append-only operator notes."""

from datetime import date, datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from .communication import _decode
from .geometry_protocol import geometry
from .treasury_store import FinancialStore, _dump, _read_wire


NOTE_TYPES = ('Human observation', 'Interpretation', 'Decision', 'Execution',
              'Financial result', 'Discipline', 'BIASES', 'Non-participation',
              'Documented opportunity', 'Divergence', 'Disputed price')
FORMAT = 'strategos/trail-query/1'


def install(db):
    db.execute('''CREATE TABLE battle_notes (
        session TEXT NOT NULL REFERENCES sessions(id), id TEXT NOT NULL,
        registered TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY(session,id)
    )''')
    for operation in ('UPDATE', 'DELETE'):
        db.execute(f"""CREATE TRIGGER battle_notes_no_{operation.lower()}
            BEFORE {operation} ON battle_notes
            BEGIN SELECT RAISE(ABORT, 'Historical record is immutable'); END""")


def _instant(value):
    if value is None:
        return None
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError('Provide a date and time with a timezone.')
    return parsed


def chronological_key(row):
    fallback = datetime.max.replace(tzinfo=timezone.utc)
    return (_instant(row['occurred_at'] or row['recorded_at'] or row.get('context_at')) or fallback,
            _instant(row['recorded_at']) or fallback, row.get('origin', ''),
            row.get('canonical_order', ()), row['id'])


def _entry(origin, identifier, nature, registered, data, *, fact=None, available=None,
           asset=None, plan=None, revision=None, scenarios=(), corrects=None, refs=()):
    return dict(id=f'{origin}:{identifier}', origin=origin, record=identifier,
                nature=nature, asset=asset, plan=plan, revision=revision,
                scenarios=list(scenarios), occurred_at=fact, available_at=available,
                recorded_at=registered, corrects=corrects, references=list(dict.fromkeys(refs)),
                data=data)


def _operations(db, session):
    scopes = {}
    plans = {}
    evidence = dict(db.execute('SELECT id,description FROM evidence WHERE session=?', (session,)))
    for raw, registered, batch, position in db.execute(
            'SELECT m.original,b.applied_at,m.batch,m.position FROM messages m JOIN batches b ON b.id=m.batch '
            'WHERE m.session=? ORDER BY m.batch,m.position', (session,)):
        message = _decode(raw)
        digest = sha256(raw.encode('utf-8')).hexdigest()
        data = message['data']
        identifier, kind = message['id'], message['type']
        refs = [value for source in (message, data) for key, value in source.items()
                if key in {'order_id', 'position_id', 'intent_id', 'execucao_id',
                           'plan_id', 'movimento_id'} and value != identifier]
        refs.extend(data.get('observation_ids', []))
        inherited = next((scopes[ref] for ref in refs if ref in scopes and scopes[ref][0]), (None,) * 4)
        plan = message.get('plan_id') or inherited[1]
        asset = data.get('asset') or plans.get(plan) or inherited[0]
        revision = data.get('revision') or message.get('base_revision') or inherited[2]
        if kind in {'REVISION', 'INVALIDATION'}:
            revision = message['base_revision'] + 1
        scenarios = [row['id'] for row in data.get('scenarios', [])]
        if 'scenario_id' in data:
            scenarios = [data['scenario_id']]
        scenarios = scenarios or inherited[3] or []
        scopes[identifier] = asset, plan, revision, scenarios
        if plan and asset:
            plans[plan] = asset
        if kind == 'OBSERVATION':
            for index, item in enumerate(data['items'], 1):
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


def _financial(db, account):
    FinancialStore._bind(db, lambda: datetime.now(timezone.utc))._read(account)
    assets = {}
    financial_session = None
    names = dict(open='FINANCIAL_OPEN', close='FINANCIAL_CLOSE',
                 observation='FINANCIAL_OBSERVATION', reserve='FINANCIAL_AUTHORIZATION',
                 amend='AUTHORIZATION_REVISION', fact='FINANCIAL_FACT',
                 external='EXTERNAL_FINANCIAL_FACT', journal='FINANCIAL_RECONCILIATION',
                 policy='FINANCIAL_POLICY', blocked='FINANCIAL_BLOCK')
    for command, kind, raw, registered, seal, version in db.execute(
            'SELECT command_id,kind,body,applied_at,digest,version FROM events WHERE account=? ORDER BY version', (account,)):
        values = _read_wire(json.loads(raw))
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


def _entries(db, account, session):
    operations = list(_operations(db, session))
    by_id = {row['record']: row for row in operations if row['asset']}
    links = {ref: by_id[identifier] for identifier, financial, movement in db.execute(
        '''SELECT id,financial_fact,movement FROM integration_fact_events e WHERE account=?
           AND seq=(SELECT MAX(seq) FROM integration_fact_events x WHERE x.account=e.account AND x.id=e.id)''',
        (account,))
             if identifier in by_id for ref in (financial, movement) if ref}
    for identifier, commitment in db.execute(
            '''SELECT intent,commitment FROM integration_reservation_events e WHERE account=?
               AND seq=(SELECT MAX(seq) FROM integration_reservation_events x
                        WHERE x.account=e.account AND x.commitment=e.commitment)''', (account,)):
        if identifier in by_id:
            links[commitment] = by_id[identifier]
    divergences = []
    for identifier, reason, resolved in db.execute(
            '''SELECT id,reason,resolved_by FROM integration_fact_events e WHERE account=? AND reason IS NOT NULL
               AND seq=(SELECT MAX(seq) FROM integration_fact_events x WHERE x.account=e.account AND x.id=e.id)''',
            (account,)):
        if identifier in by_id:
            source = by_id[identifier]
            divergences.append(_entry('conciliacao', identifier, 'FINANCIAL_DIVERGENCE', source['recorded_at'],
                                      dict(original_reason=reason, current_resolution_link=resolved),
                                      fact=source['occurred_at'], asset=source['asset'], plan=source['plan'],
                                      revision=source['revision'], scenarios=source['scenarios'],
                                      refs=[source['id'], *([resolved] if resolved else [])]))
    yield from operations
    yield from divergences
    integrations = {command: (payload, version) for command, payload, version in db.execute(
        'SELECT command,body,version FROM integration_commands WHERE account=?', (account,))}
    for row in _financial(db, account):
        command = row['record'].rsplit('/', 1)[0]
        integration = integrations.get(command)
        if integration and row['nature'] in {'FINANCIAL_AUTHORIZATION', 'AUTHORIZATION_REVISION'}:
            row['data']['financial_version'] = integration[1]
            row['data']['integrated_input'] = json.loads(integration[0])
        link = next((links[ref] for ref in (row['record'].rsplit('/', 1)[0], *row['references'])
                     if ref in links), None)
        if link:
            row.update({key: link[key] for key in ('asset', 'plan', 'revision', 'scenarios')})
            row['references'].append(link['id'])
        yield row
    for sequence, asset, raw in db.execute(
            'SELECT seq,asset,body FROM integration_prices WHERE account=?', (account,)):
        values = json.loads(raw)
        proof = values[3]['value']
        yield _entry('precificacao', sequence, 'COSTS_AND_SCENARIOS', proof['recorded_at']['value'],
                     dict(evidence=proof, direction=values[2], instrument=values[4], costs=values[5],
                          ideal=values[6], conservative=values[7], adverse=values[8], parameters=values[9:]),
                     fact=proof['observed_at']['value'], asset=asset)
    geometries = []
    for identifier, asset, plan, revision, scenario, initial, target, source, observed, registered, expires, raw in db.execute(
            'SELECT g.id,g.asset,g.plan,g.revision,g.scenario,g.reference,g.target,g.source,g.observed,'
            'g.recorded,g.expires,w.raw FROM integration_geometry g LEFT JOIN integration_geometry_wire w '
            'ON w.account=g.account AND w.session=g.session AND w.id=g.id WHERE g.account=? AND g.session=?',
            (account, session)):
        message = _decode(raw) if raw else None
        geometries.append(_entry('geometry', identifier, 'GEOMETRY', registered,
                                 dict(reference=initial, objective=target, source=source, valid_until=expires, message=message),
                                 fact=observed, asset=asset, plan=plan, revision=revision, scenarios=[scenario],
                                 corrects=message.get('corrects') if message else None))
    yield from geometries
    yield from _movement(operations, geometries)
    for identifier, registered, raw in db.execute(
            'SELECT id,registered,body FROM battle_notes WHERE session=?', (session,)):
        note = json.loads(raw)
        yield _entry('operator' if note['nature'] != 'FINANCIAL_BLOCK' else 'strategos',
                     identifier, note['nature'], registered, note, fact=note.get('occurred_at'),
                     available=note.get('available_at'), asset=note.get('asset'), plan=note.get('plan'),
                     revision=note.get('revision'), scenarios=note.get('scenarios', ()),
                     corrects=note.get('corrects'), refs=note.get('references', ()))


def _movement(operations, geometries):
    """Derive movement at registration, without applying references retroactively."""
    plans, bases, observations = {}, {}, {}
    for row in sorted(operations + geometries, key=lambda item: _instant(item['recorded_at'])):
        registered = row['recorded_at']
        now = _instant(registered)
        plan, asset = row['plan'], row['asset']
        kind, data = row['nature'], row['data']
        if kind in {'PLAN', 'REVISION', 'INVALIDATION'} and plan:
            details = data['data']
            previous, cases, validity, _ = plans.get(plan, (None, {}, None, None))
            revision = details.get('revision', row['revision'])
            cases = ({case['id']: case for case in details['scenarios']} if 'scenarios' in details else cases)
            plans[plan] = (previous if kind == 'INVALIDATION' else revision, cases,
                           details.get('valid_until', validity),
                           'invalidated' if kind == 'INVALIDATION' else 'active')
        elif kind == 'GEOMETRY':
            bases[asset, plan, row['revision'], row['scenarios'][0]] = row
        elif kind == 'OBSERVATION' and data['observation']['field'] == 'price':
            observation = data['observation']
            previous = observations.get(asset)
            previous_at = _instant(previous['occurred_at']) if previous else None
            if ('value' not in observation or _instant(observation['valid_until']) <= now
                    or (previous_at and _instant(row['occurred_at']) < previous_at)):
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
            prices = [point['data']['observation'] | {'link': point['id']}] if point else []
            initial = base['data']['reference']
            target = base['data']['objective']
            initial = Decimal(initial) if initial is not None else None
            target = Decimal(target) if target is not None else None
            forced = None
            if state == 'invalidated' or case.get('state') == 'invalidated':
                forced = 'INVALIDATED'
            elif any(_instant(value) <= now for value in (validity, base['data']['valid_until']) if value):
                forced = 'EXPIRED'
            motion = geometry(case.get('side') if forced is None else None, initial, target, prices, now)
            if forced:
                motion['state'] = forced
            refs = [row['id'], base['id']]
            if motion['observation'] and 'link' in motion['observation']:
                refs.append(motion['observation']['link'])
            yield _entry('derivado', f"{base['record']}@{row['id']}", 'GEOMETRY_PROGRESS', None,
                         {key: str(value) if isinstance(value, Decimal) else value for key, value in motion.items()},
                         asset=asset, plan=plan_id, revision=revision, scenarios=[scenario], refs=refs) | {
                             'context_at': registered}


def query(db, session, *, asset=None, plan=None, scenario=None, nature=None, selected=None,
          day=None, known_at=None, zone=timezone.utc, limit=200):
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError('The limit must be between 1 and 1,000 records.')
    binding = db.execute('SELECT account FROM integration_accounts WHERE session=?', (session,)).fetchone()
    if binding is None:
        raise ValueError('Unknown operational session.')
    selected = frozenset(selected) if selected is not None else None
    rows = sorted(_entries(db, binding[0], session), key=chronological_key)
    day = date.fromisoformat(day) if day else None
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
                                                       and asset in row['data'].get('assets', ())))
            and (not plan or row['plan'] == plan)
            and (not scenario or scenario in row['scenarios'])
            and (not nature or row['nature'] == nature)
            and (day is None or chronological_key(row)[0].astimezone(zone).date() == day)
            and (selected is None or row['id'] in selected)]
    result = dict(format=FORMAT, session=session, total=len(rows), truncated=len(rows) > limit,
                  registros=rows[-limit:])
    if cutoff:
        result.update(known_at_cutoff=known_at, records_outside_cutoff=excluded)
    return result


def read_context(database, session, *, asset=None, plan=None, scenario=None, nature=None,
                 selected=None, day=None, known_at=None, zone=timezone.utc, limit=100):
    """Open a scoped context extract without creating or modifying any table."""
    if not any((asset, plan, nature, selected)):
        raise ValueError('A consulta externa exige asset, plan, nature ou registros selecionados.')
    db = sqlite3.connect(Path(database).resolve().as_uri() + '?mode=ro', uri=True)
    try:
        db.execute('PRAGMA query_only = ON')
        db.execute('BEGIN')
        return query(db, session, asset=asset, plan=plan, scenario=scenario, nature=nature,
                     selected=selected, day=day, known_at=known_at, zone=zone, limit=limit)
    finally:
        db.close()


def append_note(db, session, identifier, registered, nature, text, *, reference=None, corrects=None,
                fact=None, available=None, evidence=None, assets=()):
    if nature not in (*NOTE_TYPES, 'FINANCIAL_BLOCK') or not text.strip():
        raise ValueError('Select the nature and write the observation.')
    fact_time, available_time, registration = map(_instant, (fact, available, registered))
    known = [value for value in (fact_time, available_time, registration) if value is not None]
    if known != sorted(known):
        raise ValueError('Check the order of occurrence, availability, and record.')
    if evidence is not None:
        required = ('identifier', 'origin', 'scope')
        if not all(isinstance(evidence.get(key), str) and evidence[key].strip() for key in required):
            raise ValueError('Identify the evidence, its origin, and its scope.')
        digest = evidence.get('sha256')
        if digest is not None and (len(digest) != 64 or any(char not in '0123456789abcdef' for char in digest)):
            raise ValueError('Provide a 64-character hexadecimal SHA-256.')
        _instant(evidence.get('informed_at'))
    rows = query(db, session, selected=[ref for ref in (reference, corrects) if ref])['records']
    refs = {row['id']: row for row in rows}
    parent = refs.get(corrects)
    if (reference and reference not in refs) or (corrects and (not parent or parent['origin'] != 'operator'
                                                               or parent['nature'] != nature)):
        raise ValueError('The related record or note to correct does not belong to this context.')
    if parent and reference and any(parent[key] != refs[reference][key] for key in ('asset', 'plan', 'revision')):
        raise ValueError('A correction must keep the original note scope.')
    if nature == 'Documented opportunity' and not (reference or evidence or parent):
        raise ValueError('Link the opportunity to a record or documentary evidence.')
    owner = parent or refs.get(reference) or {}
    if parent:
        assets = parent['data'].get('assets', ())
    if (not isinstance(assets, (tuple, list)) or len(assets) > 6
            or any(not isinstance(asset, str) or not asset.strip() for asset in assets)):
        raise ValueError('Select valid assets for the note.')
    body = dict(nature=nature, text=text.strip(), references=[reference] if reference else [],
                corrects=corrects, occurred_at=fact, available_at=available, evidence=evidence,
                **{key: owner[key] for key in ('asset', 'plan', 'revision', 'scenarios') if key in owner})
    if nature == 'Documented opportunity':
        body['realized_result'] = None
    if assets:
        body['assets'] = sorted(set(assets))
    raw = json.dumps(body, sort_keys=True, ensure_ascii=False)
    existing = db.execute('SELECT body FROM battle_notes WHERE session=? AND id=?',
                          (session, identifier)).fetchone()
    if existing:
        if existing[0] != raw:
            raise ValueError('A different record already exists with that identifier.')
        return identifier
    db.execute('INSERT INTO battle_notes VALUES (?,?,?,?)', (session, identifier, registered, raw))
    return identifier
