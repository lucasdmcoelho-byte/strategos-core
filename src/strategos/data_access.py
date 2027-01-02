"""Named, parameterized SQLite statements for the financial and planning journals."""
from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Sequence
from typing import TypeAlias

SqlParams: TypeAlias = Sequence[object]

STATEMENTS: dict[str, str] = {
    'create_battle_notes': 'CREATE TABLE battle_notes (\n        session TEXT NOT NULL REFERENCES sessions(id), id TEXT NOT NULL,\n        registered TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY(session,id)\n    )',
    'select_messages': 'SELECT m.original,b.applied_at,m.batch,m.position FROM messages m JOIN batches b ON b.id=m.batch WHERE m.session=? ORDER BY m.batch,m.position',
    'select_events': 'SELECT command_id,kind,body,applied_at,digest,version FROM events WHERE account=? ORDER BY version',
    'select_integration_reservation_events': 'SELECT intent,commitment FROM integration_reservation_events e WHERE account=?\n               AND seq=(SELECT MAX(seq) FROM integration_reservation_events x\n                        WHERE x.account=e.account AND x.commitment=e.commitment)',
    'select_integration_fact_events': 'SELECT id,reason,resolved_by FROM integration_fact_events e WHERE account=? AND reason IS NOT NULL\n               AND seq=(SELECT MAX(seq) FROM integration_fact_events x WHERE x.account=e.account AND x.id=e.id)',
    'select_integration_prices': 'SELECT seq,asset,body FROM integration_prices WHERE account=?',
    'select_integration_geometry': 'SELECT g.id,g.asset,g.plan,g.revision,g.scenario,g.reference,g.target,g.source,g.observed,g.recorded,g.expires,w.raw FROM integration_geometry g LEFT JOIN integration_geometry_wire w ON w.account=g.account AND w.session=g.session AND w.id=g.id WHERE g.account=? AND g.session=?',
    'select_battle_notes': 'SELECT id,registered,body FROM battle_notes WHERE session=?',
    'insert_battle_notes': 'INSERT INTO battle_notes VALUES (?,?,?,?)',
    'select_evidence': 'SELECT id,description FROM evidence WHERE session=?',
    'pragma_query_only_on': 'PRAGMA query_only = ON',
    'begin': 'BEGIN',
    'select_integration_fact_events_2': 'SELECT id,financial_fact,movement FROM integration_fact_events e WHERE account=?\n           AND seq=(SELECT MAX(seq) FROM integration_fact_events x WHERE x.account=e.account AND x.id=e.id)',
    'select_integration_commands': 'SELECT command,body,version FROM integration_commands WHERE account=?',
    'select_integration_accounts': 'SELECT account FROM integration_accounts WHERE session=?',
    'select_battle_notes_2': 'SELECT body FROM battle_notes WHERE session=? AND id=?',
    'begin_immediate': 'BEGIN IMMEDIATE',
    'select_batches': 'SELECT id,applied_at FROM batches WHERE session=? ORDER BY id',
    'insert_assets': 'INSERT INTO assets VALUES (?,0,NULL,1)',
    'insert_assets_2': 'INSERT INTO assets VALUES (?,1,NULL,1)',
    'pragma_foreign_keys_on': 'PRAGMA foreign_keys = ON',
    'insert_assets_3': 'INSERT INTO assets VALUES (?,?,?,?) ON CONFLICT(symbol) DO UPDATE SET\n                   contextual=excluded.contextual, maturity=excluded.maturity, active=excluded.active',
    'select_evidence_2': 'SELECT id,description FROM evidence WHERE session=? ORDER BY id',
    'pragma_user_version': 'PRAGMA user_version',
    'pragma_foreign_key_check': 'PRAGMA foreign_key_check',
    'select_evidence_3': 'SELECT id FROM evidence WHERE session=?',
    'insert_evidence': 'INSERT INTO evidence VALUES (?,?,?)',
    'select_assets': 'SELECT symbol FROM assets WHERE active=1',
    'select_sqlite_schema': "SELECT 1 FROM sqlite_schema WHERE name='integration_accounts'",
    'select_assets_2': 'SELECT symbol,contextual,maturity FROM assets WHERE active=1 ORDER BY symbol',
    'pragma_application_id': 'PRAGMA application_id',
    'select_sqlite_schema_2': "SELECT name FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'",
    'insert_sessions': 'INSERT INTO sessions VALUES (?,?)',
    'select_messages_2': 'SELECT message_id,original,calculation FROM messages WHERE batch=? ORDER BY position',
    'select_evidence_4': 'SELECT description FROM evidence WHERE session=? AND id=?',
    'insert_batches': 'INSERT INTO batches(session,applied_at) VALUES (?,?)',
    'insert_messages': 'INSERT INTO messages VALUES (?,?,?,?,?,?)',
    'pragma_quick_check': 'PRAGMA quick_check',
    'select_sessions': 'SELECT profile FROM sessions WHERE id=?',
    'select_assets_3': 'SELECT contextual,maturity,active FROM assets WHERE symbol=?',
    'select_batches_2': 'SELECT COALESCE(MAX(id),0) FROM batches WHERE session=?',
    'insert_integration_geometry': 'INSERT INTO integration_geometry\n            (account,session,id,asset,plan,revision,scenario,reference,target,source,observed,expires,recorded)\n            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
    'insert_integration_commands': 'INSERT INTO integration_commands VALUES (?,?,?,?)',
    'insert_integration_calculations': 'INSERT INTO integration_calculations VALUES (?,?,?)',
    'insert_integration_facts': 'INSERT INTO integration_facts VALUES (?,?,?,?,?,?,?,NULL)',
    'insert_integration_reservation_events': 'INSERT INTO integration_reservation_events(account,intent,commitment,order_id,position_id,price_seq,previous_terms,terms,financial_version,actor,reason,applied_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
    'insert_integration_fact_events': 'INSERT INTO integration_fact_events(account,id,position_id,commitment,movement,financial_fact,reason,previous_resolved_by,resolved_by,actor,applied_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
    'select_integration_prices_2': 'SELECT DISTINCT asset,direction FROM integration_prices WHERE account=?',
    'create_integration_geometry': 'CREATE TABLE integration_geometry (\n                seq INTEGER PRIMARY KEY, account TEXT NOT NULL REFERENCES integration_accounts(account),\n                session TEXT NOT NULL REFERENCES sessions(id), id TEXT NOT NULL, asset TEXT NOT NULL,\n                plan TEXT NOT NULL, revision INTEGER NOT NULL, scenario TEXT NOT NULL,\n                reference TEXT, target TEXT, source TEXT NOT NULL, observed TEXT NOT NULL,\n                recorded TEXT NOT NULL, expires TEXT NOT NULL, UNIQUE(account,session,id)\n            )',
    'index_geometry_scope': 'CREATE INDEX geometry_scope ON integration_geometry(account,session,asset,plan,revision,scenario,seq)',
    'update_integration_meta': 'UPDATE integration_meta SET version=2',
    'create_integration_geometry_wire': 'CREATE TABLE integration_geometry_wire (\n                account TEXT NOT NULL, session TEXT NOT NULL, id TEXT NOT NULL, raw TEXT NOT NULL,\n                PRIMARY KEY(account,session,id),\n                FOREIGN KEY(account,session,id) REFERENCES integration_geometry(account,session,id)\n            )',
    'update_integration_meta_2': 'UPDATE integration_meta SET version=3',
    'update_integration_meta_3': 'UPDATE integration_meta SET version=4',
    'create_IF': 'CREATE TABLE IF NOT EXISTS integration_tariff_profiles (\n                account TEXT NOT NULL REFERENCES integration_accounts(account),\n                financial_session TEXT NOT NULL, profile TEXT NOT NULL,\n                PRIMARY KEY(account, financial_session)\n            )',
    'update_integration_meta_4': 'UPDATE integration_meta SET version=5',
    'create_IF_2': 'CREATE TABLE IF NOT EXISTS integration_account_tariffs (\n                account TEXT NOT NULL REFERENCES integration_accounts(account),\n                profile TEXT NOT NULL, asset TEXT NOT NULL, direction INTEGER NOT NULL,\n                evidence TEXT NOT NULL, body TEXT NOT NULL, UNIQUE(account, evidence)\n            )',
    'update_integration_meta_5': 'UPDATE integration_meta SET version=6',
    'create_IF_3': 'CREATE TABLE IF NOT EXISTS integration_reservation_events (\n                seq INTEGER PRIMARY KEY, account TEXT NOT NULL, intent TEXT NOT NULL,\n                commitment TEXT NOT NULL, order_id TEXT, position_id TEXT, price_seq INTEGER,\n                previous_terms TEXT, terms TEXT NOT NULL, financial_version INTEGER NOT NULL,\n                actor TEXT NOT NULL, reason TEXT NOT NULL, applied_at TEXT NOT NULL\n            )',
    'create_IF_4': 'CREATE TABLE IF NOT EXISTS integration_fact_events (\n                seq INTEGER PRIMARY KEY, account TEXT NOT NULL, id TEXT NOT NULL,\n                position_id TEXT, commitment TEXT, movement TEXT, financial_fact TEXT,\n                reason TEXT, previous_resolved_by TEXT, resolved_by TEXT,\n                actor TEXT NOT NULL, applied_at TEXT NOT NULL\n            )',
    'update_integration_meta_6': 'UPDATE integration_meta SET version=7',
    'insert_integration_accounts': 'INSERT INTO integration_accounts VALUES (?,?)',
    'insert_integration_account_tariffs': 'INSERT INTO integration_account_tariffs VALUES (?,?,?,?,?,?)',
    'insert_integration_geometry_wire': 'INSERT INTO integration_geometry_wire VALUES (?,?,?,?)',
    'select_integration_geometry_2': 'SELECT asset,plan,revision,scenario,id,reference,target,source,\n                                      observed,recorded,expires FROM integration_geometry\n                                      WHERE account=? AND session=? ORDER BY seq',
    'select_integration_reservation_events_2': 'SELECT commitment,position_id FROM integration_reservation_events e WHERE account=?\n               AND seq=(SELECT MAX(seq) FROM integration_reservation_events x\n                        WHERE x.account=e.account AND x.commitment=e.commitment)',
    'insert_integration_terms': 'INSERT INTO integration_terms VALUES (?,?,?,?,?,?,?)',
    'insert_integration_authorizations': 'INSERT INTO integration_authorizations VALUES (?,?)',
    'insert_integration_releases': 'INSERT INTO integration_releases VALUES (?,?,?,?,?)',
    'select_integration_meta': 'SELECT version FROM integration_meta',
    'select_integration_accounts_2': 'SELECT account,session FROM integration_accounts WHERE account=? OR session=?',
    'insert_integration_tariff_profiles': 'INSERT INTO integration_tariff_profiles VALUES (?,?,?)',
    'insert_integration_prices': 'INSERT INTO integration_prices(account,asset,direction,id,revision,body) VALUES (?,?,?,?,?,?)',
    'select_integration_prices_3': 'SELECT seq,body FROM integration_prices WHERE account=? AND asset=? AND direction=? ORDER BY seq DESC LIMIT 1',
    'select_integration_prices_4': 'SELECT body FROM integration_prices WHERE account=? AND seq=?',
    'select_integration_geometry_3': 'SELECT asset,plan,revision,scenario,reference,target,source,observed,expires FROM integration_geometry WHERE account=? AND session=? AND id=?',
    'select_integration_geometry_wire': 'SELECT raw FROM integration_geometry_wire WHERE account=? AND session=? AND id=?',
    'select_integration_geometry_wire_2': 'SELECT id,raw FROM integration_geometry_wire WHERE account=? AND session=?',
    'insert_integration_reservations': 'INSERT INTO integration_reservations VALUES (?,?,?,NULL,?,?,?,?)',
    'select_integration_commands_2': 'SELECT body,version FROM integration_commands WHERE account=? AND command=?',
    'select_integration_reservation_events_3': 'SELECT commitment,price_seq,terms FROM integration_reservation_events e WHERE account=? AND order_id=?\n               AND seq=(SELECT MAX(seq) FROM integration_reservation_events x\n                        WHERE x.account=e.account AND x.commitment=e.commitment)',
    'select_integration_reservation_events_4': 'SELECT intent,commitment,order_id,position_id,price_seq,terms,financial_version FROM integration_reservation_events WHERE account=? AND commitment=? ORDER BY seq DESC LIMIT 1',
    'select_integration_fact_events_3': 'SELECT id,position_id,commitment,movement,financial_fact,reason,resolved_by FROM integration_fact_events WHERE account=? AND id=? ORDER BY seq DESC LIMIT 1',
    'select_integration_fact_events_4': 'SELECT position_id,movement FROM integration_fact_events WHERE account=? AND id=? ORDER BY seq DESC LIMIT 1',
    'select_integration_reservation_events_5': 'SELECT commitment,order_id,terms,position_id FROM integration_reservation_events e\n               WHERE account=? AND intent=? AND seq=(SELECT MAX(seq) FROM integration_reservation_events x\n               WHERE x.account=e.account AND x.commitment=e.commitment)',
    'insert_integration_reservations_2': 'INSERT INTO integration_reservations VALUES (?,?,?,?,?,?,?,?)',
    'select_integration_releases': 'SELECT quantity FROM integration_releases WHERE account=? AND movement=?',
    'select_integration_reservation_events_6': 'SELECT commitment FROM integration_reservation_events e WHERE account=? AND position_id=? AND seq=(SELECT MAX(seq) FROM integration_reservation_events x WHERE x.account=e.account AND x.commitment=e.commitment)',
    'select_sqlite_schema_3': "SELECT 1 FROM sqlite_schema WHERE name='integration_meta'",
    'select_battle_notes_3': "SELECT body FROM battle_notes WHERE session=? AND json_extract(body,'$.nature')='Disputed price'",
    'select_integration_tariff_profiles': 'SELECT profile FROM integration_tariff_profiles WHERE account=? AND financial_session=?',
    'select_integration_account_tariffs': 'SELECT body FROM integration_account_tariffs WHERE account=? AND evidence=?',
    'select_integration_account_tariffs_2': 'SELECT body FROM integration_account_tariffs WHERE account=? AND profile=? AND asset=? AND direction=? ORDER BY rowid DESC LIMIT 1',
    'select_integration_reservation_events_7': 'SELECT terms,position_id FROM integration_reservation_events WHERE account=? AND intent=? ORDER BY seq DESC LIMIT 1',
    'select_integration_reservation_events_8': 'SELECT commitment FROM integration_reservation_events e WHERE account=? AND position_id=?\n                   AND seq=(SELECT MAX(seq) FROM integration_reservation_events x\n                            WHERE x.account=e.account AND x.commitment=e.commitment)',
    'select_integration_prices_5': 'SELECT seq,body FROM integration_prices WHERE account=? AND id=? AND revision=?',
    'select_integration_fact_events_5': 'SELECT id FROM integration_fact_events e WHERE account=? AND reason IS NOT NULL AND resolved_by IS NULL\n               AND seq=(SELECT MAX(seq) FROM integration_fact_events x WHERE x.account=e.account AND x.id=e.id)\n               ORDER BY seq',
    'select_integration_authorizations': 'SELECT 1 FROM integration_authorizations WHERE account=? AND intent=?',
    'pragma_data_version': 'PRAGMA data_version',
    'select_integration_fact_events_6': 'SELECT movement FROM integration_fact_events WHERE account=? AND id=? ORDER BY seq DESC LIMIT 1',
    'select_integration_calculations': 'SELECT body FROM integration_calculations WHERE account=? AND request=?',
    'select_integration_accounts_3': 'SELECT session FROM integration_accounts ORDER BY session',
    'select_integration_reservation_events_9': 'SELECT terms FROM integration_reservation_events WHERE account=? AND commitment=? ORDER BY seq DESC LIMIT 1',
    'select_events_2': 'SELECT MAX(version) FROM events WHERE account=?',
    'select_integration_prices_6': 'SELECT MAX(seq) FROM integration_prices WHERE account=?',
    'savepoint_bridge_fact': 'SAVEPOINT bridge_fact',
    'release_bridge_fact': 'RELEASE bridge_fact',
    'select_integration_terms': 'SELECT price_seq,basis,terms FROM integration_terms WHERE account=? AND commitment=? AND authorized_at<=? ORDER BY version DESC LIMIT 1',
    'select_integration_fact_events_7': "SELECT id, resolved_by FROM integration_fact_events e\n                       WHERE account=? AND movement=? AND reason='RECONCILIATION_PENDING'\n                       AND seq=(SELECT MAX(seq) FROM integration_fact_events x WHERE x.account=e.account AND x.id=e.id)",
    'select_integration_calculations_2': 'SELECT request FROM integration_calculations WHERE account=? ORDER BY rowid DESC',
    'select_integration_fact_events_8': 'SELECT commitment,financial_fact FROM integration_fact_events WHERE account=? AND id=? ORDER BY seq DESC LIMIT 1',
    'rollback_to_bridge_fact': 'ROLLBACK TO bridge_fact',
    'create_events': 'CREATE TABLE events (\n            account TEXT NOT NULL, version INTEGER NOT NULL CHECK (version > 0),\n            command_id TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL, applied_at TEXT NOT NULL,\n            digest TEXT NOT NULL, actor TEXT NOT NULL, previous_state TEXT, new_state TEXT,\n            PRIMARY KEY(account,version), UNIQUE(account,command_id)\n        )',
    'create_checkpoints': 'CREATE TABLE checkpoints (\n            account TEXT NOT NULL, version INTEGER NOT NULL, digest TEXT NOT NULL, state TEXT NOT NULL,\n            PRIMARY KEY(account,version),\n            FOREIGN KEY(account,version) REFERENCES events(account,version)\n        )',
    'trigger_events_no_update': (
        "CREATE TRIGGER IF NOT EXISTS financial_events_no_update BEFORE UPDATE ON events "
        "BEGIN SELECT RAISE(ABORT, 'FINANCIAL_HISTORY_APPEND_ONLY'); END"
    ),
    'trigger_events_no_delete': (
        "CREATE TRIGGER IF NOT EXISTS financial_events_no_delete BEFORE DELETE ON events "
        "BEGIN SELECT RAISE(ABORT, 'FINANCIAL_HISTORY_APPEND_ONLY'); END"
    ),
    'trigger_checkpoints_no_update': (
        "CREATE TRIGGER IF NOT EXISTS financial_checkpoints_no_update BEFORE UPDATE ON checkpoints "
        "BEGIN SELECT RAISE(ABORT, 'FINANCIAL_HISTORY_APPEND_ONLY'); END"
    ),
    'trigger_checkpoints_no_delete': (
        "CREATE TRIGGER IF NOT EXISTS financial_checkpoints_no_delete BEFORE DELETE ON checkpoints "
        "BEGIN SELECT RAISE(ABORT, 'FINANCIAL_HISTORY_APPEND_ONLY'); END"
    ),
    'insert_events': 'INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?)',
    'insert_checkpoints': 'INSERT INTO checkpoints VALUES (?,?,?,?)',
    'select_events_3': 'SELECT version,command_id,kind,body,applied_at,actor,previous_state,new_state FROM events WHERE account=? ORDER BY version',
    'select_events_4': 'SELECT kind,body,version FROM events WHERE account=? AND command_id=?',
    'select_checkpoints': 'SELECT state FROM checkpoints WHERE account=? AND version=?',
    'select_sqlite_schema_4': 'SELECT 1 FROM sqlite_schema LIMIT 1',
    'create_assets': 'CREATE TABLE assets (\n        symbol TEXT PRIMARY KEY, contextual INTEGER NOT NULL CHECK (contextual IN (0,1)),\n        maturity TEXT, active INTEGER NOT NULL CHECK (active IN (0,1))\n    )',
    'create_sessions': "CREATE TABLE sessions (\n        id TEXT PRIMARY KEY, profile TEXT CHECK (profile IS NULL OR profile = 'F1')\n    )",
    'create_evidence': 'CREATE TABLE evidence (\n        session TEXT NOT NULL REFERENCES sessions(id), id TEXT NOT NULL, description TEXT NOT NULL,\n        PRIMARY KEY (session,id)\n    )',
    'create_batches': 'CREATE TABLE batches (\n        id INTEGER PRIMARY KEY, session TEXT NOT NULL REFERENCES sessions(id),\n        applied_at TEXT NOT NULL, UNIQUE (id,session)\n    )',
    'create_messages': 'CREATE TABLE messages (\n        batch INTEGER NOT NULL, session TEXT NOT NULL, position INTEGER NOT NULL,\n        message_id TEXT NOT NULL, original TEXT NOT NULL, calculation TEXT,\n        PRIMARY KEY (session,message_id), UNIQUE (batch,position),\n        FOREIGN KEY (batch,session) REFERENCES batches(id,session)\n    )',
    'index_batches_by_session': 'CREATE INDEX batches_by_session ON batches(session,id)',
    'create_receipts': 'CREATE TABLE receipts (\n        session TEXT NOT NULL REFERENCES sessions(id), digest TEXT NOT NULL,\n        message_id TEXT NOT NULL, recorded_at TEXT NOT NULL,\n        PRIMARY KEY (session, digest)\n    )',
    'create_integration_meta': 'CREATE TABLE integration_meta (version INTEGER NOT NULL)',
    'insert_integration_meta': 'INSERT INTO integration_meta VALUES (1)',
    'create_integration_accounts': 'CREATE TABLE integration_accounts (account TEXT PRIMARY KEY, session TEXT NOT NULL UNIQUE REFERENCES sessions(id))',
    'create_integration_prices': 'CREATE TABLE integration_prices (\n                    seq INTEGER PRIMARY KEY, account TEXT NOT NULL REFERENCES integration_accounts(account),\n                    asset TEXT NOT NULL, direction INTEGER NOT NULL, id TEXT NOT NULL, revision TEXT NOT NULL,\n                    body TEXT NOT NULL, UNIQUE(account,id,revision)\n                )',
    'create_integration_reservations': 'CREATE TABLE integration_reservations (\n                    account TEXT NOT NULL REFERENCES integration_accounts(account), intent TEXT NOT NULL,\n                    commitment TEXT NOT NULL, order_id TEXT, position_id TEXT, price_seq INTEGER\n                      REFERENCES integration_prices(seq), terms TEXT NOT NULL, financial_version INTEGER NOT NULL,\n                    PRIMARY KEY(account,intent), UNIQUE(account,commitment), UNIQUE(account,order_id)\n                )',
    'create_integration_facts': 'CREATE TABLE integration_facts (\n                    account TEXT NOT NULL REFERENCES integration_accounts(account), id TEXT NOT NULL,\n                    position_id TEXT, commitment TEXT, movement TEXT, financial_fact TEXT,\n                    reason TEXT, resolved_by TEXT, PRIMARY KEY(account,id)\n                )',
    'create_integration_terms': 'CREATE TABLE integration_terms (\n                    account TEXT NOT NULL, commitment TEXT NOT NULL, version INTEGER NOT NULL,\n                    authorized_at TEXT NOT NULL, price_seq INTEGER NOT NULL REFERENCES integration_prices(seq),\n                    basis INTEGER NOT NULL, terms TEXT NOT NULL,\n                    PRIMARY KEY(account,commitment,version),\n                    FOREIGN KEY(account,commitment) REFERENCES integration_reservations(account,commitment)\n                )',
    'create_integration_commands': 'CREATE TABLE integration_commands (\n                    account TEXT NOT NULL REFERENCES integration_accounts(account), command TEXT NOT NULL,\n                    body TEXT NOT NULL, version INTEGER NOT NULL, PRIMARY KEY(account,command)\n                )',
    'create_integration_authorizations': 'CREATE TABLE integration_authorizations (\n                    account TEXT NOT NULL REFERENCES integration_accounts(account), intent TEXT NOT NULL,\n                    PRIMARY KEY(account,intent)\n                )',
    'create_integration_releases': 'CREATE TABLE integration_releases (\n                    account TEXT NOT NULL REFERENCES integration_accounts(account), movement TEXT NOT NULL,\n                    commitment TEXT NOT NULL, quantity INTEGER NOT NULL, financial_fact TEXT NOT NULL,\n                    PRIMARY KEY(account,movement,commitment)\n                )',
    'create_integration_calculations': 'CREATE TABLE integration_calculations (\n                    account TEXT NOT NULL REFERENCES integration_accounts(account), request TEXT NOT NULL,\n                    body TEXT NOT NULL, PRIMARY KEY(account,request)\n                )',
    'select_events_5': (
        'SELECT e.version,e.command_id,e.kind,e.body,e.applied_at,e.digest,e.actor,e.previous_state,e.new_state,c.digest,c.state '
        'FROM events e LEFT JOIN checkpoints c ON c.account=e.account AND c.version=e.version '
        'WHERE e.account=? ORDER BY e.version'
    ),
    'select_events_6': (
        'SELECT e.version,e.command_id,e.kind,e.body,e.applied_at,e.digest,e.actor,e.previous_state,e.new_state,c.digest,c.state '
        'FROM events e LEFT JOIN checkpoints c ON c.account=e.account AND c.version=e.version '
        'WHERE e.account=? AND e.version <= ? ORDER BY e.version'
    ),
    'trigger_battle_notes_no_update': (
        "CREATE TRIGGER battle_notes_no_update BEFORE UPDATE ON battle_notes "
        "BEGIN SELECT RAISE(ABORT, 'Historical record is immutable'); END"
    ),
    'trigger_battle_notes_no_delete': (
        "CREATE TRIGGER battle_notes_no_delete BEFORE DELETE ON battle_notes "
        "BEGIN SELECT RAISE(ABORT, 'Historical record is immutable'); END"
    ),
    'pragma_application_id_1398031921': 'PRAGMA application_id = 1398031921',
    'pragma_user_version_2': 'PRAGMA user_version = 2',
    'pragma_application_id_1398035015': 'PRAGMA application_id = 1398035015',
    'pragma_user_version_2_2': 'PRAGMA user_version = 2',
}


def run_query(db: sqlite3.Connection, name: str, params: SqlParams = ()) -> sqlite3.Cursor:
    return db.execute(STATEMENTS[name], params)


def run_query_many(db: sqlite3.Connection, name: str, rows: Iterable[SqlParams]) -> sqlite3.Cursor:
    return db.executemany(STATEMENTS[name], rows)

