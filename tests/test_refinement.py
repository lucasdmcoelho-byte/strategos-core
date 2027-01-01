"""Synthetic cases for the independently reviewed candidate."""

import json
import unittest
from pathlib import Path

from strategos import communication as protocol

ROOT = Path(__file__).resolve().parents[1]
NOW = '2026-12-09T11:00:00-03:00'


def message(name):
    return json.loads((ROOT / 'tests/fixtures/communication/ROUND_TRIP.json').read_text(encoding='utf-8'))[name]


def inspect(session, package):
    return session.preview([json.dumps(package)], now=NOW)


def apply(session, package):
    return session.apply(inspect(session, package), authorized=True, now=NOW)


class RefinedContract(unittest.TestCase):
    def test_published_refinement_examples_and_read_only_profile_boundary(self):
        bundle = json.loads((ROOT / 'tests/fixtures/communication/REFINEMENT_EXAMPLES.json').read_text(encoding='utf-8'))
        for package in (bundle['investigative_plan'], bundle['selective_export'],
                        *(item for pair in bundle['calculator'].values() for item in pair.values())):
            with self.subTest(package=package['id']):
                self.assertEqual(protocol.validate(json.dumps(package)), package)
        problem = bundle['rejected_overwrite']
        with self.assertRaisesRegex(protocol.CommunicationError, problem['error']):
            protocol.validate(json.dumps(problem['message']))
        plan = bundle['investigative_plan']
        session = protocol.Session(plan['session'])
        self.assertTrue(apply(session, plan).applied)
        incoming = bundle['calculator']['quantity']['request']
        self.assertTrue(apply(session, incoming).applied)
        answer = session.export_calculation(incoming['id'], 'no-profile', now=NOW)['data']
        self.assertEqual(answer['reasons'], ['PENDING_CONFIGURATION:LOCAL_PROFILE'])
        self.assertFalse(answer['premises_used'])

    def test_investigative_plan_with_neutral_side_and_unknown_entry(self):
        plan = message('plan')
        scenario = plan['data']['scenarios'][0]
        scenario.update(side='neutral', entry=None, state='investigating',
                        missing_data=['Entry region.'])
        plan['data']['scenarios'] += [scenario | {'id': state, 'state': state}
                                    for state in ('waiting', 'no_opportunity')]
        session = protocol.Session(plan['session'])
        self.assertTrue(apply(session, plan).applied)
        incoming = dict(schema=plan['schema'], id='intent', type='INTENT', session=plan['session'],
                        created_at=NOW, origin='simulada', plan_id=plan['plan_id'], base_revision=1,
                        data=dict(asset=plan['data']['asset'], side='buy', quantity=100,
                                   order_type='market', unit='BRL/share', scenario_id=scenario['id']))
        self.assertEqual(inspect(session, incoming).items[0].code, 'INCOMPLETE_SCENARIO')

    def test_selective_export_preserves_methodology_history_and_assessment(self):
        plan = message('plan')
        record = {'id': 'abc-a', 'type': 'A', 'revision': 1, 'content': 'Initial observation.'}
        plan['data']['strategy'] = {'methodology_version': 'metodo-v1', 'abc_records': [record],
                                     'stance': 'BEFORE', 'missing_evidence': ['Dado discriminante.']}
        session = protocol.Session(plan['session'])
        self.assertTrue(apply(session, plan).applied)
        unrelated = plan | {'id': 'plan-outro-msg', 'plan_id': 'plan-outro',
                            'data': plan['data'] | {'asset': 'OTHER3'}}
        self.assertTrue(apply(session, unrelated).applied)
        self.assertTrue(apply(session, message('observation')).applied)
        evaluation = message('evaluation')
        evaluation['data']['snapshot_id'] = 'snapshot-3'
        self.assertTrue(apply(session, evaluation).applied)
        newer = message('observation')
        newer['id'] = 'observacao-mais-recente'
        newer['data']['items'][0].update(value='10.00', observed_at=newer['created_at'])
        self.assertTrue(apply(session, newer).applied)
        revision = message('revision')
        revision['data']['strategy'] = {'abc_records': [
            record | {'revision': 2, 'previous_revision': 1, 'content': 'Supplemented observation.'},
        ]}
        self.assertTrue(apply(session, revision).applied)
        selected = session.export_state('export', now=NOW, plan_id=plan['plan_id'])['data']
        detail = selected['context'][0]
        self.assertEqual(detail['current']['strategy']['stance'], 'BEFORE')
        self.assertEqual(detail['current']['strategy']['abc_records'][0]['revision'], 2)
        self.assertEqual(len(selected['plans']), 1)
        self.assertEqual([event['type'] for event in detail['history']], ['PLAN', 'EVALUATION', 'REVISION'])
        self.assertEqual(detail['history'][0]['data']['strategy']['abc_records'][0], record)
        self.assertEqual(selected['observations'][0]['asset'], plan['data']['asset'])
        self.assertEqual(selected['observations'][0]['value'], '10.00')
        self.assertEqual(detail['referenced_observations'][0]['id'], message('observation')['id'])
        with self.assertRaisesRegex(protocol.CommunicationError, 'SESSION_MISMATCH'):
            session.export_state('other', now=NOW, session='outra')
        reused = revision | {'id': 'reuso', 'base_revision': 2}
        self.assertEqual(inspect(session, reused).items[0].code, 'INCOMPATIBLE_ABC_REVISION')

    def test_calculation_modes_use_local_configuration_and_deny_override(self):
        from strategos.calculation_transfer import synthetic_profile

        plan = message('plan')
        session = protocol.Session(plan['session'], calculator=synthetic_profile())
        self.assertTrue(apply(session, plan).applied)
        request = dict(schema=plan['schema'], id='calc', type='CALCULATION_REQUEST', session=plan['session'],
                       created_at=NOW, origin='simulada', plan_id=plan['plan_id'], base_revision=1)
        for mode, expected in (('quantity', ('after_costs', '17.198000')),
                               ('objective', ('required', 600)),
                               ('displacement', ('displacement', '0.06')),
                               ('risk', ('risk_quantity', 500)),
                               ('capital', ('admissible', 400))):
            with self.subTest(mode=mode):
                goal = '20' if mode == 'displacement' else '25'
                data = dict(scenario_id='cenario-1', calculation_mode=mode, entry='10.00', exit='10.05',
                            adverse_exit='9.95', quantity=400, objective=goal)
                package = request | {'id': mode, 'data': data}
                self.assertTrue(apply(session, package).applied)
                reply = session.export_calculation(mode, 'result-' + mode, now=NOW)
                self.assertEqual(reply['data'][expected[0]], expected[1])
                self.assertEqual(reply['data']['request_id'], mode)
                self.assertIn('synthetic-instrument', reply['data']['configurations'])
                self.assertEqual(inspect(session, package | {'data': data | {'orcamento_diario': '999'}})
                                 .items[0].code, 'UNKNOWN_FIELD')
        missing = request | {'data': {'scenario_id': 'cenario-1', 'calculation_mode': 'quantity'}}
        self.assertTrue(apply(session, missing).applied)
        reply = session.export_calculation('calc', 'result-missing', now=NOW)
        self.assertEqual(reply['data']['status'], 'UNDETERMINED')
        self.assertIn('INSUFFICIENT_DATA:ENTRY', reply['data']['reasons'])


