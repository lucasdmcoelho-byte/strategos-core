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
                app.save_geometry(event, 'VALE3', 'plano-VALE3', 1, 'c',
                                  fixtures.D(10), fixtures.D(target), source='operador',
                                  observed_at=f.now, valid_until=f.now + timedelta(minutes=2))
            self.assertEqual(app.geometry_history()[('VALE3', 'plano-VALE3', 1, 'c')][-1].target, fixtures.D(12))
        with f.app() as app:
            history = app.geometry_history()
            rows = history[('VALE3', 'plano-VALE3', 1, 'c')]
            self.assertEqual([row.target for row in rows], [fixtures.D(11), fixtures.D(12)])
            self.assertNotIn(('VALE3', 'plano-VALE3', 2, 'c'), history)
            revision = f.message('REVISAO', 'rev2', {'motivo': 'Atualização', 'principal': 'Nova hipótese',
                                 'validade': (f.now + timedelta(hours=1)).isoformat()},
                                 plano_id='plano-VALE3', revisao_base=1)
            self.assertTrue(f.apply(app, revision).applied)
            with self.assertRaisesRegex(TreasuryError, 'GEOMETRIA_REVISAO_DIVERGENTE'):
                app.save_geometry('antiga', 'VALE3', 'plano-VALE3', 1, 'c',
                                  fixtures.D(10), fixtures.D(11), source='operador',
                                  observed_at=f.now, valid_until=f.now + timedelta(minutes=2))
            self.assertNotIn(('VALE3', 'plano-VALE3', 2, 'c'), app.geometry_history())
            f.now += timedelta(minutes=2)
            self.assertFalse(rows[-1].valid_at(f.now))

    def intent(self, app, name, quantity=10):
        f = self.fixture
        intent = f.message('INTENCAO', name, dict(ativo='VALE3', lado='compra', quantidade=quantity,
                           tipo_ordem='limitada', preco_limite='10', unidade='BRL/acao', cenario_id='c'),
                           plano_id='plano-VALE3', revisao_base=1)
        self.assertTrue(f.apply(app, intent).applied)
        return app.quote('plano-VALE3', 1, 'c', selected=quantity, operation='op-VALE3')

    def test_two_pending_positions_block_third_after_restart_and_cancel_restores_unused_slot(self):
        f = self.fixture
        with f.app() as app:
            f.start(app)
            for name in ('a', 'b'):
                app.authorize('autorizar-' + name, name, self.intent(app, name), authorized=True)
        with f.app() as app:
            quote = self.intent(app, 'c')
            with self.assertRaisesRegex(TreasuryError, 'LIMITE_POSICOES_DIA'):
                app.authorize('autorizar-c', 'c', quote, authorized=True)
            self.assertTrue(f.apply(app, f.order(qty=10, intent='a')).applied)
            cancel = f.message('ORDEM', 'cancelar', dict(acao='cancelar', horario=f.now.isoformat(),
                               declaracao_operador='Fixture'), ordem_id='ordem')
            self.assertTrue(f.apply(app, cancel).applied)
            app.authorize('autorizar-c', 'c', app.quote('plano-VALE3', 1, 'c', selected=10), authorized=True)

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
            self.assertTrue(f.apply(app, f.order('adicional', effect='aumentar', qty=5, intent='adicao'),
                                    f.fill('adicional', 'mais', 5, '10')).applied)
            app.settle('settle-mais', 'mais', costs_complete=True, confirmed=True)
            with self.assertRaisesRegex(TreasuryError, 'LIMITE_POSICOES_DIA'):
                app.authorize('reentrada-antecipada', 'c', self.intent(app, 'c'), authorized=True)
            f.now += timedelta(minutes=1)
            self.assertTrue(f.apply(app, f.order('saida', effect='reduzir', side='venda', qty=15, intent=None),
                                    f.fill('saida', 'zerou', 15, '10')).applied)
            app.settle('settle-saida', 'zerou', costs_complete=True, confirmed=True)
            f.now += timedelta(minutes=1)
            reentry = f.order('reentrada', qty=10, intent='b')
            reentry['dados']['posicao_id'] = 'posicao-reentrada'
            self.assertTrue(f.apply(app, reentry, f.fill('reentrada', 'b1', 10, '10')).applied)
            app.settle('settle-b1', 'b1', costs_complete=True, confirmed=True)
            f.now += timedelta(minutes=1)
            with self.assertRaisesRegex(TreasuryError, 'LIMITE_POSICOES_DIA'):
                app.authorize('terceira', 'c', app.quote('plano-VALE3', 1, 'c', selected=10), authorized=True)
            exit_order = f.order('fim-b', effect='reduzir', side='venda', qty=10, intent=None)
            exit_order['dados']['posicao_id'] = 'posicao-reentrada'
            self.assertTrue(f.apply(app, exit_order, f.fill('fim-b', 'b2', 10, '10')).applied)
            app.settle('settle-b2', 'b2', costs_complete=True, confirmed=True)
            f.now += timedelta(minutes=1)
            inversion = f.order('inversao', side='venda', qty=7, intent=None)
            inversion['dados'].update(posicao_id='posicao-invertida', operacao_id='op-invertida')
            self.assertTrue(f.apply(app, inversion, f.fill('inversao', 'externa', 7, '10')).applied)
        with f.app() as app:
            operations = app.export_state('auditar', ativo='VALE3')['dados']['operacional']
            violations = [item['mensagem']['id'] for item in operations['eventos']
                          if 'LIMITE_POSICOES_DIA' in item['pendencias']]
            self.assertEqual(violations, ['externa'])
            self.assertTrue(any(row['posicao_id'] == 'posicao-invertida' and row['quantidade_aberta'] == 7
                                for row in operations['posicoes']))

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
                    return app.quote('plano-VALE3', 1, 'c', selected=10)
                quote = latest()
                barrier.wait()
                try:
                    app.authorize(intent, intent, quote, authorized=True)
                except TreasuryError as error:
                    if error.code != 'SNAPSHOT_OBSOLETO':
                        raise
                    try:
                        app.authorize(intent, intent, latest(), authorized=True)
                    except TreasuryError as retry:
                        return retry.code
                    self.fail('A repetição ocupou a terceira vaga.')
                return 'APROVADA'

        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertCountEqual(executor.map(compete, ('b', 'c')), ('APROVADA', 'LIMITE_POSICOES_DIA'))
