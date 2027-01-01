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


NOTE_TYPES = ('Observação humana', 'Interpretação', 'Decisão', 'Execução',
              'Resultado financeiro', 'Disciplina', 'VIESES', 'Não participação',
              'Oportunidade documentada', 'Divergência', 'Preço contestado')
FORMAT = 'strategos/rastro-consulta/1'


def install(db):
    db.execute('''CREATE TABLE battle_notes (
        session TEXT NOT NULL REFERENCES sessions(id), id TEXT NOT NULL,
        registered TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY(session,id)
    )''')
    for operation in ('UPDATE', 'DELETE'):
        db.execute(f"""CREATE TRIGGER battle_notes_no_{operation.lower()}
            BEFORE {operation} ON battle_notes
            BEGIN SELECT RAISE(ABORT, 'Registro histórico imutável'); END""")


def _instant(value):
    if value is None:
        return None
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError('Informe data e hora com fuso.')
    return parsed


def chronological_key(row):
    fallback = datetime.max.replace(tzinfo=timezone.utc)
    return (_instant(row['acontecimento_em'] or row['registro_em'] or row.get('contexto_em')) or fallback,
            _instant(row['registro_em']) or fallback, row.get('origem', ''),
            row.get('ordem_canonica', ()), row['id'])


def _entry(origin, identifier, nature, registered, data, *, fact=None, available=None,
           asset=None, plan=None, revision=None, scenarios=(), corrects=None, refs=()):
    return dict(id=f'{origin}:{identifier}', origem=origin, registro=identifier,
                natureza=nature, ativo=asset, plano=plan, revisao=revision,
                cenarios=list(scenarios), acontecimento_em=fact, disponivel_em=available,
                registro_em=registered, corrige=corrects, referencias=list(dict.fromkeys(refs)),
                dados=data)


def _operations(db, session):
    scopes = {}
    plans = {}
    evidence = dict(db.execute('SELECT id,description FROM evidence WHERE session=?', (session,)))
    for raw, registered, batch, position in db.execute(
            'SELECT m.original,b.applied_at,m.batch,m.position FROM messages m JOIN batches b ON b.id=m.batch '
            'WHERE m.session=? ORDER BY m.batch,m.position', (session,)):
        message = _decode(raw)
        digest = sha256(raw.encode('utf-8')).hexdigest()
        data = message['dados']
        identifier, kind = message['id'], message['tipo']
        refs = [value for source in (message, data) for key, value in source.items()
                if key in {'ordem_id', 'posicao_id', 'intencao_id', 'execucao_id',
                           'plano_id', 'movimento_id'} and value != identifier]
        refs.extend(data.get('observacao_ids', []))
        inherited = next((scopes[ref] for ref in refs if ref in scopes and scopes[ref][0]), (None,) * 4)
        plan = message.get('plano_id') or inherited[1]
        asset = data.get('ativo') or plans.get(plan) or inherited[0]
        revision = data.get('revisao') or message.get('revisao_base') or inherited[2]
        if kind in {'REVISAO', 'INVALIDACAO'}:
            revision = message['revisao_base'] + 1
        scenarios = [row['id'] for row in data.get('cenarios', [])]
        if 'cenario_id' in data:
            scenarios = [data['cenario_id']]
        scenarios = scenarios or inherited[3] or []
        scopes[identifier] = asset, plan, revision, scenarios
        if plan and asset:
            plans[plan] = asset
        if kind == 'OBSERVACAO':
            for index, item in enumerate(data['itens'], 1):
                row = _entry('operacional', f'{identifier}/{index}', kind, registered,
                             dict(mensagem=identifier, schema=message['schema'], origem=message['origem'],
                                  criado_em=message['criado_em'], observacao=item,
                                  evidencia=evidence.get(item.get('evidencia_id'))),
                             fact=item['observado_em'], asset=item['ativo'], corrects=message.get('corrige'))
                yield row | {'sha256_original': digest, 'ordem_canonica': [batch, position, index]}
        else:
            row = _entry('operacional', identifier, kind, registered, message,
                         fact=data.get('horario') or data.get('observado_em'), asset=asset, plan=plan,
                         revision=revision, scenarios=scenarios, corrects=message.get('corrige'), refs=refs)
            yield row | {'sha256_original': digest, 'ordem_canonica': [batch, position]}


