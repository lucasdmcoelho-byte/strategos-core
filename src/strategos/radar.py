"""Local SQLite planning journal. The calculator has no storage dependency."""

from contextlib import closing, contextmanager
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import re
import sqlite3

from .calculation_transfer import synthetic_profile
from .communication import (
    Application, CommunicationError, RADAR_VERSION, Session, _check, _time, _SCHEMA,
)


DEFAULT_DATABASE = Path('dados/strategos.db')
UNIVERSE = tuple('VALE3 B3SA3 HAPV3 MOVI3 BOVA11 SMAL11 ABEV3 WEGE3 CYRE3 ITUB4 BBDC4 '
                 'BBAS3 PRIO3 AXIA3 SBSP3 EMBJ3 RENT3 BPAC11 MGLU3 LREN3 PETR4'.split())
DATABASE_VERSION = 1
_APPLICATION_ID = 0x53545247
_UNCHANGED = object()
_FACTS = {'ORDEM', 'FILL', 'ENCERRAMENTO_PL'}
_DDL = (
    """CREATE TABLE assets (
        symbol TEXT PRIMARY KEY, contextual INTEGER NOT NULL CHECK (contextual IN (0,1)),
        maturity TEXT, active INTEGER NOT NULL CHECK (active IN (0,1))
    )""",
    """CREATE TABLE sessions (
        id TEXT PRIMARY KEY, profile TEXT CHECK (profile IS NULL OR profile = 'F1')
    )""",
    """CREATE TABLE evidence (
        session TEXT NOT NULL REFERENCES sessions(id), id TEXT NOT NULL, description TEXT NOT NULL,
        PRIMARY KEY (session,id)
    )""",
    """CREATE TABLE batches (
        id INTEGER PRIMARY KEY, session TEXT NOT NULL REFERENCES sessions(id),
        applied_at TEXT NOT NULL, UNIQUE (id,session)
    )""",
    """CREATE TABLE messages (
        batch INTEGER NOT NULL, session TEXT NOT NULL, position INTEGER NOT NULL,
        message_id TEXT NOT NULL, original TEXT NOT NULL, calculation TEXT,
        PRIMARY KEY (session,message_id), UNIQUE (batch,position),
        FOREIGN KEY (batch,session) REFERENCES batches(id,session)
    )""",
    "CREATE INDEX batches_by_session ON batches(session,id)",
)


def _check_database(db):
    version = db.execute('PRAGMA user_version').fetchone()[0]
    if version != DATABASE_VERSION:
        raise ValueError(f'VERSAO_SQLITE_INCOMPATIVEL: {version}')
    if db.execute('PRAGMA application_id').fetchone()[0] != _APPLICATION_ID:
        raise ValueError('IDENTIDADE_SQLITE_INCOMPATIVEL')
    if db.execute('PRAGMA quick_check').fetchone()[0] != 'ok' or db.execute('PRAGMA foreign_key_check').fetchone():
        raise ValueError('BANCO_INCONSISTENTE')


def _initialize(db):
    with db:
        db.execute('BEGIN IMMEDIATE')
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if version == 0:
            existing = db.execute("SELECT name FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'").fetchone()
            if existing:
                raise ValueError('BANCO_SEM_VERSAO: migração explícita necessária.')
            for statement in _DDL:
                db.execute(statement)
            db.executemany('INSERT INTO assets VALUES (?,0,NULL,1)', ((item,) for item in UNIVERSE))
            db.executemany('INSERT INTO assets VALUES (?,1,NULL,1)', (('WIN',), ('WDO',)))
            db.execute(f'PRAGMA application_id = {_APPLICATION_ID}')
            db.execute(f'PRAGMA user_version = {DATABASE_VERSION}')
        _check_database(db)


def _copy_database(source, destination):
    source = Path(source).resolve(strict=True)
    destination = Path(destination).resolve()
    if source == destination:
        raise ValueError('Origem e destino devem ser arquivos distintos.')
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as origin:
        _check_database(origin)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open('xb'):
            pass
        try:
            with closing(sqlite3.connect(destination)) as copy:
                origin.backup(copy)
                _check_database(copy)
        except BaseException:
            destination.unlink()
            raise
    return destination


def backup_database(source, destination):
    """Create a consistent SQLite copy at a new path."""
    return _copy_database(source, destination)


def restore_database(backup, destination):
    """Validate and restore to a new path, without replacing a live database."""
    return _copy_database(backup, destination)


