import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
import unittest

import test_treasury_integration as fixtures
from strategos.treasury import TreasuryError


class ConsolidationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.IntegrationTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def test_geometry_history_reopen_and_expiry(self):
        f = self.fixture
        with f.app() as app:
            f.start(app)
            for event, target in (('geo1', '11'), ('geo2', '12')):
                app.save_geometry(event, 'VALE3', 'plan-VALE3', 1, 'c',
                                  fixtures.D(10), fixtures.D(target), source='operator',
                                  observed_at=f.now, valid_until=f.now + timedelta(minutes=2))
            self.assertEqual(app.geometry_history()[('VALE3', 'plan-VALE3', 1, 'c')][-1].target, fixtures.D(12))
        with f.app() as app:
            history = app.geometry_history()
            rows = history[('VALE3', 'plan-VALE3', 1, 'c')]
            self.assertEqual([row.target for row in rows], [fixtures.D(11), fixtures.D(12)])
            self.assertNotIn(('VALE3', 'plan-VALE3', 2, 'c'), history)
            revision = f.message('REVISION', 'rev2', {'reason': 'Update', 'primary': 'New hypothesis',
                                 'valid_until': (f.now + timedelta(hours=1)).isoformat()},
                                 plan_id='plan-VALE3', base_revision=1)
            self.assertTrue(f.apply(app, revision).applied)
            with self.assertRaisesRegex(TreasuryError, 'GEOMETRY_REVISION_MISMATCH'):
                app.save_geometry('antiga', 'VALE3', 'plan-VALE3', 1, 'c',
                                  fixtures.D(10), fixtures.D(11), source='operator',
                                  observed_at=f.now, valid_until=f.now + timedelta(minutes=2))
            self.assertNotIn(('VALE3', 'plan-VALE3', 2, 'c'), app.geometry_history())
            f.now += timedelta(minutes=2)
            self.assertFalse(rows[-1].valid_at(f.now))

    def intent(self, app, name, quantity=10):
        f = self.fixture
        intent = f.message('INTENT', name, dict(asset='VALE3', side='buy', quantity=quantity,
                           order_type='limit', limit_price='10', unit='BRL/share', scenario_id='c'),
                           plan_id='plan-VALE3', base_revision=1)
        self.assertTrue(f.apply(app, intent).applied)
        return app.quote('plan-VALE3', 1, 'c', selected=quantity, operation='op-VALE3')

    def test_two_pending_positions_block_third_after_restart_and_cancel_restores_unused_slot(self):
        f = self.fixture
        with f.app() as app:
            f.start(app)
            for name in ('a', 'b'):
                app.authorize('autorizar-' + name, name, self.intent(app, name), authorized=True)
        with f.app() as app:
            quote = self.intent(app, 'c')
            with self.assertRaisesRegex(TreasuryError, 'DAILY_POSITION_LIMIT'):
                app.authorize('autorizar-c', 'c', quote, authorized=True)
            self.assertTrue(f.apply(app, f.order(qty=10, intent='a')).applied)
            cancel = f.message('ORDER', 'cancel', dict(action='cancel', timestamp=f.now.isoformat(),
                               operator_declaration='Fixture'), order_id='ordem')
            self.assertTrue(f.apply(app, cancel).applied)
            app.authorize('autorizar-c', 'c', app.quote('plan-VALE3', 1, 'c', selected=10), authorized=True)

    def test_partials_addition_reentry_inversion_and_preserved_violation(self):
        f = self.fixture
        with f.app() as app:
            f.start(app)
            app.authorize('autorizar-a', 'a', self.intent(app, 'a'), authorized=True)
            self.assertTrue(f.apply(app, f.order(qty=10, intent='a'), f.fill('ordem', 'a1', 4, '10'),
                                    f.fill('ordem', 'a2', 6, '10')).applied)
            for event in ('a1', 'a2'):
                app.settle('settle-' + event, event, costs_complete=True, confirmed=True)
            f.now += timedelta(minutes=1)
            second = self.intent(app, 'b')
            app.authorize('autorizar-b', 'b', second, authorized=True)
            app.authorize('adicao', 'adicao', self.intent(app, 'adicao', 5), authorized=True,
                          position_id='posicao')
            self.assertTrue(f.apply(app, f.order('adicional', effect='increase', qty=5, intent='adicao'),
                                    f.fill('adicional', 'mais', 5, '10')).applied)
            app.settle('settle-mais', 'mais', costs_complete=True, confirmed=True)
            with self.assertRaisesRegex(TreasuryError, 'DAILY_POSITION_LIMIT'):
                app.authorize('reentrada-antecipada', 'c', self.intent(app, 'c'), authorized=True)
            f.now += timedelta(minutes=1)
            self.assertTrue(f.apply(app, f.order('exit', effect='reduce', side='sell', qty=15, intent=None),
                                    f.fill('exit', 'zerou', 15, '10')).applied)
            app.settle('settle-exit', 'zerou', costs_complete=True, confirmed=True)
            f.now += timedelta(minutes=1)
            reentry = f.order('reentrada', qty=10, intent='b')
            reentry['data']['position_id'] = 'posicao-reentrada'
            self.assertTrue(f.apply(app, reentry, f.fill('reentrada', 'b1', 10, '10')).applied)
            app.settle('settle-b1', 'b1', costs_complete=True, confirmed=True)
            f.now += timedelta(minutes=1)
            with self.assertRaisesRegex(TreasuryError, 'DAILY_POSITION_LIMIT'):
                app.authorize('terceira', 'c', app.quote('plan-VALE3', 1, 'c', selected=10), authorized=True)
            exit_order = f.order('fim-b', effect='reduce', side='sell', qty=10, intent=None)
            exit_order['data']['position_id'] = 'posicao-reentrada'
            self.assertTrue(f.apply(app, exit_order, f.fill('fim-b', 'b2', 10, '10')).applied)
            app.settle('settle-b2', 'b2', costs_complete=True, confirmed=True)
            f.now += timedelta(minutes=1)
            inversion = f.order('inversao', side='sell', qty=7, intent=None)
            inversion['data'].update(position_id='posicao-invertida', operation_id='op-invertida')
            self.assertTrue(f.apply(app, inversion, f.fill('inversao', 'externa', 7, '10')).applied)
        with f.app() as app:
            operations = app.export_state('auditar', asset='VALE3')['data']['operational']
            violations = [item['message']['id'] for item in operations['events']
                          if 'DAILY_POSITION_LIMIT' in item['pending']]
            self.assertEqual(violations, ['externa'])
            self.assertTrue(any(row['position_id'] == 'posicao-invertida' and row['open_quantity'] == 7
                                for row in operations['positions']))

    def test_concurrent_authorizations_cannot_share_last_slot(self):
        f = self.fixture
        with f.app() as app:
            f.start(app)
            app.authorize('primeira', 'a', self.intent(app, 'a'), authorized=True)
            self.intent(app, 'b')
            self.intent(app, 'c')
        barrier = Barrier(2, timeout=8)

        def compete(intent):
            with f.app() as app:
                def latest():
                    return app.quote('plan-VALE3', 1, 'c', selected=10)
                quote = latest()
                barrier.wait()
                try:
                    app.authorize(intent, intent, quote, authorized=True)
                except TreasuryError as error:
                    if error.code != 'OBSOLETE_SNAPSHOT':
                        raise
                    try:
                        app.authorize(intent, intent, latest(), authorized=True)
                    except TreasuryError as retry:
                        return retry.code
                    self.fail('The retry occupied the third slot.')
                return 'APPROVED'

        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertCountEqual(executor.map(compete, ('b', 'c')), ('APPROVED', 'DAILY_POSITION_LIMIT'))
