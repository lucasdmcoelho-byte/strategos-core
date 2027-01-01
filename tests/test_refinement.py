"""Synthetic cases for the independently reviewed candidate."""

import json
import unittest
from pathlib import Path

from strategos import communication as protocol

ROOT = Path(__file__).resolve().parents[1]
NOW = '2026-12-09T11:00:00-03:00'


def message(name):
    return json.loads((ROOT / 'tests/fixtures/comunicacao/IDA_E_VOLTA.json').read_text(encoding='utf-8'))[name]


def inspect(session, package):
    return session.preview([json.dumps(package)], now=NOW)


def apply(session, package):
    return session.apply(inspect(session, package), authorized=True, now=NOW)


class RefinedContract(unittest.TestCase):
    def test_published_refinement_examples_and_read_only_profile_boundary(self):
        bundle = json.loads((ROOT / 'tests/fixtures/comunicacao/EXEMPLOS_REFINAMENTO.json').read_text(encoding='utf-8'))
        for package in (bundle['plano_investigativo'], bundle['exportacao_seletiva'],
                        *(item for pair in bundle['calculadora'].values() for item in pair.values())):
            with self.subTest(package=package['id']):
                self.assertEqual(protocol.validate(json.dumps(package)), package)
        problem = bundle['sobrescrita_recusada']
        with self.assertRaisesRegex(protocol.CommunicationError, problem['erro']):
            protocol.validate(json.dumps(problem['mensagem']))
        plan = bundle['plano_investigativo']
        session = protocol.Session(plan['sessao'])
        self.assertTrue(apply(session, plan).applied)
        incoming = bundle['calculadora']['quantidade']['pedido']
        self.assertTrue(apply(session, incoming).applied)
        answer = session.export_calculation(incoming['id'], 'no-profile', now=NOW)['dados']
        self.assertEqual(answer['motivos'], ['CONFIGURACAO_PENDENTE:PERFIL_LOCAL'])
        self.assertFalse(answer['premissas_utilizadas'])

    def test_investigative_plan_with_neutral_side_and_unknown_entry(self):
        plan = message('plano')
        scenario = plan['dados']['cenarios'][0]
        scenario.update(lado='neutro', entrada=None, estado='em_investigacao',
                        dados_ausentes=['Região de entrada.'])
        plan['dados']['cenarios'] += [scenario | {'id': state, 'estado': state}
                                    for state in ('aguardando', 'sem_oportunidade')]
        session = protocol.Session(plan['sessao'])
        self.assertTrue(apply(session, plan).applied)
        incoming = dict(schema=plan['schema'], id='intent', tipo='INTENCAO', sessao=plan['sessao'],
                        criado_em=NOW, origem='simulada', plano_id=plan['plano_id'], revisao_base=1,
                        dados=dict(ativo=plan['dados']['ativo'], lado='compra', quantidade=100,
                                   tipo_ordem='mercado', unidade='BRL/acao', cenario_id=scenario['id']))
        self.assertEqual(inspect(session, incoming).items[0].code, 'CENARIO_INCOMPLETO')

    def test_selective_export_preserves_methodology_history_and_assessment(self):
        plan = message('plano')
        record = {'id': 'abc-a', 'tipo': 'A', 'revisao': 1, 'conteudo': 'Observação inicial.'}
        plan['dados']['estrategia'] = {'versao_metodologica': 'metodo-v1', 'registros_abc': [record],
                                     'postura': 'ANTES', 'evidencias_ausentes': ['Dado discriminante.']}
        session = protocol.Session(plan['sessao'])
        self.assertTrue(apply(session, plan).applied)
        unrelated = plan | {'id': 'plano-outro-msg', 'plano_id': 'plano-outro',
                            'dados': plan['dados'] | {'ativo': 'OTHER3'}}
        self.assertTrue(apply(session, unrelated).applied)
        self.assertTrue(apply(session, message('observacao')).applied)
        evaluation = message('avaliacao')
        evaluation['dados']['snapshot_id'] = 'snapshot-3'
        self.assertTrue(apply(session, evaluation).applied)
        newer = message('observacao')
        newer['id'] = 'observacao-mais-recente'
        newer['dados']['itens'][0].update(valor='10.00', observado_em=newer['criado_em'])
        self.assertTrue(apply(session, newer).applied)
        revision = message('revisao')
        revision['dados']['estrategia'] = {'registros_abc': [
            record | {'revisao': 2, 'revisao_anterior': 1, 'conteudo': 'Observação complementada.'},
        ]}
        self.assertTrue(apply(session, revision).applied)
        selected = session.export_state('export', now=NOW, plano_id=plan['plano_id'])['dados']
        detail = selected['contexto'][0]
        self.assertEqual(detail['vigente']['estrategia']['postura'], 'ANTES')
        self.assertEqual(detail['vigente']['estrategia']['registros_abc'][0]['revisao'], 2)
        self.assertEqual(len(selected['planos']), 1)
        self.assertEqual([event['tipo'] for event in detail['historico']], ['PLANO', 'AVALIACAO', 'REVISAO'])
        self.assertEqual(detail['historico'][0]['dados']['estrategia']['registros_abc'][0], record)
        self.assertEqual(selected['observacoes'][0]['ativo'], plan['dados']['ativo'])
        self.assertEqual(selected['observacoes'][0]['valor'], '10.00')
        self.assertEqual(detail['observacoes_referenciadas'][0]['id'], message('observacao')['id'])
        with self.assertRaisesRegex(protocol.CommunicationError, 'SESSAO_DIVERGENTE'):
            session.export_state('other', now=NOW, sessao='outra')
        reused = revision | {'id': 'reuso', 'revisao_base': 2}
        self.assertEqual(inspect(session, reused).items[0].code, 'REVISAO_ABC_INCOMPATIVEL')

    def test_calculation_modes_use_local_configuration_and_deny_override(self):
        from strategos.calculation_transfer import synthetic_profile

        plan = message('plano')
        session = protocol.Session(plan['sessao'], calculator=synthetic_profile())
        self.assertTrue(apply(session, plan).applied)
        request = dict(schema=plan['schema'], id='calc', tipo='CALCULO_SOLICITACAO', sessao=plan['sessao'],
                       criado_em=NOW, origem='simulada', plano_id=plan['plano_id'], revisao_base=1)
        for mode, expected in (('quantidade', ('apos_custos', '17.198000')),
                               ('objetivo', ('requerida', 600)),
                               ('deslocamento', ('deslocamento', '0.06')),
                               ('risco', ('quantidade_risco', 500)),
                               ('capital', ('admissivel', 400))):
            with self.subTest(mode=mode):
                goal = '20' if mode == 'deslocamento' else '25'
                data = dict(cenario_id='cenario-1', modalidade=mode, entrada='10.00', saida='10.05',
                            saida_adversa='9.95', quantidade=400, objetivo=goal)
                package = request | {'id': mode, 'dados': data}
                self.assertTrue(apply(session, package).applied)
                reply = session.export_calculation(mode, 'result-' + mode, now=NOW)
                self.assertEqual(reply['dados'][expected[0]], expected[1])
                self.assertEqual(reply['dados']['solicitacao_id'], mode)
                self.assertIn('synthetic-instrument', reply['dados']['configuracoes'])
                self.assertEqual(inspect(session, package | {'dados': data | {'orcamento_diario': '999'}})
                                 .items[0].code, 'CAMPO_DESCONHECIDO')
        missing = request | {'dados': {'cenario_id': 'cenario-1', 'modalidade': 'quantidade'}}
        self.assertTrue(apply(session, missing).applied)
        reply = session.export_calculation('calc', 'result-missing', now=NOW)
        self.assertEqual(reply['dados']['status'], 'INDETERMINADO')
        self.assertIn('DADOS_INSUFICIENTES:ENTRADA', reply['dados']['motivos'])