class Radar:
    """One planning session with atomic commits and replay of original packets."""

    def __init__(self, database=DEFAULT_DATABASE, session_id='radar', *, synthetic_calculator=False):
        _check(session_id, _SCHEMA['$defs']['id'], '$.sessao')
        self.session_id = session_id
        self.database = Path(database)
        if synthetic_calculator and self.database.resolve() == DEFAULT_DATABASE.resolve():
            raise ValueError('Use um banco separado para a calculadora sintética.')
        self.database.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.database)
        try:
            self._db.execute('PRAGMA foreign_keys = ON')
            _initialize(self._db)
            self._check_binding()
            with self._db:
                self._db.execute('BEGIN IMMEDIATE')
                profile = self._db.execute('SELECT profile FROM sessions WHERE id=?', (session_id,)).fetchone()
                if profile is None:
                    profile = ('F1' if synthetic_calculator else None,)
                    self._db.execute('INSERT INTO sessions VALUES (?,?)', (session_id, profile[0]))
                elif synthetic_calculator and profile[0] is None:
                    raise ValueError('O perfil da sessão existente é fixo. Use outra sessão de simulação.')
                if profile[0] and self.database.resolve() == DEFAULT_DATABASE.resolve():
                    raise ValueError('Banco padrão incompatível com perfil de simulação.')
                self._session = self._make_session(synthetic_profile() if profile[0] else None)
                self._last_batch = self._replay()
        except BaseException:
            self._db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        self._db.close()

    def _evidence_ids(self):
        return [row[0] for row in self._db.execute('SELECT id FROM evidence WHERE session=?',
                                                    (self.session_id,))]

    def _make_session(self, calculator):
        return Session(self.session_id, evidence_ids=self._evidence_ids(), calculator=calculator,
                       wire_version=RADAR_VERSION)

    def _replay_confirmations(self, preview):
        if any(item.message['tipo'] in _FACTS for item in preview.items):
            raise ValueError('HISTORICO_OPERACIONAL: reabra usando o aplicativo de operações.')
        return ()

    def _calculation(self, session, message, now):
        if message['tipo'] != 'CALCULO_SOLICITACAO':
            return None
        return session.export_calculation(message['id'], 'recibo-calculo', now=now)['dados']

    def _replay(self):
        last = 0
        batches = self._db.execute('SELECT id,applied_at FROM batches WHERE session=? ORDER BY id',
                                   (self.session_id,))
        for batch, applied_at in batches:
            items = self._db.execute(
                'SELECT message_id,original,calculation FROM messages WHERE batch=? ORDER BY position', (batch,),
            ).fetchall()
            preview = self._session.preview([original for _, original, _ in items], now=applied_at)
            if not preview.valid:
                raise ValueError(f'HISTORICO_INCOMPATIVEL: lote {batch}, {preview.items}')
            applied = self._session.apply(preview, authorized=True, now=applied_at,
                                          confirmed_ids=self._replay_confirmations(preview))
            if not applied.applied:
                raise ValueError(f'HISTORICO_INCOMPATIVEL: lote {batch}.')
            for (message_id, _, calculation), item in zip(items, applied.items):
                stored = json.loads(calculation) if calculation is not None else None
                if (item.status != 'APLICADO' or item.message['id'] != message_id
                        or self._calculation(self._session, item.message, applied_at) != stored):
                    raise ValueError(f'HISTORICO_INCOMPATIVEL: mensagem {message_id}.')
            last = batch
        return last

    def set_asset(self, symbol, *, contextual=None, vencimento=_UNCHANGED, active=None):
        if type(symbol) is not str or not re.fullmatch('[A-Z][A-Z0-9]{0,19}', symbol):
            raise ValueError('Informe um código de ativo em maiúsculas.')
        if vencimento is not _UNCHANGED and vencimento is not None:
            _check(vencimento, _SCHEMA['$defs']['id'], '$.vencimento')
        with self._db:
            self._db.execute('BEGIN IMMEDIATE')
            prior = self._db.execute(
                'SELECT contextual,maturity,active FROM assets WHERE symbol=?', (symbol,),
            ).fetchone() or (0, None, 1)
            values = (prior[0] if contextual is None else int(contextual),
                      prior[1] if vencimento is _UNCHANGED else vencimento,
                      prior[2] if active is None else int(active))
            if not values[0] and values[1] is not None:
                raise ValueError('O vencimento pertence a um instrumento contextual.')
            self._db.execute(
                """INSERT INTO assets VALUES (?,?,?,?) ON CONFLICT(symbol) DO UPDATE SET
                   contextual=excluded.contextual, maturity=excluded.maturity, active=excluded.active""",
                (symbol, *values),
            )

    def register_evidence(self, evidence_id, description):
        _check(evidence_id, _SCHEMA['$defs']['id'], '$.evidencia_id')
        _check(description, _SCHEMA['$defs']['text'], '$.descricao')
        with self._db:
            self._db.execute('BEGIN IMMEDIATE')
            row = self._db.execute('SELECT description FROM evidence WHERE session=? AND id=?',
                                   (self.session_id, evidence_id)).fetchone()
            if row is not None and row[0] != description:
                raise CommunicationError('CONFLITO_DE_EVENTO', '$.evidencia_id', 'Evidência existente.')
            if row is None:
                self._db.execute('INSERT INTO evidence VALUES (?,?,?)',
                                 (self.session_id, evidence_id, description))

    def evidence(self):
        return dict(self._db.execute('SELECT id,description FROM evidence WHERE session=? ORDER BY id',
                                     (self.session_id,)))

    def _review(self, session, originals, now):
        session._register_evidence_ids(self._evidence_ids())
        review = session.preview(originals, now=now)
        active = {row[0] for row in self._db.execute('SELECT symbol FROM assets WHERE active=1')}
        items = []
        for item in review.items:
            if item.message is None or item.status == 'JA_APLICADO':
                items.append(item)
                continue
            kind, data = item.message['tipo'], item.message['dados']
            if not self._allows_packet(item.message):
                item = replace(item, status='RECUSADO', code='FORA_DO_ESCOPO_RADAR', path='$.tipo',
                               detail='O Radar registra planos e avaliações.')
            elif item.code is None:
                assets = ([row['ativo'] for row in data['itens']] if kind == 'OBSERVACAO'
                          else [data['ativo']] if kind in {'PLANO', 'INTENCAO', 'PRIORIZACAO'} else [])
                unknown = [symbol for symbol in assets if symbol not in active]
                if unknown:
                    item = replace(item, status='RECUSADO', code='ATIVO_NAO_ATIVO', path='$.dados',
                                   detail='Cadastre ou reative: ' + ', '.join(unknown))
            items.append(item)
        return replace(review, items=tuple(items))

    def _allows_packet(self, message):
        return message['tipo'] not in _FACTS

    def preview(self, originals, *, now):
        return self._review(self._session, originals, now)

    def _check_binding(self):
        table = self._db.execute("SELECT 1 FROM sqlite_schema WHERE name='integration_accounts'").fetchone()
        if table:
            raise ValueError('SESSAO_INTEGRADA: abra pela Tesouraria Central.')

    @contextmanager
    def _writing(self):
        with self._db:
            self._db.execute('BEGIN IMMEDIATE')
            yield

    def apply(self, preview, *, authorized, now, confirmed_ids=()):
        with self._writing():
            self._check_binding()
            latest = self._db.execute('SELECT COALESCE(MAX(id),0) FROM batches WHERE session=?',
                                      (self.session_id,)).fetchone()[0]
            if latest != self._last_batch:
                raise CommunicationError('RADAR_DESATUALIZADO', '$.sessao', 'Reabra a sessão para atualizar.')
            staged = deepcopy(self._session)
            if preview.valid and authorized is True:
                updated = self._review(staged, (item.original for item in preview.items), now)
                if not updated.valid:
                    return Application(False, updated.items)
            result = staged.apply(preview, authorized=authorized, now=now, confirmed_ids=confirmed_ids)
            if not result.applied:
                return result
            accepted = [item for item in result.items if item.status == 'APLICADO']
            if accepted:
                latest = self._db.execute('INSERT INTO batches(session,applied_at) VALUES (?,?)',
                                          (self.session_id, now)).lastrowid
                for index, item in enumerate(accepted):
                    calculated = self._calculation(staged, item.message, now)
                    self._db.execute('INSERT INTO messages VALUES (?,?,?,?,?,?)',
                                     (latest, self.session_id, index, item.message['id'], item.original,
                                      json.dumps(calculated, ensure_ascii=False) if calculated else None))
        self._session = staged
        self._last_batch = latest
        return result

    def applied_records(self):
        return self._session.applied_records()

    def export_state(self, identifier, *, now, **filters):
        return self._session.export_state(identifier, now=now, **filters)

    def export_calculation(self, request_id, identifier, *, now):
        return self._session.export_calculation(request_id, identifier, now=now)

    def rows(self, *, now):
        instant = _time(now, '$.agora')
        data = self.export_state('quadro-radar', now=now, detalhado=True)['dados']
        contexts = {item['plano_id']: item['vigente'] for item in data['contexto']}
        plans = {}
        for item in data['planos']:
            current = contexts[item['plano_id']]
            plans.setdefault(item['ativo'], []).append(item | {
                'principal': current['principal'], 'rival': current.get('rival'),
                'cenarios': [{'id': scenario['id'], 'lado': scenario['lado'], 'estado': scenario['estado']}
                             for scenario in current['cenarios']],
            })
        priorities = {row['ativo']: row for row in data['prioridades']}
        observations = {}
        for row in data['observacoes']:
            observations.setdefault(row['ativo'], []).append(row | {
                'vencida': _time(row['validade'], '$.validade') <= instant,
            })
        return [
            {'ativo': symbol, 'contextual': bool(contextual), 'vencimento': maturity,
             'prioridade': priorities.get(symbol), 'planos': plans.get(symbol, []),
             'observacoes': observations.get(symbol, [])}
            for symbol, contextual, maturity in self._db.execute(
                'SELECT symbol,contextual,maturity FROM assets WHERE active=1 ORDER BY symbol',
            )
        ]
