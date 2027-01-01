"""Runnable demo of the STRATEGOS deterministic core, using synthetic data only.

Run from the repository root:

    PYTHONPATH=src python examples/demo.py

Nothing here is real account data, and nothing here is a trading signal.
"""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D
import json
from pathlib import Path
import sqlite3
import tempfile

from strategos import CalculationError, Config, Costs, FixedProvision, Scenario, by_objective, by_quantity, display
from strategos.communication import Session
from strategos.treasury import Evidence, MarginBasis, MarginObservation, MoneyObservation, SessionConfig, Verification
from strategos.treasury_integration import IntegratedTreasury, PriceCase, Pricing
from strategos.radar import backup_database as backup
from strategos.tariff_profile import PROFILE

BRT = timezone(timedelta(hours=-3))
NOW = datetime(2026, 12, 10, 10, tzinfo=BRT)
FIXTURES = Path(__file__).resolve().parents[1] / 'tests' / 'fixtures' / 'comunicacao'


def title(text):
    print('\n== ' + text)


def math_core():
    title('1. Deterministic math core (Decimal, finite-number validation)')
    config = Config('synthetic-instrument-v1', 100, D('.01'), 1_000_000, D('1000'))
    costs = Costs('synthetic-cost-v1', D('2'), D('.0001'))
    scenario = Scenario('synthetic-long', config, costs, 1, D('10.00'), D('10.10'))
    result = by_quantity(scenario, 100)
    print(f'  100 units, 10.00 -> 10.10: gross={result.B} costs={result.C} net={result.N} (display {display(result.N)})')

    # The classic float trap: 0.1 + 0.2 != 0.3 in binary floating point.
    print(f'  float 0.1 + 0.2 = {0.1 + 0.2!r}; Decimal = {D("0.1") + D("0.2")}')

    provision = FixedProvision('synthetic-provision', D('0'))
    objective = by_objective(scenario, D('50'), provision=provision)
    print(f'  quantity required for a net goal of 50.00: {objective.required_quantity} ({objective.status})')

    for bad, label in ((10.10, 'a float price'), (D('NaN'), 'NaN'), (D('10.005'), 'a price off the tick grid')):
        try:
            Scenario('bad', config, costs, 1, D('10.00'), bad)
        except CalculationError as error:
            print(f'  rejected {label}: {error.code}')


def messages():
    title('2. Structured-message validation (idempotency, stale revisions, conflicts)')
    fixtures = json.loads((FIXTURES / 'IDA_E_VOLTA.json').read_text(encoding='utf-8'))
    raw = lambda m: json.dumps(m, ensure_ascii=False)
    now = '2026-12-09T11:00:00-03:00'
    session = Session(fixtures['plano']['sessao'])

    preview = session.preview([raw(fixtures['plano'])], now=now)
    print(f'  plan preview valid={preview.valid}; applied={session.apply(preview, authorized=True, now=now).applied}')
    again = session.preview([raw(fixtures['plano'])], now=now)
    print(f'  same plan resent -> {again.items[0].status} (idempotent, nothing duplicated)')

    for key in ('observacao', 'avaliacao', 'revisao'):
        session.apply(session.preview([raw(fixtures[key])], now=now), authorized=True, now=now)
    stale = session.preview([raw(fixtures['revisao'] | {'id': 'synthetic-new-id'})], now=now)
    print(f'  revision based on an older version -> {stale.items[0].code}')

    conflicting = fixtures['plano'] | {'origem': 'outra-origem-declarada'}
    conflict = session.preview([raw(conflicting)], now=now)
    print(f'  same id, different content -> {conflict.items[0].code}')


def evidence(name):
    return Evidence(name, 'fixture-sintetica', NOW, NOW, 'versao-1', 'validade explícita',
                    NOW + timedelta(hours=3), Verification.VALID)


def pricing(asset):
    return Pricing('conta', asset, 1, evidence('precos-' + asset),
                   Config('instrumento-' + asset, 1, D('.01'), 1000, D(1000)),
                   Costs('custo-sintetico', D(0), D(0)),
                   PriceCase(D(10), D(12)), PriceCase(D(10), D(11)), PriceCase(D(10), D(9)),
                   D(10), 150, 150, D('.20'))


def treasury():
    title('3. Treasury + SQLite: Matriz de Possibilidades, Meta Restante, Distribuição')
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        with IntegratedTreasury(root, 'conta', 'demo', clock=lambda: NOW) as app:
            config = SessionConfig('sessao', 'conta', date(2026, 12, 10),
                                   MarginObservation(evidence('margem'), MarginBasis.GROSS, D(5000)),
                                   D(500), D(150), D(100), D(80), account_timezone=BRT)
            equity = MoneyObservation(evidence('patrimonio'), D(2000))
            app.confirm_opening(app.preview_opening(config, equity, tariff_profile=PROFILE.id), authorized=True)
            for asset in ('VALE3', 'PETR4', 'ITUB4'):
                app.publish_pricing(pricing(asset))
                scenario = dict(id='c', lado='compra', entrada=dict(minimo='10', maximo='10', unidade='BRL/acao'),
                                unidade='BRL/acao', condicoes=[], combinacao='ALL', estado='confirmado')
                common = dict(schema='strategos/1.2', sessao='demo', criado_em=NOW.isoformat(), origem='sintetica',
                              plano_id=f'plano-{asset}')
                plan = common | dict(id=f'plano-{asset}', tipo='PLANO', dados=dict(
                    ativo=asset, revisao=1, principal='Fixture', validade=(NOW + timedelta(hours=2)).isoformat(),
                    cenarios=[scenario]))
                intent = common | dict(id=f'intencao-{asset}', tipo='INTENCAO', dados=dict(
                    ativo=asset, lado='compra', quantidade=60, tipo_ordem='limitada', preco_limite='10',
                    unidade='BRL/acao', cenario_id='c'), revisao_base=1)
                app.apply([json.dumps(plan), json.dumps(intent)], authorized=True,
                          confirmed_ids=(plan['id'], intent['id']))

            planning = app.financial_planning({'VALE3', 'PETR4', 'ITUB4'}, goal=D('12.00'), quantities={'PETR4': 10})  # explicit goal: no realized result recorded yet
            meta = planning['meta_restante']
            print(f"  meta restante: goal={meta['meta']} realized={meta['realizado_gerencial']} remaining={meta['restante']}")
            print(f"  distribuicao de objetivos: {dict(planning['distribuicao_de_objetivos'])}")
            print('  matriz de possibilidades (ideal / conservative / adverse net projections):')
            for row in planning['matriz_de_possibilidades']:
                nets = [p['apos_custos'] for p in row['projecoes']]
                print(f"    {row['ativo']}: qty projected={row['quantidade_projetada']} required={row['quantidade_requerida']} "
                      f"admissible={row['quantidade_admissivel']} net={nets}")
            db_path = app.path

        copy = root / 'backup' / 'strategos-backup.db'
        copy.parent.mkdir()
        backup(db_path, copy)
        with sqlite3.connect(copy) as db:
            check = db.execute('PRAGMA quick_check').fetchone()[0]
            tables = db.execute("SELECT COUNT(*) FROM sqlite_schema WHERE type='table'").fetchone()[0]
        print(f'  backup written; quick_check={check}; tables={tables}')


if __name__ == '__main__':
    math_core()
    messages()
    treasury()
    print('\nDemo finished. All inputs were synthetic.')