class InteractiveProof(unittest.TestCase):
    def test_round_trip_uses_live_export_and_keeps_authorized_state(self):
        from strategos.prova_interativa import run

        plan = message('plano')
        observation = message('observacao')
        transcript = []
        steps = iter([
            'colar', json.dumps(plan), ':fim', 'sim',
            'colar', json.dumps(observation | {'id': 'descartar'}), ':fim', 'nao',
            'colar', json.dumps(observation), ':fim', 'sim',
            'exportar SINT3 plano-1', 'colar', 'RETORNO_DA_EXPORTACAO', ':fim', 'sim',
            'exportar SINT3 plano-1', 'sair',
        ])

        def input_line(prompt):
            step = next(steps)
            if step == 'RETORNO_DA_EXPORTACAO':
                first = next(json.loads(line) for line in transcript if line.startswith('{"schema"'))
                state = first['dados']
                self.assertEqual(state['observacoes'][0]['valor'], '9.95')
                self.assertNotIn('descartar', [item['id'] for item in state['registros']])
                context = state['contexto'][0]
                scenario = context['vigente']['cenarios'][0]
                return json.dumps({
                    'schema': first['schema'], 'id': 'avaliacao-em-tempo-real', 'tipo': 'AVALIACAO',
                    'sessao': first['sessao'], 'criado_em': NOW, 'origem': 'simulada-no-teste',
                    'plano_id': context['plano_id'], 'revisao_base': context['revisao'],
                    'dados': {'snapshot_id': state['snapshot_id'], 'cenario_id': scenario['id'],
                              'condicao_id': scenario['condicoes'][0]['id'], 'estado': 'inconclusiva',
                              'observacao_ids': [state['observacoes'][0]['mensagem_id']],
                              'observado_em': NOW, 'validade': '2026-12-09T12:00:00-03:00',
                              'justificativa': 'Montada a partir do pacote exportado no teste.'},
                })
            return step

        run(protocol.Session(plan['sessao']), now=lambda: NOW, read=input_line, write=transcript.append)
        exports = [json.loads(line) for line in transcript if line.startswith('{"schema"')]
        self.assertEqual(len(exports), 2)
        self.assertIn('avaliacao-em-tempo-real',
                      [item['id'] for item in exports[-1]['dados']['contexto'][0]['historico']])
