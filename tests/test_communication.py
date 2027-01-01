"""Offline protocol proof. Every message and actor is synthetic."""
import json
from pathlib import Path
import unittest

from strategos.communication import CommunicationError, Session, validate


EXAMPLES = Path(__file__).resolve().parents[0] / 'fixtures' / 'comunicacao'
NOW = '2026-12-09T11:00:00-03:00'


def messages(filename):
    return json.loads((EXAMPLES / filename).read_text(encoding='utf-8'))


def raw(message):
    return json.dumps(message, ensure_ascii=False)


class SchemaTests(unittest.TestCase):
    def test_examples_by_category_and_expected_error(self):
        examples = messages('EXEMPLOS.json')
        self.assertEqual(set(examples), {
            'PLANO', 'OBSERVACAO', 'AVALIACAO', 'REVISAO', 'INVALIDACAO', 'MEMORIA',
            'INTENCAO', 'ORDEM', 'FILL', 'ENCERRAMENTO_PL', 'CONSULTA', 'ESTADO',
            'RELATORIO', 'PENDENCIA',
        })
        for category, example in examples.items():
            with self.subTest(category=category):
                valid = example['valido']
                self.assertEqual(validate(raw(valid))['tipo'], category)
                self.assertEqual(validate(' ```json\n' + raw(valid) + '\n``` '), valid)
                with self.assertRaises(CommunicationError) as error:
                    validate(raw(example['invalido']))
                self.assertEqual(error.exception.code, example['erro'])

    def test_strict_syntax_and_version(self):
        for invalid in ('[] true', '{"id":1,"id":2}', '{"x":NaN}', '{} {}',
                        '```json\n{}\n```\n```json\n{}\n```', 'texto\n{}', '{"x":"\\ud800"}'):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(CommunicationError, 'JSON_INVALIDO'):
                validate(invalid)
        plan = messages('IDA_E_VOLTA.json')['plano']
        with self.assertRaisesRegex(CommunicationError, 'INVALID_SCHEMA'):
            validate(raw(plan | {'schema': 'strategos/9'}))

    def test_strict_units_time_decimal_and_types(self):
        example = messages('EXEMPLOS.json')['INTENCAO']['valido']
        for changes in ({'quantidade': True}, {'quantidade': 1.0}, {'preco_limite': 10},
                        {'preco_limite': '1e1'}, {'unidade': 'USD/acao'}):
            with self.subTest(changes=changes), self.assertRaises(CommunicationError):
                validate(raw(example | {'dados': example['dados'] | changes}))
        for bad_time in ('2026-12-09T10:00:00', '2026-02-30T10:00:00Z'):
            with self.subTest(bad_time=bad_time), self.assertRaises(CommunicationError):
                validate(raw(example | {'criado_em': bad_time}))