class InteractiveProof(unittest.TestCase):
    def test_round_trip_uses_live_export_and_keeps_authorized_state(self):
        from strategos.interactive_proof import run

        plan = message('plan')
        observation = message('observation')
        transcript = []
        steps = iter([
            'paste', json.dumps(plan), ':end', 'yes',
            'paste', json.dumps(observation | {'id': 'discard'}), ':end', 'no',
            'paste', json.dumps(observation), ':end', 'yes',
            'export SINT3 plano-1', 'paste', 'EXPORT_RETURN', ':end', 'yes',
            'export SINT3 plano-1', 'quit',
        ])

        def input_line(prompt):
            step = next(steps)
            if step == 'EXPORT_RETURN':
                first = next(json.loads(line) for line in transcript if line.startswith('{"schema"'))
                state = first['data']
                self.assertEqual(state['observations'][0]['value'], '9.95')
                self.assertNotIn('discard', [item['id'] for item in state['records']])
                context = state['context'][0]
                scenario = context['current']['scenarios'][0]
                return json.dumps({
                    'schema': first['schema'], 'id': 'avaliacao-em-tempo-real', 'type': 'EVALUATION',
                    'session': first['session'], 'created_at': NOW, 'origin': 'simulada-no-teste',
                    'plan_id': context['plan_id'], 'base_revision': context['revision'],
                    'data': {'snapshot_id': state['snapshot_id'], 'scenario_id': scenario['id'],
                              'condition_id': scenario['conditions'][0]['id'], 'state': 'inconclusive',
                              'observation_ids': [state['observations'][0]['message_id']],
                              'observed_at': NOW, 'valid_until': '2026-12-09T12:00:00-03:00',
                              'justification': 'Montada a partir do pacote exportado no teste.'},
                })
            return step

        run(protocol.Session(plan['session']), now=lambda: NOW, read=input_line, write=transcript.append)
        exports = [json.loads(line) for line in transcript if line.startswith('{"schema"')]
        self.assertEqual(len(exports), 2)
        self.assertIn('avaliacao-em-tempo-real',
                      [item['id'] for item in exports[-1]['data']['context'][0]['history']])
