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
from strategos.treasury_integration import IntegratedTreasury, Pricing, PriceCase
from test_treasury_domain import NOW, evidence, settings


def pricing(asset, *, proof=None):
    return Pricing('conta', asset, 1, proof or evidence('precos-' + asset),
                   Config('instrumento-' + asset, 1, D('.01'), 1000, D(1000)),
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
        from strategos.tariff_profile import PROFILE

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
            self.assertIsNone(reopened.tariff_profile('outra-sessao'))

    def message(self, kind, identifier, data, **refs):
        return dict(schema='strategos/1.2', id=identifier, tipo=kind, sessao='fixture',
                    criado_em=self.now.isoformat(), origem='sintetica', dados=data, **refs)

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
            scenario = dict(id='c', lado='compra', entrada=dict(minimo='10',maximo='10',unidade='BRL/acao'),
                            unidade='BRL/acao', condicoes=[], combinacao='ALL', estado='confirmado')
            plan = self.message('PLANO', f'plano-{asset}', dict(ativo=asset, revisao=1, principal='Fixture',
                                validade=(NOW + timedelta(hours=2)).isoformat(), cenarios=[scenario]),
                                plano_id=f'plano-{asset}')
            intent = self.message('INTENCAO', f'intencao-{asset}', dict(ativo=asset, lado='compra',
                                  quantidade=60, tipo_ordem='limitada', preco_limite='10',
                                  unidade='BRL/acao', cenario_id='c'), plano_id=f'plano-{asset}', revisao_base=1)
            self.assertTrue(self.apply(app, plan, intent).applied)

    def quote(self, app, asset='VALE3'):
        return app.quote(f'plano-{asset}', 1, 'c', selected=60, goal=D(24), operation=f'op-{asset}')

    def order(self, order_id='ordem', *, effect='abrir', side='compra', qty=60, intent='intencao-VALE3'):
        data = dict(acao='registrar', ativo='VALE3', lado=side, quantidade=qty, preco_limite='10',
                    unidade='BRL/acao', declaracao_operador='Fixture', horario=self.now.isoformat(),
                    posicao_id='posicao', operacao_id='op-VALE3', efeito_posicao=effect)
        if intent:
            data['intencao_id'] = intent
        return self.message('ORDEM', 'msg-' + order_id, data, ordem_id=order_id)

    def fill(self, order_id, identifier, qty, price, when=None):
        return self.message('FILL', identifier, dict(fill_id=identifier, quantidade=qty, preco=price,
                            unidade='BRL/acao', horario=(when or self.now).isoformat()), ordem_id=order_id)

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
            with self.assertRaisesRegex(TreasuryError, 'EVIDENCIA_SUPERADA'):
                app.authorize('obsoleto', 'intencao-VALE3', first, authorized=True)
            first = self.quote(app)
            with self.assertRaisesRegex(TreasuryError, 'COTACAO_DIVERGENTE'):
                app.authorize('forjado', 'intencao-VALE3', replace(first, allocation=Allocation(D(1), D(1), D(1))), authorized=True)
            other = self.quote(app, 'PETR4')
            app.authorize('ok', 'intencao-VALE3', first, authorized=True)
            with self.assertRaisesRegex(TreasuryError, 'SNAPSHOT_OBSOLETO'):
                app.authorize('stale', 'intencao-PETR4', other, authorized=True)
            with self.assertRaisesRegex(TreasuryError, 'PARTICIPACAO_INADMISSIVEL'):
                app.authorize('excede', 'intencao-PETR4', self.quote(app, 'PETR4'), authorized=True)
            self.assertEqual(self.quote(app, 'ITUB4').calculation.admissible_quantity, 40)
            self.assertEqual(len(app.summary().plans), 3)
        with self.assertRaisesRegex(TreasuryError, 'AUTORIDADE_FINANCEIRA_DUPLICADA'):
            with self.app('outra'):
                pass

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
            self.assertEqual(self.apply(app, fill).items[0].status, 'JA_APLICADO')
            self.assertEqual(app.summary(), settled)
        with self.assertRaisesRegex(ValueError, 'SESSAO_INTEGRADA'):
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
            app.settle('conciliar-entrada', 'f1', costs_complete=True, confirmed=True)
            self.assertNotIn('f1', app.summary().pending)
            for action in ('solicitar_cancelamento', 'cancelar'):
                self.now += timedelta(minutes=1)
                cancel = self.message('ORDEM', action, dict(acao=action, horario=self.now.isoformat(),
                                      declaracao_operador='Fixture'), ordem_id='ordem')
                self.assertTrue(self.apply(app, cancel).applied)
                expected = 40 if action == 'solicitar_cancelamento' else 0
                self.assertEqual(app.summary().financial.commitments[0].pending_quantity, expected)
            self.now += timedelta(minutes=1)
            self.assertTrue(self.apply(app, self.order('saida', effect='reduzir', side='venda', qty=10, intent=None),
                                       self.fill('saida', 'r1', 10, '9')).applied)
            waiting = app.summary()
            self.assertEqual(waiting.operations['posicoes'][0]['quantidade_aberta'], 10)
            self.assertEqual(waiting.financial.commitments[0].open_quantity, 20)
            self.assertIn('r1', waiting.pending)
            app.settle('conciliar-reducao', 'r1', costs_complete=True, eligible=True, confirmed=True)
            self.assertEqual(app.summary().financial.financial.risk.consumed, D(10))
            self.assertEqual(app.summary().financial.commitments[0].open_quantity, 10)
            self.now += timedelta(minutes=1)
            self.assertTrue(self.apply(app, self.order('saida2', effect='reduzir', side='venda', qty=10, intent=None),
                                       self.fill('saida2', 'r2', 10, '13')).applied)
            reported = self.message('ENCERRAMENTO_PL', 'pl', dict(quantidade=10, pl='30', base='apos_custos',
                                    horario=self.now.isoformat(), moeda='BRL', fill_id='r2'), posicao_id='posicao')
            self.assertTrue(self.apply(app, reported).applied)
            app.settle('conciliar-final', 'r2', costs_complete=True, report_id='pl', eligible=True, confirmed=True)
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
            raw = self.message('CALCULO_SOLICITACAO', 'calc', dict(cenario_id='c', modalidade='capital',
                               entrada='10', saida='11', saida_adversa='9', objetivo='24',
                               selecionada=60), plano_id='plano-VALE3', revisao_base=1)
            version = app.summary().financial.version
            self.assertTrue(self.apply(app, raw).applied)
            result = app.export_calculation('calc', 'retorno')['dados']
            self.assertEqual((result['requerida'], result['admissivel'], result['selecionada']), (30, 80, 60))
            self.assertIn(f'snapshot-{version}', result['configuracoes'])
            self.assertEqual(app.summary().financial.commitments, ())

    def test_price_unknown_and_correction_of_report_preserve_one_reduction(self):
        with self.app() as app:
            self.start(app)
            with self.assertRaisesRegex(TreasuryError, 'AUTORIZACAO_EXIGIDA'):
                app.authorize('ok', 'intencao-VALE3', self.quote(app))
            app.authorize('ok', 'intencao-VALE3', self.quote(app), authorized=True)
            self.assertTrue(self.apply(app, self.order()).applied)
            self.now += timedelta(minutes=1)
            self.assertTrue(self.apply(app, self.fill('ordem', 'entrada', 20, '10')).applied)
            app.settle('entrada', 'entrada', costs_complete=True, confirmed=True)
            data = dict(quantidade=20, pl='-5', base='apos_custos', horario=self.now.isoformat(), moeda='BRL')
            report = self.message('ENCERRAMENTO_PL', 'relato', data, posicao_id='posicao')
            self.assertTrue(self.apply(app, report).applied)
            app.settle('fechar', 'relato', costs_complete=False, report_id='relato', confirmed=True)
            initial = app.summary()
            self.assertIsNone(initial.financial.reconciliation.outcomes[0].exit_price)
            self.assertEqual(initial.financial.financial.risk.consumed, D(5))
            self.now += timedelta(minutes=1)
            correction = self.message('ENCERRAMENTO_PL', 'corrigido', {**data, 'pl': '-3'},
                                      posicao_id='posicao', corrige='relato')
            self.assertTrue(self.apply(app, correction).applied)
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
            increase = self.message('INTENCAO', 'mais', dict(ativo='VALE3', lado='compra',
                                    quantidade=10, tipo_ordem='limitada', preco_limite='10',
                                    unidade='BRL/acao', cenario_id='c'), plano_id='plano-VALE3', revisao_base=1)
            self.assertTrue(self.apply(app, increase).applied)
            app.authorize_increase('aumentar', 'ordem', 'mais',
                                   app.quote('plano-VALE3', 1, 'c', selected=10, operation='op-VALE3'), authorized=True)
            amended = self.message('ORDEM', 'alterada', dict(acao='alterar', quantidade=70,
                                   horario=self.now.isoformat(), declaracao_operador='fixture'), ordem_id='ordem')
            self.assertTrue(self.apply(app, amended).applied)
            self.assertNotIn('alterada', app.summary().pending)
            self.now += timedelta(minutes=1)
            occurred = self.now
            self.now += timedelta(minutes=1)
            canceled = self.message('ORDEM', 'cancelada', dict(acao='cancelar',
                                    horario=self.now.isoformat(), declaracao_operador='fixture'), ordem_id='ordem')
            self.assertTrue(self.apply(app, canceled).applied)
            self.now += timedelta(minutes=1)
            self.assertTrue(self.apply(app, self.fill('ordem', 'tardio', 10, '10', when=occurred)).applied)
            item = app.summary().financial.commitments[0]
            self.assertEqual((item.original_quantity, item.selected_quantity, item.pending_quantity,
                              item.open_quantity, item.opened.risk), (60, 70, 0, 10, D(10)))
            self.assertNotIn('FILL_APOS_CANCELAMENTO', item.violations)

    def test_corrected_exit_price_recalculates_loss_without_releasing_twice(self):
        with self.app() as app:
            self.start(app)
            app.authorize('ok', 'intencao-VALE3', self.quote(app), authorized=True)
            self.assertTrue(self.apply(app, self.order(), self.fill('ordem', 'entrada', 20, '10')).applied)
            app.settle('entrada', 'entrada', costs_complete=True, confirmed=True)
            self.now += timedelta(minutes=1)
            reduction = self.fill('saida', 'reducao', 10, '9')
            self.assertTrue(self.apply(app, self.order('saida', effect='reduzir', side='venda',
                                       qty=10, intent=None), reduction).applied)
            app.settle('saida', 'reducao', costs_complete=True, confirmed=True)
            self.now += timedelta(minutes=1)
            corrected = self.message('FILL', 'corrigida', {**reduction['dados'], 'preco': '9.5'},
                                     ordem_id='saida', corrige='reducao')
            self.assertTrue(self.apply(app, corrected).applied)
            self.assertIn('corrigida', app.summary().pending)
            app.settle('conferir', 'corrigida', costs_complete=True, confirmed=True)
            result = app.summary()
            self.assertEqual(result.financial.commitments[0].open_quantity, 10)
            self.assertEqual(result.financial.financial.risk.consumed, D(5))
            self.assertEqual(result.net, D(-5))