def _financial(db, account):
    FinancialStore._bind(db, lambda: datetime.now(timezone.utc))._read(account)
    assets = {}
    financial_session = None
    names = dict(open='ABERTURA_FINANCEIRA', close='ENCERRAMENTO_FINANCEIRO',
                 observation='OBSERVACAO_FINANCEIRA', reserve='AUTORIZACAO_FINANCEIRA',
                 amend='REVISAO_AUTORIZACAO', fact='FATO_FINANCEIRO',
                 external='FATO_FINANCEIRO_EXTERNO', journal='CONCILIACAO_FINANCEIRA',
                 policy='POLITICA_FINANCEIRA')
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
                         dict(selo=seal, sessao_financeira=financial_session, registro=json.loads(_dump(value)),
                              contexto=json.loads(_dump(values[1:])) if kind in {'reserve', 'amend', 'external'} else None),
                         fact=fact.isoformat() if fact else None,
                         available=available.isoformat() if available else None, asset=asset,
                         corrects=getattr(value, 'supersedes', None) or (values[1] if kind == 'policy' else None),
                         refs=refs)
            yield row | {'ordem_canonica': [version, index]}


def _entries(db, account, session):
    operations = list(_operations(db, session))
    by_id = {row['registro']: row for row in operations if row['ativo']}
    links = {ref: by_id[identifier] for identifier, financial, movement in db.execute(
        'SELECT id,financial_fact,movement FROM integration_facts WHERE account=?', (account,))
             if identifier in by_id for ref in (financial, movement) if ref}
    for identifier, commitment in db.execute(
            'SELECT intent,commitment FROM integration_reservations WHERE account=?', (account,)):
        if identifier in by_id:
            links[commitment] = by_id[identifier]
    divergences = []
    for identifier, reason, resolved in db.execute(
            'SELECT id,reason,resolved_by FROM integration_facts WHERE account=? AND reason IS NOT NULL', (account,)):
        if identifier in by_id:
            source = by_id[identifier]
            divergences.append(_entry('conciliacao', identifier, 'DIVERGENCIA_FINANCEIRA', source['registro_em'],
                                      dict(motivo_original=reason, vinculo_de_resolucao_atual=resolved),
                                      fact=source['acontecimento_em'], asset=source['ativo'], plan=source['plano'],
                                      revision=source['revisao'], scenarios=source['cenarios'],
                                      refs=[source['id'], *([resolved] if resolved else [])]))
    yield from operations
    yield from divergences
    integrations = {command: (payload, version) for command, payload, version in db.execute(
        'SELECT command,body,version FROM integration_commands WHERE account=?', (account,))}
    for row in _financial(db, account):
        command = row['registro'].rsplit('/', 1)[0]
        integration = integrations.get(command)
        if integration and row['natureza'] in {'AUTORIZACAO_FINANCEIRA', 'REVISAO_AUTORIZACAO'}:
            row['dados']['versao_financeira'] = integration[1]
            row['dados']['entrada_integrada'] = json.loads(integration[0])
        link = next((links[ref] for ref in (row['registro'].rsplit('/', 1)[0], *row['referencias'])
                     if ref in links), None)
        if link:
            row.update({key: link[key] for key in ('ativo', 'plano', 'revisao', 'cenarios')})
            row['referencias'].append(link['id'])
        yield row
    for sequence, asset, raw in db.execute(
            'SELECT seq,asset,body FROM integration_prices WHERE account=?', (account,)):
        values = json.loads(raw)
        proof = values[3]['value']
        yield _entry('precificacao', sequence, 'CUSTOS_E_CENARIOS', proof['recorded_at']['value'],
                     dict(evidencia=proof, direcao=values[2], instrumento=values[4], custos=values[5],
                          ideal=values[6], conservador=values[7], adverso=values[8], parametros=values[9:]),
                     fact=proof['observed_at']['value'], asset=asset)
    geometries = []
    for identifier, asset, plan, revision, scenario, initial, target, source, observed, registered, expires, raw in db.execute(
            'SELECT g.id,g.asset,g.plan,g.revision,g.scenario,g.reference,g.target,g.source,g.observed,'
            'g.recorded,g.expires,w.raw FROM integration_geometry g LEFT JOIN integration_geometry_wire w '
            'ON w.account=g.account AND w.session=g.session AND w.id=g.id WHERE g.account=? AND g.session=?',
            (account, session)):
        message = _decode(raw) if raw else None
        geometries.append(_entry('geometria', identifier, 'GEOMETRIA', registered,
                                 dict(referencia=initial, objetivo=target, fonte=source, validade=expires, mensagem=message),
                                 fact=observed, asset=asset, plan=plan, revision=revision, scenarios=[scenario],
                                 corrects=message.get('corrige') if message else None))
    yield from geometries
    yield from _movement(operations, geometries)
    for identifier, registered, raw in db.execute(
            'SELECT id,registered,body FROM battle_notes WHERE session=?', (session,)):
        note = json.loads(raw)
        yield _entry('operador' if note['natureza'] != 'BLOQUEIO_FINANCEIRO' else 'strategos',
                     identifier, note['natureza'], registered, note, fact=note.get('acontecimento_em'),
                     available=note.get('disponivel_em'), asset=note.get('ativo'), plan=note.get('plano'),
                     revision=note.get('revisao'), scenarios=note.get('cenarios', ()),
                     corrects=note.get('corrige'), refs=note.get('referencias', ()))


