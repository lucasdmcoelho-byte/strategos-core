"""Synthetic operational journal acceptance cases."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from strategos.operations import Operations
from strategos.communication import validate


NOW = '2026-12-10T17:00:00-03:00'
SESSION = 'operacoes-teste'


def at(hour):
    return f'2026-12-10T{hour}:00-03:00'


def packet(kind, identifier, data, **refs):
    return dict(schema='strategos/1.2', id=identifier, tipo=kind, sessao=SESSION,
                criado_em=NOW, origem='fixture', dados=data, **refs)


def order(identifier, position='pos-1', *, effect='abrir', side='compra', hour='10:00', qty=100,
          intent=None):
    data = dict(acao='registrar', ativo='VALE3', lado=side, quantidade=qty, preco_limite='10.20',
                unidade='BRL/acao', declaracao_operador='Fato sintético', horario=at(hour),
                posicao_id=position, operacao_id='operacao-1', efeito_posicao=effect)
    if intent is not None:
        data['intencao_id'] = intent
    return packet('ORDEM', 'msg-' + identifier, data, ordem_id=identifier)


def change(order_id, action, hour, **fields):
    return packet('ORDEM', 'msg-' + action, dict(acao=action, declaracao_operador='Fato sintético',
                                                horario=at(hour), **fields), ordem_id=order_id)


def fill(order_id, fill_id, qty, price, hour):
    return packet('FILL', 'msg-' + fill_id, dict(fill_id=fill_id, quantidade=qty, preco=price,
                                               unidade='BRL/acao', horario=at(hour)), ordem_id=order_id)


def closing(identifier, qty, hour, **fields):
    return packet('ENCERRAMENTO_PL', identifier, dict(quantidade=qty, pl='7.50', base='apos_custos',
                                                      horario=at(hour), moeda='BRL', **fields),
                  posicao_id='pos-1')


def apply(app, *events, confirm=True):
    preview = app.preview([json.dumps(event) for event in events], now=NOW)
    ids = tuple(event['id'] for event in events) if confirm else ()
    return app.apply(preview, authorized=True, confirmed_ids=ids, now=NOW)


class OperationsTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'operations.db'

    def state(self, app, **selectors):
        exported = app.export_state('export', now=NOW, detalhado=True, **selectors)
        self.assertEqual(validate(json.dumps(exported)), exported)
        return exported['dados']['operacional']

    def test_order_fill_add_reduce_and_close_by_reported_pl(self):
        with Operations(self.path, SESSION) as app:
            self.assertFalse(apply(app, order('o1'), confirm=False).applied)
            self.assertTrue(apply(app, order('o1')).applied)
            self.assertEqual(self.state(app)['posicoes'], [])
            self.assertTrue(apply(app, fill('o1', 'f1', 50, '10.00', '10:01')).applied)
            part = self.state(app)
            self.assertEqual(part['ordens'][0]['estado'], 'PARCIAL')
            self.assertEqual(part['ordens'][0]['quantidade_pendente'], 50)
            self.assertTrue(apply(app, fill('o1', 'f2', 50, '10.10', '10:02')).applied)
            self.assertEqual(self.state(app)['posicoes'][0]['preco_medio_bruto_entradas'], '10.05000000')
            self.assertTrue(apply(app, order('o2', effect='aumentar', hour='10:03', qty=50),
                                  fill('o2', 'f3', 50, '10.20', '10:04')).applied)
            self.assertTrue(apply(app, order('o3', effect='reduzir', side='venda', hour='10:05', qty=50),
                                  fill('o3', 'f4', 50, '10.50', '10:06')).applied)
            self.assertTrue(apply(app, closing('anotacao', 50, '10:07', fill_id='f4')).applied)
            position = self.state(app)['posicoes'][0]
            self.assertEqual(position['quantidade_aberta'], 100)
            self.assertIsNone(position['preco_medio_remanescente'])
            self.assertTrue(apply(app, closing('sem-preco', 100, '10:08')).applied)
            final = self.state(app)
            self.assertEqual(final['posicoes'][0]['quantidade_aberta'], 0)
            self.assertEqual(final['posicoes'][0]['estado'], 'ENCERRADA')
            self.assertIsNone(final['posicoes'][0]['resultados_informados'][-1]['preco_saida'])
        with Operations(self.path, SESSION) as app:
            self.assertEqual(self.state(app), final)

    def test_cancel_request_confirm_and_late_fill_rebuild_timeline(self):
        with Operations(self.path, SESSION) as app:
            self.assertTrue(apply(app, order('o1')).applied)
            self.assertTrue(apply(app, change('o1', 'solicitar_cancelamento', '10:05')).applied)
            self.assertEqual(self.state(app)['ordens'][0]['quantidade_pendente'], 100)
            self.assertTrue(apply(app, change('o1', 'cancelar', '10:06')).applied)
            late = fill('o1', 'antes', 30, '10.00', '10:04')
            self.assertTrue(apply(app, late).applied)
            self.assertTrue(apply(app, fill('o1', 'depois', 90, '10.30', '10:07')).applied)
            snapshot = self.state(app)
            current = snapshot['ordens'][0]
            self.assertEqual((current['estado'], current['quantidade_pendente'],
                              current['quantidade_executada']), ('CANCELADA', 0, 120))
            issues = {event['mensagem']['id']: event['pendencias'] for event in snapshot['eventos']}
            self.assertEqual(issues['msg-antes'], [])
            self.assertIn('EXECUCAO_APOS_CANCELAMENTO', issues['msg-depois'])
            self.assertIn('EXECUCAO_ACIMA_DA_ORDEM', issues['msg-depois'])
            self.assertIn('PRECO_FORA_DO_LIMITE_DA_ORDEM', issues['msg-depois'])
            self.assertEqual(apply(app, late).items[0].status, 'JA_APLICADO')
            conflict = late | {'id': 'id-alternativo'}
            self.assertEqual(apply(app, conflict).items[0].code, 'CONFLITO_DE_EVENTO')

    def test_amendment_confirmation_and_correction_preserve_original(self):
        with Operations(self.path, SESSION) as app:
            old_fill = fill('o1', 'f1', 35, '10.00', '10:03')
            self.assertTrue(apply(app, order('o1'), old_fill).applied)
            self.assertTrue(apply(app, change('o1', 'alterar', '10:04', quantidade=80)).applied)
            self.assertEqual(self.state(app)['ordens'][0]['quantidade_pendente'], 45)
            corrected = old_fill | {'id': 'correcao', 'corrige': old_fill['id'],
                                    'dados': old_fill['dados'] | {'quantidade': 40}}
            self.assertTrue(apply(app, corrected).applied)
            summary = self.state(app)
            self.assertEqual(summary['ordens'][0]['quantidade_pendente'], 40)
            self.assertEqual(summary['posicoes'][0]['quantidade_aberta'], 40)
            self.assertIn(old_fill, [row['mensagem'] for row in summary['eventos']])
            self.assertEqual(apply(app, corrected | {'id': 'outra-correcao'}).items[0].code,
                             'CORRECAO_DESATUALIZADA')

    def test_intent_calculation_and_fill_quantities_are_distinct(self):
        fixtures = Path(__file__).resolve().parents[0] / 'fixtures/comunicacao/IDA_E_VOLTA.json'
        plan = json.loads(fixtures.read_text(encoding='utf-8'))['plano']
        plan.update(sessao=SESSION, criado_em=at('09:00'))
        plan['dados'].update(ativo='VALE3', validade=at('18:00'))
        scenario = plan['dados']['cenarios'][0]['id']
        refs = dict(plano_id=plan['plano_id'], revisao_base=1)
        with Operations(self.path, SESSION, synthetic_calculator=True) as app:
            self.assertTrue(apply(app, plan).applied)
            calculation = packet('CALCULO_SOLICITACAO', 'calc', dict(cenario_id=scenario, modalidade='capital',
                                 entrada='10', saida='10.05', saida_adversa='9.95', objetivo='25',
                                 selecionada=500), **refs)
            intention = packet('INTENCAO', 'intencao', dict(ativo='VALE3', lado='compra', quantidade=500,
                               tipo_ordem='limitada', preco_limite='10.20', unidade='BRL/acao',
                               cenario_id=scenario, calculo_id='calc'), **refs)
            calculation['criado_em'] = at('09:15')
            intention['criado_em'] = at('09:30')
            self.assertTrue(apply(app, calculation, intention).applied)
            self.assertEqual(self.state(app)['ordens'], [])
            self.assertTrue(apply(app, order('o1', qty=500, intent='intencao'),
                                  fill('o1', 'f1', 450, '10.10', '10:01')).applied)
            exported = self.state(app, plano_id=refs['plano_id'])
            row = exported['ordens'][0]
            self.assertEqual((row['quantidade_requerida'], row['quantidade_admissivel'],
                              row['quantidade_selecionada'], row['quantidade_executada']),
                             (600, 400, 500, 450))
            self.assertIn('EXECUCAO_ACIMA_DA_ADMISSIVEL', exported['eventos'][-1]['pendencias'])

    def test_unknown_fill_price_is_pending_and_observation_cannot_fill_order(self):
        with Operations(self.path, SESSION) as app:
            self.assertTrue(apply(app, order('o1')).applied)
            observation = packet('OBSERVACAO', 'observado', {'itens': [
                dict(ativo='VALE3', campo='preco', valor='10.20', unidade='BRL/acao', observado_em=NOW,
                     fonte='fixture', validade=at('18:00')),
            ]})
            self.assertTrue(apply(app, observation).applied)
            self.assertEqual(self.state(app)['ordens'][0]['quantidade_executada'], 0)
            self.assertTrue(apply(app, fill('o1', 'pendente', 30, None, '10:01')).applied)
            state = self.state(app)
            self.assertEqual(state['posicoes'][0]['quantidade_aberta'], 30)
            self.assertIsNone(state['posicoes'][0]['preco_medio_bruto_entradas'])
            self.assertIn('PRECO_EXECUCAO_DESCONHECIDO', state['eventos'][-1]['pendencias'])

    def test_fact_before_local_order_registration_is_kept_as_pending(self):
        with Operations(self.path, SESSION) as app:
            self.assertTrue(apply(app, fill('o1', 'f-cedo', 30, '10.00', '10:03')).applied)
            pending = self.state(app)
            self.assertEqual(pending['posicoes'], [])
            self.assertIsNone(pending['eventos'][0]['ativo'])
            self.assertIn('ORDEM_AINDA_NAO_REGISTRADA', pending['eventos'][0]['pendencias'])
            self.assertTrue(apply(app, order('o1')).applied)
        with Operations(self.path, SESSION) as app:
            reconciled = self.state(app)
            self.assertEqual(reconciled['posicoes'][0]['quantidade_aberta'], 30)
            self.assertEqual(reconciled['eventos'][-1]['pendencias'], [])

    def test_cancel_after_full_fill_keeps_executed_state(self):
        with Operations(self.path, SESSION) as app:
            self.assertTrue(apply(app, order('o1'), fill('o1', 'f1', 100, '10', '10:01'),
                                  change('o1', 'cancelar', '10:02')).applied)
            summary = self.state(app)
            self.assertEqual(summary['ordens'][0]['estado'], 'EXECUTADA')
            self.assertIn('ATUALIZACAO_COM_ORDEM_EXECUTADA', summary['eventos'][-1]['pendencias'])
