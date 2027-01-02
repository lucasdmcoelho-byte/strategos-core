"""Local SQLite planning journal. The calculator has no storage dependency."""
from __future__ import annotations

from .data_access import run_query as run_query, run_query_many as run_query_many


from collections.abc import Iterator
from contextlib import closing, contextmanager
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import re
import sqlite3

from .calculation_transfer import synthetic_profile as synthetic_profile
from .calculation_transfer_types import LocalProfile
from .communication import (
    Application as Application,
    CommunicationError as CommunicationError,
    RADAR_VERSION as RADAR_VERSION,
    Session as Session,
    _check as _check,
    _time as _time,
    _SCHEMA as _SCHEMA,
)
from .communication_types import Preview, ReviewItem
from .json_types import as_list, as_object, as_text
from .settings import SQLITE_BUSY_TIMEOUT_SECONDS



DEFAULT_DATABASE = Path('data/strategos.db')
UNIVERSE = tuple('VALE3 B3SA3 HAPV3 MOVI3 BOVA11 SMAL11 ABEV3 WEGE3 CYRE3 ITUB4 BBDC4 '
                 'BBAS3 PRIO3 AXIA3 SBSP3 EMBJ3 RENT3 BPAC11 MGLU3 LREN3 PETR4'.split())
DATABASE_VERSION = 2
_APPLICATION_ID = 0x53545247
_UNCHANGED = object()
_FACTS = {'ORDER', 'FILL', 'CLOSE_PNL'}
_DDL = (
    'create_assets', 'create_sessions', 'create_evidence', 'create_batches',
    'create_messages', 'index_batches_by_session', 'create_receipts',
)


def _check_database(db: sqlite3.Connection) -> None:
    version = run_query(db, 'pragma_user_version').fetchone()[0]
    if version != DATABASE_VERSION:
        raise ValueError(f'INCOMPATIBLE_SQLITE_VERSION: {version}')
    if run_query(db, 'pragma_application_id').fetchone()[0] != _APPLICATION_ID:
        raise ValueError('INCOMPATIBLE_SQLITE_IDENTITY')
    if run_query(db, 'pragma_quick_check').fetchone()[0] != 'ok' or run_query(db, 'pragma_foreign_key_check').fetchone():
        raise ValueError('INCONSISTENT_DATABASE')


def _initialize(db: sqlite3.Connection) -> None:
    with db:
        run_query(db, 'begin_immediate')
        version = run_query(db, 'pragma_user_version').fetchone()[0]
        if version == 0:
            existing = run_query(db, 'select_sqlite_schema_2').fetchone()
            if existing:
                raise ValueError('UNVERSIONED_DATABASE: explicit migration required.')
            for statement in _DDL:
                run_query(db, statement)
            run_query_many(db, 'insert_assets', ((item,) for item in UNIVERSE))
            run_query_many(db, 'insert_assets_2', (('WIN',), ('WDO',)))
            run_query(db, 'pragma_application_id_1398035015')
            run_query(db, 'pragma_user_version_2_2')
        _check_database(db)


def _copy_database(source: Path | str, destination: Path | str) -> Path:
    source = Path(source).resolve(strict=True)
    destination = Path(destination).resolve()
    if source == destination:
        raise ValueError('Source and destination must be distinct files.')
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


def backup_database(source: Path | str, destination: Path | str) -> Path:
    """Create a consistent SQLite copy at a new path."""
    return _copy_database(source, destination)


def restore_database(backup: Path | str, destination: Path | str) -> Path:
    """Validate and restore to a new path, without replacing a live database."""
    return _copy_database(backup, destination)