def _movement(operations, geometries):
    """Derive movement at registration, without applying references retroactively."""
    plans, bases, observations = {}, {}, {}
    for row in sorted(operations + geometries, key=lambda item: _instant(item['registro_em'])):
        registered = row['registro_em']
        now = _instant(registered)
        plan, asset = row['plano'], row['ativo']
        kind, data = row['natureza'], row['dados']
        if kind in {'PLANO', 'REVISAO', 'INVALIDACAO'} and plan:
            details = data['dados']
            previous, cases, validity, _ = plans.get(plan, (None, {}, None, None))
            revision = details.get('revisao', row['revisao'])
            cases = ({case['id']: case for case in details['cenarios']} if 'cenarios' in details else cases)
            plans[plan] = (previous if kind == 'INVALIDACAO' else revision, cases,
                           details.get('validade', validity),
                           'invalidado' if kind == 'INVALIDACAO' else 'vigente')
        elif kind == 'GEOMETRIA':
            bases[asset, plan, row['revisao'], row['cenarios'][0]] = row
        elif kind == 'OBSERVACAO' and data['observacao']['campo'] == 'preco':
            observation = data['observacao']
            previous = observations.get(asset)
            previous_at = _instant(previous['acontecimento_em']) if previous else None
            if ('valor' not in observation or _instant(observation['validade']) <= now
                    or (previous_at and _instant(row['acontecimento_em']) < previous_at)):
                continue
            observations[asset] = row
        else:
            continue
        for (owner, plan_id, revision, scenario), base in bases.items():
            if asset != owner or (plan and plan != plan_id) or (kind == 'GEOMETRIA' and base is not row):
                continue
            current, cases, validity, state = plans.get(plan_id, (None, {}, None, None))
            if current != revision or scenario not in cases:
                continue
            case = cases[scenario]
            point = observations.get(asset)
            prices = [point['dados']['observacao'] | {'vinculo': point['id']}] if point else []
            initial = base['dados']['referencia']
            target = base['dados']['objetivo']
            initial = Decimal(initial) if initial is not None else None
            target = Decimal(target) if target is not None else None
            forced = None
            if state == 'invalidado' or case.get('estado') == 'invalidado':
                forced = 'INVALIDADO'
            elif any(_instant(value) <= now for value in (validity, base['dados']['validade']) if value):
                forced = 'VENCIDO'
            motion = geometry(case.get('lado') if forced is None else None, initial, target, prices, now)
            if forced:
                motion['state'] = forced
            refs = [row['id'], base['id']]
            if motion['observation'] and 'vinculo' in motion['observation']:
                refs.append(motion['observation']['vinculo'])
            yield _entry('derivado', f"{base['registro']}@{row['id']}", 'EVOLUCAO_GEOMETRICA', None,
                         {key: str(value) if isinstance(value, Decimal) else value for key, value in motion.items()},
                         asset=asset, plan=plan_id, revision=revision, scenarios=[scenario], refs=refs) | {
                             'contexto_em': registered}


