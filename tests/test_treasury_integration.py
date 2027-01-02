from contextlib import closing
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from strategos import Config, Costs
from strategos.operations import Operations
from strategos.tax_provision import TaxPolicy
from strategos.treasury import Allocation, MoneyObservation, TreasuryError
from strategos.tariff_profile import PROFILE
from strategos.reconciliation import Reversal
from strategos.treasury_integration import IntegratedTreasury, Pricing, PriceCase
from test_treasury_domain import NOW, evidence, settings


def pricing(asset, *, proof=None):
    return Pricing('conta', asset, 1, proof or evidence('precos-' + asset),
                   Config('instrument-' + asset, 1, D('.01'), 1000, D(1000)),
                   Costs('custo-sintetico', D(0), D(0)),
                   PriceCase(D(10), D(12)), PriceCase(D(10), D(11)), PriceCase(D(10), D(9)),
                   D(10), 150, 150, D('.20'))


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.now = NOW

    def app(self, session='fixture'):
        return IntegratedTreasury(self.root, 'conta', session, clock=lambda: self.now)

    def test_opening_persists_only_explicit_tariff_profile(self):
        config = settings(id='fixture')
        equity = MoneyObservation(evidence('patrimonio'), D(2000))
        with self.app() as app:
            with self.assertRaises(TreasuryError):
                app.preview_opening(config, equity, tariff_profile='desconhecido')
            preview = app.preview_opening(config, equity, tariff_profile=PROFILE.id)
            self.assertIsNone(app.tariff_profile(config.id))
            app.confirm_opening(preview, authorized=True)
        with self.app() as reopened:
            self.assertEqual(reopened.tariff_profile(config.id), PROFILE.id)
            self.assertIsNone(reopened.tariff_profile('outra-session'))

    def message(self, kind, identifier, data, **refs):
        return dict(schema='strategos/1.2', id=identifier, type=kind, session='fixture',
                    created_at=self.now.isoformat(), origin='sintetica', data=data, **refs)

    def apply(self, app, *messages):
        return app.apply([json.dumps(item) for item in messages], authorized=True,
                         confirmed_ids=tuple(item['id'] for item in messages))

    def start(self, app, *, tariff_profile=None):
        config = settings(id='fixture')
        equity = MoneyObservation(evidence('patrimonio'), D(2000))
        if tariff_profile is None:
            app.open_session('abertura', config)
            app.observe('equity', equity=equity)
        else:
            app.confirm_opening(app.preview_opening(config, equity, tariff_profile=tariff_profile),
                                authorized=True)
        for asset in ('VALE3', 'PETR4', 'ITUB4'):
            app.publish_pricing(pricing(asset))
            scenario = dict(id='c', side='buy', entry=dict(minimum='10',maximum='10',unit='BRL/share'),
                            unit='BRL/share', conditions=[], combination='ALL', state='confirmed')
            plan = self.message('PLAN', f'plan-{asset}', dict(asset=asset, revision=1, primary='Fixture',
                                valid_until=(NOW + timedelta(hours=2)).isoformat(), scenarios=[scenario]),
                                plan_id=f'plan-{asset}')
            intent = self.message('INTENT', f'intencao-{asset}', dict(asset=asset, side='buy',
                                  quantity=60, order_type='limit', limit_price='10',
                                  unit='BRL/share', scenario_id='c'), plan_id=f'plan-{asset}', base_revision=1)
            self.assertTrue(self.apply(app, plan, intent).applied)

    def quote(self, app, asset='VALE3'):
        return app.quote(f'plan-{asset}', 1, 'c', selected=60, goal=D(24), operation=f'op-{asset}')

    def order(self, order_id='ordem', *, effect='open', side='buy', qty=60, intent='intencao-VALE3'):
        data = dict(action='register', asset='VALE3', side=side, quantity=qty, limit_price='10',
                    unit='BRL/share', operator_declaration='Fixture', timestamp=self.now.isoformat(),
                    position_id='posicao', operation_id='op-VALE3', position_effect=effect)
        if intent:
            data['intent_id'] = intent
        return self.message('ORDER', 'msg-' + order_id, data, order_id=order_id)

    def fill(self, order_id, identifier, qty, price, when=None):
        return self.message('FILL', identifier, dict(fill_id=identifier, quantity=qty, price=price,
                            unit='BRL/share', timestamp=(when or self.now).isoformat()), order_id=order_id)

    def test_three_assets_shared_quote_and_replaced_evidence(self):
        with self.app() as app:
            self.start(app)
            first = self.quote(app)
            self.assertEqual((first.calculation.required_quantity, first.calculation.admissible_quantity,
                              first.calculation.selected_quantity), (30, 80, 60))
            self.assertEqual(first.allocation, Allocation(D(60), D(600), D(600)))
            self.assertEqual(app.summary().financial.financial.risk.free, D(100))
            self.now += timedelta(minutes=1)
            proof = replace(evidence('novo'), observed_at=self.now, recorded_at=self.now)
            app.publish_pricing(pricing('VALE3', proof=proof))
            with self.assertRaisesRegex(TreasuryError, 'SUPERSEDED_EVIDENCE'):
                app.authorize('obsoleto', 'intencao-VALE3', first, authorized=True)
            first = self.quote(app)
            with self.assertRaisesRegex(TreasuryError, 'QUOTE_MISMATCH'):
                app.authorize('forjado', 'intencao-VALE3', replace(first, allocation=Allocation(D(1), D(1), D(1))), authorized=True)
            other = self.quote(app, 'PETR4')
            app.authorize('ok', 'intencao-VALE3', first, authorized=True)
            with self.assertRaisesRegex(TreasuryError, 'OBSOLETE_SNAPSHOT'):
                app.authorize('stale', 'intencao-PETR4', other, authorized=True)
            with self.assertRaisesRegex(TreasuryError, 'INADMISSIBLE_PARTICIPATION'):
                app.authorize('excede', 'intencao-PETR4', self.quote(app, 'PETR4'), authorized=True)
            self.assertEqual(self.quote(app, 'ITUB4').calculation.admissible_quantity, 40)
            self.assertEqual(len(app.summary().plans), 3)
        with self.assertRaisesRegex(TreasuryError, 'DUPLICATE_FINANCIAL_AUTHORITY'):
            with self.app('outra'):
                pass

    def test_expired_price_evidence_blocks_quote_instead_of_reusing_saved_price(self):
        with self.app() as app:
            self.start(app)
            expires = self.now + timedelta(minutes=1)
            proof = replace(evidence('precos-expiram', valid_until=expires),
                            observed_at=self.now, recorded_at=self.now)
            app.publish_pricing(pricing('VALE3', proof=proof))
            self.now = expires + timedelta(seconds=1)
            quote = self.quote(app)

        self.assertIn('EVIDENCE_UNAVAILABLE', quote.reasons)
        self.assertIsNone(quote.calculation)
        self.assertIsNone(quote.allocation)
        self.assertEqual(quote.scenarios, ())

    def test_one_transaction_rollback_and_repeat(self):
        with self.app() as app:
            self.start(app)
            app.authorize('ok', 'intencao-VALE3', self.quote(app), authorized=True)
            self.assertTrue(self.apply(app, self.order()).applied)
            now = NOW + timedelta(minutes=1)
            self.now = now
            fill = self.fill('ordem', 'f1', 20, '10')
            before = app.summary()
            with closing(sqlite3.connect(app.path)) as fault, fault:
                fault.execute("""CREATE TRIGGER falha_vinculo BEFORE INSERT ON integration_facts
                                 BEGIN SELECT RAISE(ABORT, 'fixture'); END""")
            with self.assertRaises(sqlite3.IntegrityError):
                self.apply(app, fill)
            self.assertEqual(app.summary(), before)
            with closing(sqlite3.connect(app.path)) as fault, fault:
                fault.execute('DROP TRIGGER falha_vinculo')
            self.assertTrue(self.apply(app, fill).applied)
            settled = app.summary()
            self.assertEqual(settled.financial.commitments[0].open_quantity, 20)
            self.assertIn('f1', settled.pending)
        with self.app() as app:
            self.assertEqual(self.apply(app, fill).items[0].status, 'ALREADY_APPLIED')
            self.assertEqual(app.summary(), settled)
        with self.assertRaisesRegex(ValueError, 'INTEGRATED_SESSION'):
            with Operations(self.root / 'strategos.db', 'fixture'):
                pass

    def test_full_session_cancellation_unreconciled_loss_and_pl_link(self):
        with self.app() as app:
            self.start(app)
            app.set_policy('tax', TaxPolicy('tax', 'v1', 'conta', NOW.date().replace(day=1), D('.20'), (), (), True))
            quote = self.quote(app)
            authorization = app.authorize('ok', 'intencao-VALE3', quote, authorized=True)
            self.assertEqual(app.authorize('ok', 'intencao-VALE3', quote, authorized=True), authorization)
            self.assertTrue(self.apply(app, self.order()).applied)
            self.now += timedelta(minutes=1)
            self.assertTrue(self.apply(app, self.fill('ordem', 'f1', 20, '10')).applied)
            app.settle('conciliar-entry', 'f1', costs_complete=True, confirmed=True)
            self.assertNotIn('f1', app.summary().pending)
            with self.assertRaisesRegex(TreasuryError, 'NO_RECONCILIATION_CHANGES'):
                app.settle('conciliar-entry-noop', 'f1', costs_complete=True, confirmed=True)
            for action in ('request_cancel', 'cancel'):
                self.now += timedelta(minutes=1)
                cancel = self.message('ORDER', action, dict(action=action, timestamp=self.now.isoformat(),
                                      operator_declaration='Fixture'), order_id='ordem')
                self.assertTrue(self.apply(app, cancel).applied)
                expected = 40 if action == 'request_cancel' else 0
                self.assertEqual(app.summary().financial.commitments[0].pending_quantity, expected)
            self.now += timedelta(minutes=1)
            self.assertTrue(self.apply(app, self.order('exit', effect='reduce', side='sell', qty=10, intent=None),
                                       self.fill('exit', 'r1', 10, '9')).applied)
            waiting = app.summary()
            self.assertEqual(waiting.operations['positions'][0]['open_quantity'], 10)
            self.assertEqual(waiting.financial.commitments[0].open_quantity, 20)
            self.assertIn('r1', waiting.pending)
            app.settle('conciliar-reducao', 'r1', costs_complete=True, eligible=True, confirmed=True)
            self.assertEqual(app.summary().financial.financial.risk.consumed, D(10))
            self.assertEqual(app.summary().financial.commitments[0].open_quantity, 10)
            self.now += timedelta(minutes=1)
            self.assertTrue(self.apply(app, self.order('saida2', effect='reduce', side='sell', qty=10, intent=None),
                                       self.fill('saida2', 'r2', 10, '13')).applied)
            reported = self.message('CLOSE_PNL', 'pnl', dict(quantity=10, pnl='30', base='after_costs',
                                    timestamp=self.now.isoformat(), currency='BRL', fill_id='r2'), position_id='posicao')
            self.assertTrue(self.apply(app, reported).applied)
            app.settle('conciliar-final', 'r2', costs_complete=True, report_id='pnl', eligible=True, confirmed=True)
            result = app.summary()
            self.assertEqual(result.financial.commitments[0].open_quantity, 0)
            self.assertEqual(result.financial.financial.risk.consumed, D(10))
            self.assertEqual(result.net, D(20))
            self.assertEqual(result.target_today.for_target, D(16))
            self.assertEqual(len(result.financial.reconciliation.outcomes), 2)
        with self.app() as app:
            self.assertEqual(app.summary(), result)

    def test_existing_wire_calculation_uses_local_profile_without_reserving(self):
        with self.app() as app:
            self.start(app)
            raw = self.message('CALCULATION_REQUEST', 'calc', dict(scenario_id='c', calculation_mode='capital',
                               entry='10', exit='11', adverse_exit='9', objective='24',
                               selected=60), plan_id='plan-VALE3', base_revision=1)
            version = app.summary().financial.version
            self.assertTrue(self.apply(app, raw).applied)
            result = app.export_calculation('calc', 'retorno')['data']
            self.assertEqual((result['required'], result['admissible'], result['selected']), (30, 80, 60))
            self.assertIn(f'snapshot-{version}', result['configurations'])
            self.assertEqual(app.summary().financial.commitments, ())

    def test_price_unknown_and_correction_of_report_preserve_one_reduction(self):
        with self.app() as app:
            self.start(app)
            with self.assertRaisesRegex(TreasuryError, 'AUTHORIZATION_REQUIRED'):
                app.authorize('ok', 'intencao-VALE3', self.quote(app))
            app.authorize('ok', 'intencao-VALE3', self.quote(app), authorized=True)
            self.assertTrue(self.apply(app, self.order()).applied)
            self.now += timedelta(minutes=1)
            self.assertTrue(self.apply(app, self.fill('ordem', 'entry', 20, '10')).applied)
            app.settle('entry', 'entry', costs_complete=True, confirmed=True)
            data = dict(quantity=20, pnl='-5', base='after_costs', timestamp=self.now.isoformat(), currency='BRL')
            report = self.message('CLOSE_PNL', 'relato', data, position_id='posicao')
            self.assertTrue(self.apply(app, report).applied)
            app.settle('fechar', 'relato', costs_complete=False, report_id='relato', confirmed=True)
            initial = app.summary()
            self.assertIsNone(initial.financial.reconciliation.outcomes[0].exit_price)
            self.assertEqual(initial.financial.financial.risk.consumed, D(5))
            self.now += timedelta(minutes=1)
            correction = self.message('CLOSE_PNL', 'corrigido', {**data, 'pnl': '-3'},
                                      position_id='posicao', corrects='relato')
            self.assertTrue(self.apply(app, correction).applied)
            self.assertTrue(any(isinstance(row, Reversal)
                                for row in app.summary().financial.reconciliation.history))
            self.assertIsNone(app.summary().net)
            app.settle('reconciliar', 'corrigido', costs_complete=False, report_id='corrigido', confirmed=True)
            final = app.summary()
            self.assertEqual(final.financial.financial.risk.consumed, D(3))
            self.assertEqual(final.financial.commitments[0].open_quantity, 0)
            self.assertEqual(len(final.financial.reconciliation.outcomes), 1)

    def test_increase_order_and_late_fill_use_authorized_terms(self):
        with self.app() as app:
            self.start(app)
            app.authorize('ok', 'intencao-VALE3', self.quote(app), authorized=True)
            self.assertTrue(self.apply(app, self.order()).applied)
            self.now += timedelta(minutes=1)
            increase = self.message('INTENT', 'mais', dict(asset='VALE3', side='buy',
                                    quantity=10, order_type='limit', limit_price='10',
                                    unit='BRL/share', scenario_id='c'), plan_id='plan-VALE3', base_revision=1)
            self.assertTrue(self.apply(app, increase).applied)
            app.authorize_increase('increase', 'ordem', 'mais',
                                   app.quote('plan-VALE3', 1, 'c', selected=10, operation='op-VALE3'), authorized=True)
            amended = self.message('ORDER', 'alterada', dict(action='amend', quantity=70,
                                   timestamp=self.now.isoformat(), operator_declaration='fixture'), order_id='ordem')
            self.assertTrue(self.apply(app, amended).applied)
            self.assertNotIn('alterada', app.summary().pending)
            self.now += timedelta(minutes=1)
            occurred = self.now
            self.now += timedelta(minutes=1)
            canceled = self.message('ORDER', 'cancelada', dict(action='cancel',
                                    timestamp=self.now.isoformat(), operator_declaration='fixture'), order_id='ordem')
            self.assertTrue(self.apply(app, canceled).applied)
            self.now += timedelta(minutes=1)
            self.assertTrue(self.apply(app, self.fill('ordem', 'tardio', 10, '10', when=occurred)).applied)
            item = app.summary().financial.commitments[0]
            self.assertEqual((item.original_quantity, item.selected_quantity, item.pending_quantity,
                              item.open_quantity, item.opened.risk), (60, 70, 0, 10, D(10)))
            self.assertNotIn('FILL_AFTER_CANCEL', item.violations)

    def test_corrected_exit_price_recalculates_loss_without_releasing_twice(self):
        with self.app() as app:
            self.start(app)
            app.authorize('ok', 'intencao-VALE3', self.quote(app), authorized=True)
            self.assertTrue(self.apply(app, self.order(), self.fill('ordem', 'entry', 20, '10')).applied)
            app.settle('entry', 'entry', costs_complete=True, confirmed=True)
            self.now += timedelta(minutes=1)
            reduction = self.fill('exit', 'reducao', 10, '9')
            self.assertTrue(self.apply(app, self.order('exit', effect='reduce', side='sell',
                                       qty=10, intent=None), reduction).applied)
            app.settle('exit', 'reducao', costs_complete=True, confirmed=True)
            self.now += timedelta(minutes=1)
            corrected = self.message('FILL', 'corrigida', {**reduction['data'], 'price': '9.5'},
                                     order_id='exit', corrects='reducao')
            self.assertTrue(self.apply(app, corrected).applied)
            self.assertTrue(any(isinstance(row, Reversal)
                                for row in app.summary().financial.reconciliation.history))
            self.assertIn('corrigida', app.summary().pending)
            app.settle('conferir', 'corrigida', costs_complete=True, confirmed=True)
            result = app.summary()
            self.assertEqual(result.financial.commitments[0].open_quantity, 10)
            self.assertEqual(result.financial.financial.risk.consumed, D(5))
            self.assertEqual(result.net, D(-5))