class Radar:
    """One planning session with atomic commits and replay of original packets."""

    def __init__(self, database: Path | str = DEFAULT_DATABASE, session_id: str = 'radar', *, synthetic_calculator: bool = False) -> None:
        _check(session_id, as_object(as_object(_SCHEMA['$defs'])['id']), '$.session')
        self.session_id = session_id
        self.database = Path(database)
        if synthetic_calculator and self.database.resolve() == DEFAULT_DATABASE.resolve():
            raise ValueError('Use a separate database for the synthetic calculator.')
        self.database.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.database, timeout=SQLITE_BUSY_TIMEOUT_SECONDS)
        try:
            run_query(self._db, 'pragma_foreign_keys_on')
            _initialize(self._db)
            self._check_binding()
            with self._db:
                run_query(self._db, 'begin_immediate')
                profile = run_query(self._db, 'select_sessions', (session_id,)).fetchone()
                if profile is None:
                    profile = ('F1' if synthetic_calculator else None,)
                    run_query(self._db, 'insert_sessions', (session_id, profile[0]))
                elif synthetic_calculator and profile[0] is None:
                    raise ValueError('The existing session profile is fixed. Use another simulation session.')
                if profile[0] and self.database.resolve() == DEFAULT_DATABASE.resolve():
                    raise ValueError('Default database is incompatible with a simulation profile.')
                self._session = self._make_session(synthetic_profile() if profile[0] else None)
                self._last_batch = self._replay()
        except BaseException:
            self._db.close()
            raise

    def __enter__(self) -> Radar:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._db.close()

    def _evidence_ids(self) -> list[str]:
        return [row[0] for row in run_query(self._db, 'select_evidence_3', (self.session_id,))]

    def _make_session(self, calculator: LocalProfile | None) -> Session:
        return Session(self.session_id, evidence_ids=self._evidence_ids(), calculator=calculator,
                       wire_version=RADAR_VERSION)

    def _replay_confirmations(self, preview: Preview) -> tuple[str, ...]:
        if any(item.message is not None and item.message['type'] in _FACTS for item in preview.items):
            raise ValueError('OPERATIONAL_HISTORY: reopen using the operations application.')
        return ()

    def _calculation(self, session: Session, message: dict[str, object], now: str) -> dict[str, object] | None:
        if message['type'] != 'CALCULATION_REQUEST':
            return None
        return as_object(session.export_calculation(as_text(message['id']), 'recibo-calculo', now=now)['data'])

    def _replay(self) -> int:
        last = 0
        batches = run_query(self._db, 'select_batches', (self.session_id,))
        for batch, applied_at in batches:
            items = run_query(self._db, 'select_messages_2', (batch,)).fetchall()
            preview = self._session.preview([original for _, original, _ in items], now=applied_at)
            if not preview.valid:
                raise ValueError(f'INCOMPATIBLE_HISTORY: lote {batch}, {preview.items}')
            applied = self._session.apply(preview, authorized=True, now=applied_at,
                                          confirmed_ids=self._replay_confirmations(preview))
            if not applied.applied:
                raise ValueError(f'INCOMPATIBLE_HISTORY: lote {batch}.')
            for (message_id, _, calculation), item in zip(items, applied.items):
                stored = json.loads(calculation) if calculation is not None else None
                if (item.status != 'APPLIED' or item.message is None or item.message['id'] != message_id
                        or self._calculation(self._session, item.message, applied_at) != stored):
                    raise ValueError(f'INCOMPATIBLE_HISTORY: message {message_id}.')
            last = batch
        return last

    def set_asset(self, symbol: str, *, contextual: bool | None = None, maturity: object = _UNCHANGED, active: bool | None = None) -> None:
        if type(symbol) is not str or not re.fullmatch('[A-Z][A-Z0-9]{0,19}', symbol):
            raise ValueError('Provide an uppercase asset code.')
        if maturity is not _UNCHANGED and maturity is not None:
            _check(maturity, as_object(as_object(_SCHEMA['$defs'])['id']), '$.maturity')
        with self._db:
            run_query(self._db, 'begin_immediate')
            prior = run_query(self._db, 'select_assets_3', (symbol,)).fetchone() or (0, None, 1)
            values = (prior[0] if contextual is None else int(contextual),
                      prior[1] if maturity is _UNCHANGED else maturity,
                      prior[2] if active is None else int(active))
            if not values[0] and values[1] is not None:
                raise ValueError('Maturity belongs to a contextual instrument.')
            run_query(self._db, 'insert_assets_3', (symbol, *values))

    def register_evidence(self, evidence_id: str, description: str) -> None:
        _check(evidence_id, as_object(as_object(_SCHEMA['$defs'])['id']), '$.evidence_id')
        _check(description, as_object(as_object(_SCHEMA['$defs'])['text']), '$.description')
        with self._db:
            run_query(self._db, 'begin_immediate')
            row = run_query(self._db, 'select_evidence_4', (self.session_id, evidence_id)).fetchone()
            if row is not None and row[0] != description:
                raise CommunicationError('EVENT_CONFLICT', '$.evidence_id', 'Evidence already exists.')
            if row is None:
                run_query(self._db, 'insert_evidence', (self.session_id, evidence_id, description))

    def evidence(self) -> dict[str, str]:
        return dict(run_query(self._db, 'select_evidence_2', (self.session_id,)))

    def _review(self, session: Session, originals: object, now: str) -> Preview:
        session._register_evidence_ids(self._evidence_ids())
        review = session.preview(originals, now=now)
        active = {row[0] for row in run_query(self._db, 'select_assets')}
        items = []
        for item in review.items:
            if item.message is None or item.status == 'ALREADY_APPLIED':
                items.append(item)
                continue
            kind, data = item.message['type'], as_object(item.message['data'])
            if not self._allows_packet(item.message):
                item = replace(item, status='REJECTED', code='OUTSIDE_RADAR_SCOPE', path='$.type',
                               detail='Radar records plans and evaluations.')
            elif item.code is None:
                assets = ([as_object(row)['asset'] for row in data['items']] if kind == 'OBSERVATION' and isinstance(data['items'], list)
                          else [data['asset']] if kind in {'PLAN', 'INTENT', 'PRIORITIZATION'} else [])
                unknown = [as_text(symbol) for symbol in assets if symbol not in active]
                if unknown:
                    item = replace(item, status='REJECTED', code='ASSET_NOT_ACTIVE', path='$.data',
                                   detail='Register or reactivate: ' + ', '.join(unknown))
            items.append(item)
        return replace(review, items=tuple(items))

    def _allows_packet(self, message: dict[str, object] | None) -> bool:
        return message is not None and message['type'] not in _FACTS

    def preview(self, originals: object, *, now: str) -> Preview:
        return self._review(self._session, originals, now)

    def _check_binding(self) -> None:
        table = run_query(self._db, 'select_sqlite_schema').fetchone()
        if table:
            raise ValueError('INTEGRATED_SESSION: open through Central Treasury.')

    @contextmanager
    def _writing(self) -> Iterator[None]:
        with self._db:
            run_query(self._db, 'begin_immediate')
            yield

    def apply(self, preview: Preview, *, authorized: bool, now: str, confirmed_ids: object = ()) -> Application:
        with self._writing():
            self._check_binding()
            latest = run_query(self._db, 'select_batches_2', (self.session_id,)).fetchone()[0]
            if latest != self._last_batch:
                raise CommunicationError('STALE_RADAR', '$.session', 'Reopen the session to refresh.')
            staged = deepcopy(self._session)
            if preview.valid and authorized is True:
                updated = self._review(staged, (item.original for item in preview.items), now)
                if not updated.valid:
                    return Application(False, updated.items)
            result = staged.apply(preview, authorized=authorized, now=now, confirmed_ids=confirmed_ids)
            if not result.applied:
                return result
            accepted = [item for item in result.items if item.status == 'APPLIED']
            if accepted:
                latest = run_query(self._db, 'insert_batches', (self.session_id, now)).lastrowid
                for index, item in enumerate(accepted):
                    assert item.message is not None
                    calculated = self._calculation(staged, item.message, now)
                    run_query(self._db, 'insert_messages', (latest, self.session_id, index, item.message['id'], item.original,
                                      json.dumps(calculated, ensure_ascii=False) if calculated else None))
        self._session = staged
        self._last_batch = latest
        return result

    def applied_records(self) -> tuple[ReviewItem, ...]:
        return self._session.applied_records()

    def export_state(self, identifier: str, *, now: str, **filters: object) -> dict[str, object]:
        asset = filters.get('asset')
        plan_id = filters.get('plan_id')
        session = filters.get('session')
        detailed = filters.get('detailed', False)
        assert asset is None or isinstance(asset, str)
        assert plan_id is None or isinstance(plan_id, str)
        assert session is None or isinstance(session, str)
        assert isinstance(detailed, bool)
        return self._session.export_state(identifier, now=now, asset=asset, plan_id=plan_id,
                                          session=session, detailed=detailed)

    def export_calculation(self, request_id: str, identifier: str, *, now: str) -> dict[str, object]:
        return self._session.export_calculation(request_id, identifier, now=now)

    def rows(self, *, now: str) -> list[dict[str, object]]:
        instant = _time(now, '$.now')
        data = as_object(self.export_state('quadro-radar', now=now, detailed=True)['data'])
        contexts = {as_object(item)['plan_id']: as_object(as_object(item)['current']) for item in as_list(data['context'])}
        plans: dict[object, list[dict[str, object]]] = {}
        for raw_item in as_list(data['plans']):
            item = as_object(raw_item)
            current = contexts[item['plan_id']]
            plans.setdefault(item['asset'], []).append(item | {
                'primary': current['primary'], 'rival': current.get('rival'),
                'scenarios': [{'id': as_object(scenario)['id'], 'side': as_object(scenario)['side'], 'state': as_object(scenario)['state']}
                             for scenario in as_list(current['scenarios'])],
            })
        priorities = {as_object(row)['asset']: as_object(row) for row in as_list(data['priorities'])}
        observations: dict[object, list[dict[str, object]]] = {}
        for raw_row in as_list(data['observations']):
            row = as_object(raw_row)
            observations.setdefault(row['asset'], []).append(row | {
                'expired': _time(row['valid_until'], '$.valid_until') <= instant,
            })
        return [
            {'asset': symbol, 'contextual': bool(contextual), 'maturity': maturity,
             'priority': priorities.get(symbol), 'plans': plans.get(symbol, []),
             'observations': observations.get(symbol, [])}
            for symbol, contextual, maturity in run_query(self._db, 'select_assets_2')
        ]