def query(db, session, *, asset=None, plan=None, scenario=None, nature=None, selected=None,
          day=None, known_at=None, zone=timezone.utc, limit=200):
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError('O limite deve estar entre 1 e 1.000 registros.')
    binding = db.execute('SELECT account FROM integration_accounts WHERE session=?', (session,)).fetchone()
    if binding is None:
        raise ValueError('Sessão operacional desconhecida.')
    selected = frozenset(selected) if selected is not None else None
    rows = sorted(_entries(db, binding[0], session), key=chronological_key)
    day = date.fromisoformat(day) if day else None
    cutoff = _instant(known_at)
    excluded = 0
    if cutoff:
        eligible = []
        for row in rows:
            registered = _instant(row['registro_em'])
            if registered is None or registered >= cutoff or row['origem'] == 'conciliacao':
                excluded += 1
                continue
            available = _instant(row['disponivel_em'])
            if available and available >= cutoff:
                excluded += 1
                continue
            # A committed local record was accessible by its registration instant.
            eligible.append(row)
        rows = eligible
    rows = [row for row in rows
            if (not asset or row['ativo'] == asset or (row['origem'] == 'operador'
                                                       and asset in row['dados'].get('ativos', ())))
            and (not plan or row['plano'] == plan)
            and (not scenario or scenario in row['cenarios'])
            and (not nature or row['natureza'] == nature)
            and (day is None or chronological_key(row)[0].astimezone(zone).date() == day)
            and (selected is None or row['id'] in selected)]
    result = dict(formato=FORMAT, sessao=session, total=len(rows), truncado=len(rows) > limit,
                  registros=rows[-limit:])
    if cutoff:
        result.update(corte_conhecimento_em=known_at, registros_fora_do_corte=excluded)
    return result


def read_context(database, session, *, asset=None, plan=None, scenario=None, nature=None,
                 selected=None, day=None, known_at=None, zone=timezone.utc, limit=100):
    """Open a scoped context extract without creating or modifying any table."""
    if not any((asset, plan, nature, selected)):
        raise ValueError('A consulta externa exige ativo, plano, natureza ou registros selecionados.')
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
    if nature not in (*NOTE_TYPES, 'BLOQUEIO_FINANCEIRO') or not text.strip():
        raise ValueError('Selecione a natureza e escreva a observação.')
    fact_time, available_time, registration = map(_instant, (fact, available, registered))
    known = [value for value in (fact_time, available_time, registration) if value is not None]
    if known != sorted(known):
        raise ValueError('Confira a ordem entre acontecimento, disponibilidade e registro.')
    if evidence is not None:
        required = ('identificador', 'origem', 'escopo')
        if not all(isinstance(evidence.get(key), str) and evidence[key].strip() for key in required):
            raise ValueError('Identifique a evidência, sua origem e seu escopo.')
        digest = evidence.get('sha256')
        if digest is not None and (len(digest) != 64 or any(char not in '0123456789abcdef' for char in digest)):
            raise ValueError('Informe um SHA-256 hexadecimal de 64 caracteres.')
        _instant(evidence.get('informacao_em'))
    rows = query(db, session, selected=[ref for ref in (reference, corrects) if ref])['registros']
    refs = {row['id']: row for row in rows}
    parent = refs.get(corrects)
    if (reference and reference not in refs) or (corrects and (not parent or parent['origem'] != 'operador'
                                                               or parent['natureza'] != nature)):
        raise ValueError('O registro relacionado ou a anotação a corrigir não pertence a este contexto.')
    if parent and reference and any(parent[key] != refs[reference][key] for key in ('ativo', 'plano', 'revisao')):
        raise ValueError('A correção deve manter o escopo da anotação original.')
    if nature == 'Oportunidade documentada' and not (reference or evidence or parent):
        raise ValueError('Vincule a oportunidade a um registro ou a uma evidência documental.')
    owner = parent or refs.get(reference) or {}
    if parent:
        assets = parent['dados'].get('ativos', ())
    if (not isinstance(assets, (tuple, list)) or len(assets) > 6
            or any(not isinstance(asset, str) or not asset.strip() for asset in assets)):
        raise ValueError('Selecione ativos válidos para a anotação.')
    body = dict(natureza=nature, texto=text.strip(), referencias=[reference] if reference else [],
                corrige=corrects, acontecimento_em=fact, disponivel_em=available, evidencia=evidence,
                **{key: owner[key] for key in ('ativo', 'plano', 'revisao', 'cenarios') if key in owner})
    if nature == 'Oportunidade documentada':
        body['resultado_realizado'] = None
    if assets:
        body['ativos'] = sorted(set(assets))
    raw = json.dumps(body, sort_keys=True, ensure_ascii=False)
    existing = db.execute('SELECT body FROM battle_notes WHERE session=? AND id=?',
                          (session, identifier)).fetchone()
    if existing:
        if existing[0] != raw:
            raise ValueError('Já existe um registro diferente com esse identificador.')
        return identifier
    db.execute('INSERT INTO battle_notes VALUES (?,?,?,?)', (session, identifier, registered, raw))
    return identifier