class TransferTests(unittest.TestCase):
    def setUp(self):
        self.demo = messages('IDA_E_VOLTA.json')
        self.session = Session(self.demo['plano']['sessao'])

    def preview(self, *keys):
        return self.session.preview([raw(self.demo[key]) for key in keys], now=NOW)

    def apply(self, preview, *, confirmed_ids=()):
        return self.session.apply(preview, authorized=True, confirmed_ids=confirmed_ids, now=NOW)

    def test_round_trip_matches_published_export_and_keeps_history(self):
        plan = self.preview('plano')
        self.assertTrue(plan.valid)
        self.assertEqual(plan.items[0].original, raw(self.demo['plano']))
        self.assertEqual(plan.items[0].status, 'PRONTO')
        self.assertEqual(self.session.export_state('empty', now=NOW)['dados']['planos'], [])
        self.assertTrue(self.apply(plan).applied)
        self.assertTrue(self.apply(self.preview('observacao')).applied)
        expected = self.demo['estado']
        state = self.session.export_state(expected['id'], now=expected['criado_em'])
        self.assertEqual(state, expected)
        self.assertEqual(validate(raw(state)), state)
        self.assertTrue(self.apply(self.preview('avaliacao', 'revisao')).applied)
        current = self.session.export_state('after', now=NOW)['dados']
        self.assertEqual(current['planos'][0]['revisao'], 2)
        self.assertEqual([item['id'] for item in current['registros']],
                         [self.demo[key]['id'] for key in ('plano', 'observacao', 'avaliacao', 'revisao')])
        self.assertEqual(self.preview('revisao').items[0].status, 'JA_APLICADO')
        old = self.demo['revisao'] | {'id': 'synthetic-new-id'}
        check = self.session.preview([raw(old)], now=NOW)
        self.assertEqual(check.items[0].code, 'STALE_REVISION')

    def test_conflict_batch_rollback_and_preview_revalidation(self):
        stale = self.preview('plano')
        changed = self.demo['plano'] | {'origem': 'outra-origem-declarada'}
        batch = self.session.preview([raw(self.demo['plano']), raw(changed)], now=NOW)
        self.assertFalse(batch.valid)
        self.assertEqual(batch.items[1].code, 'CONFLITO_DE_EVENTO')
        self.assertFalse(self.apply(batch).applied)
        self.assertEqual(self.session.export_state('empty', now=NOW)['dados']['registros'], [])
        self.assertTrue(self.apply(self.session.preview([raw(changed)], now=NOW)).applied)
        self.assertEqual(self.apply(stale).items[0].code, 'CONFLITO_DE_EVENTO')

    def test_authorization_is_separate_from_confirming_a_fact(self):
        self.assertFalse(self.session.apply(self.preview('plano'), authorized=False, now=NOW).applied)
        order = self.preview('ordem')
        self.assertEqual(order.items[0].status, 'EXIGE_CONFIRMACAO')
        self.assertEqual(self.apply(order).items[0].code, 'CONFIRMACAO_HUMANA_EXIGIDA')
        fill_batch = self.preview('ordem', 'fill')
        self.assertFalse(self.apply(fill_batch, confirmed_ids=(self.demo['ordem']['id'],)).applied)
        self.assertEqual(self.session.export_state('empty', now=NOW)['dados']['registros'], [])
        self.assertTrue(self.apply(fill_batch, confirmed_ids=(
            self.demo['ordem']['id'], self.demo['fill']['id'],
        )).applied)
        override = self.demo['plano'] | {'dados': self.demo['plano']['dados'] | {'patrimonio': '1'}}
        self.assertEqual(self.session.preview([raw(override)], now=NOW).items[0].code,
                         'CAMPO_DESCONHECIDO')

    def test_late_observations_null_patches_and_corrections(self):
        observation = self.demo['observacao']
        self.assertTrue(self.apply(self.preview('observacao')).applied)
        row = observation['dados']['itens'][0]
        for identifier, patch in (
            ('late', row | {'valor': '2', 'observado_em': '2026-12-09T10:05:00-03:00'}),
            ('correction', row | {'valor': None, 'observado_em': '2026-12-09T10:20:00-03:00'}),
            ('omitted', {key: value for key, value in row.items() if key != 'valor'}),
        ):
            msg = observation | {'id': identifier, 'dados': {'itens': [patch]}}
            if identifier == 'correction':
                msg['corrige'] = observation['id']
            review = self.session.preview([raw(msg)], now=NOW)
            self.assertTrue(self.apply(review).applied)
        state = self.session.export_state('with-history', now=NOW)['dados']
        self.assertIsNone(state['observacoes'][0]['valor'])
        self.assertEqual(state['observacoes'][0]['mensagem_id'], 'correction')
        self.assertEqual(state['registros'][1]['efeitos'], ['OBSERVACAO_ATRASADA'])
        self.assertEqual(state['registros'][2]['corrige'], observation['id'])

    def test_session_reference_and_temporality_failures(self):
        self.assertEqual(self.preview('avaliacao').items[0].code, 'UNKNOWN_REFERENCE')
        plan = self.demo['plano']
        for changes, code in (
            ({'sessao': 'outra'}, 'SESSAO_DIVERGENTE'),
            ({'criado_em': '2026-12-09T12:00:00-03:00'}, 'DADO_FUTURO'),
            ({'dados': plan['dados'] | {'validade': '2026-12-09T10:45:00-03:00'}}, 'DADO_VENCIDO'),
        ):
            with self.subTest(code=code):
                review = self.session.preview([raw(plan | changes)], now=NOW)
                self.assertEqual(review.items[0].code, code)

    def test_stale_snapshot_and_forged_confirmation_field(self):
        self.assertTrue(self.apply(self.preview('plano', 'observacao')).applied)
        self.assertTrue(self.apply(self.preview('ordem'), confirmed_ids=('msg-ordem',)).applied)
        self.assertEqual(self.preview('avaliacao').items[0].code, 'SNAPSHOT_DESATUALIZADO')
        fill = self.demo['fill']
        forged = fill | {'dados': fill['dados'] | {'confirmado': True}}
        check = self.session.preview([raw(forged)], now=NOW)
        self.assertEqual(check.items[0].code, 'CAMPO_DESCONHECIDO')

    def test_consultation_is_idempotent_without_changing_snapshot(self):
        query = messages('EXEMPLOS.json')['CONSULTA']['valido']
        original = raw(query)
        before = self.session.export_state('same', now=NOW)
        self.assertTrue(self.apply(self.session.preview([original], now=NOW)).applied)
        self.assertEqual(self.session.export_state('same', now=NOW), before)
        self.assertEqual(self.session.preview([original], now=NOW).items[0].status, 'JA_APLICADO')
        conflict = raw(query | {'origem': 'outra-origem'})
        self.assertEqual(self.session.preview([conflict], now=NOW).items[0].code, 'CONFLITO_DE_EVENTO')

    def test_export_report_and_pending_keep_references_and_are_outbound_only(self):
        self.assertTrue(self.apply(self.preview('plano', 'observacao')).applied)
        examples = messages('EXEMPLOS.json')
        for kind, export in (('RELATORIO', self.session.export_report),
                             ('PENDENCIA', self.session.export_pending)):
            with self.subTest(kind=kind):
                expected = examples[kind]['valido']
                fields = {key: value for key, value in expected['dados'].items() if key != 'snapshot_id'}
                message = export(expected['id'], now=expected['criado_em'], **fields)
                self.assertEqual(message, expected)
                self.assertEqual(self.session.preview([raw(message)], now=NOW).items[0].code,
                                 'DIRECAO_NAO_PERMITIDA')
                with self.assertRaisesRegex(CommunicationError, 'UNKNOWN_REFERENCE'):
                    export('new', now=NOW, **(fields | {'referencias': ['unknown']}))

    def test_expired_preview_cannot_apply_and_rejected_original_is_returned(self):
        original = raw(self.demo['plano'])
        result = self.session.apply(self.preview('plano'), authorized=True,
                                    now='2026-12-09T16:00:00-03:00')
        self.assertFalse(result.applied)
        self.assertEqual((result.items[0].original, result.items[0].code), (original, 'DADO_VENCIDO'))

    def test_encerramento_requires_human_and_does_not_invent_a_position(self):
        closing = messages('EXEMPLOS.json')['ENCERRAMENTO_PL']['valido']
        original = raw(closing)
        self.assertEqual(self.session.preview([original], now=NOW).items[0].code, 'UNKNOWN_REFERENCE')
        session = Session(closing['sessao'], position_ids=(closing['posicao_id'],))
        review = session.preview([original], now=NOW)
        self.assertEqual(review.items[0].status, 'EXIGE_CONFIRMACAO')
        self.assertFalse(session.apply(review, authorized=True, now=NOW).applied)
        self.assertTrue(session.apply(review, authorized=True, now=NOW,
                                      confirmed_ids=(closing['id'],)).applied)
        record = session.applied_records()[0]
        self.assertEqual((record.original, record.message['dados']['pl']), (original, '-1.00'))
        self.assertNotIn('preco', record.message['dados'])

    def test_zero_is_known_and_patch_preserves_other_field(self):
        observation = self.demo['observacao']
        row = observation['dados']['itens'][0]
        zero = row | {'campo': 'volume_financeiro', 'unidade': 'BRL', 'valor': '0'}
        first = observation | {'dados': {'itens': [row, zero]}}
        self.assertTrue(self.apply(self.session.preview([raw(first)], now=NOW)).applied)
        second = observation | {'id': 'price-only', 'dados': {'itens': [
            row | {'valor': '10.00', 'observado_em': '2026-12-09T10:20:00-03:00'},
        ]}}
        self.assertTrue(self.apply(self.session.preview([raw(second)], now=NOW)).applied)
        exported = self.session.export_state('partial-update', now=NOW)['dados']['observacoes']
        self.assertEqual({item['campo']: item['valor'] for item in exported},
                         {'preco': '10.00', 'volume_financeiro': '0'})
