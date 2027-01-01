"""Offline protocol proof. Every message and actor is synthetic."""
import json
from pathlib import Path
import unittest

from strategos.communication import CommunicationError, Session, validate


EXAMPLES = Path(__file__).resolve().parents[0] / 'fixtures' / 'communication'
NOW = '2026-12-09T11:00:00-03:00'


def messages(filename):
    return json.loads((EXAMPLES / filename).read_text(encoding='utf-8'))


def raw(message):
    return json.dumps(message, ensure_ascii=False)


class SchemaTests(unittest.TestCase):
    def test_examples_by_category_and_expected_error(self):
        examples = messages('EXAMPLES.json')
        self.assertEqual(set(examples), {
            'PLAN', 'OBSERVATION', 'EVALUATION', 'REVISION', 'INVALIDATION', 'MEMORY',
            'INTENT', 'ORDER', 'FILL', 'CLOSE_PNL', 'QUERY', 'STATE',
            'REPORT', 'PENDING',
        })
        for category, example in examples.items():
            with self.subTest(category=category):
                valid = example['valid']
                self.assertEqual(validate(raw(valid))['type'], category)
                self.assertEqual(validate(' ```json\n' + raw(valid) + '\n``` '), valid)
                with self.assertRaises(CommunicationError) as error:
                    validate(raw(example['invalid']))
                self.assertEqual(error.exception.code, example['error'])

    def test_strict_syntax_and_version(self):
        for invalid in ('[] true', '{"id":1,"id":2}', '{"x":NaN}', '{} {}',
                        '```json\n{}\n```\n```json\n{}\n```', 'text\n{}', '{"x":"\\ud800"}'):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(CommunicationError, 'INVALID_JSON'):
                validate(invalid)
        plan = messages('ROUND_TRIP.json')['plan']
        with self.assertRaisesRegex(CommunicationError, 'INVALID_SCHEMA'):
            validate(raw(plan | {'schema': 'strategos/9'}))

    def test_strict_units_time_decimal_and_types(self):
        example = messages('EXAMPLES.json')['INTENT']['valid']
        for changes in ({'quantity': True}, {'quantity': 1.0}, {'limit_price': 10},
                        {'limit_price': '1e1'}, {'unit': 'USD/share'}):
            with self.subTest(changes=changes), self.assertRaises(CommunicationError):
                validate(raw(example | {'data': example['data'] | changes}))
        for bad_time in ('2026-12-09T10:00:00', '2026-02-30T10:00:00Z'):
            with self.subTest(bad_time=bad_time), self.assertRaises(CommunicationError):
                validate(raw(example | {'created_at': bad_time}))


class TransferTests(unittest.TestCase):
    def setUp(self):
        self.demo = messages('ROUND_TRIP.json')
        self.session = Session(self.demo['plan']['session'])

    def preview(self, *keys):
        return self.session.preview([raw(self.demo[key]) for key in keys], now=NOW)

    def apply(self, preview, *, confirmed_ids=()):
        return self.session.apply(preview, authorized=True, confirmed_ids=confirmed_ids, now=NOW)

    def test_round_trip_matches_published_export_and_keeps_history(self):
        plan = self.preview('plan')
        self.assertTrue(plan.valid)
        self.assertEqual(plan.items[0].original, raw(self.demo['plan']))
        self.assertEqual(plan.items[0].status, 'READY')
        self.assertEqual(self.session.export_state('empty', now=NOW)['data']['plans'], [])
        self.assertTrue(self.apply(plan).applied)
        self.assertTrue(self.apply(self.preview('observation')).applied)
        expected = self.demo['state']
        state = self.session.export_state(expected['id'], now=expected['created_at'])
        self.assertEqual(state, expected)
        self.assertEqual(validate(raw(state)), state)
        self.assertTrue(self.apply(self.preview('evaluation', 'revision')).applied)
        current = self.session.export_state('after', now=NOW)['data']
        self.assertEqual(current['plans'][0]['revision'], 2)
        self.assertEqual([item['id'] for item in current['records']],
                         [self.demo[key]['id'] for key in ('plan', 'observation', 'evaluation', 'revision')])
        self.assertEqual(self.preview('revision').items[0].status, 'ALREADY_APPLIED')
        old = self.demo['revision'] | {'id': 'synthetic-new-id'}
        check = self.session.preview([raw(old)], now=NOW)
        self.assertEqual(check.items[0].code, 'STALE_REVISION')

    def test_conflict_batch_rollback_and_preview_revalidation(self):
        stale = self.preview('plan')
        changed = self.demo['plan'] | {'origin': 'other-declared-origin'}
        batch = self.session.preview([raw(self.demo['plan']), raw(changed)], now=NOW)
        self.assertFalse(batch.valid)
        self.assertEqual(batch.items[1].code, 'EVENT_CONFLICT')
        self.assertFalse(self.apply(batch).applied)
        self.assertEqual(self.session.export_state('empty', now=NOW)['data']['records'], [])
        self.assertTrue(self.apply(self.session.preview([raw(changed)], now=NOW)).applied)
        self.assertEqual(self.apply(stale).items[0].code, 'EVENT_CONFLICT')

    def test_authorization_is_separate_from_confirming_a_fact(self):
        self.assertFalse(self.session.apply(self.preview('plan'), authorized=False, now=NOW).applied)
        order = self.preview('ordem')
        self.assertEqual(order.items[0].status, 'CONFIRMATION_REQUIRED')
        self.assertEqual(self.apply(order).items[0].code, 'HUMAN_CONFIRMATION_REQUIRED')
        fill_batch = self.preview('ordem', 'fill')
        self.assertFalse(self.apply(fill_batch, confirmed_ids=(self.demo['ordem']['id'],)).applied)
        self.assertEqual(self.session.export_state('empty', now=NOW)['data']['records'], [])
        self.assertTrue(self.apply(fill_batch, confirmed_ids=(
            self.demo['ordem']['id'], self.demo['fill']['id'],
        )).applied)
        override = self.demo['plan'] | {'data': self.demo['plan']['data'] | {'patrimonio': '1'}}
        self.assertEqual(self.session.preview([raw(override)], now=NOW).items[0].code,
                         'UNKNOWN_FIELD')

    def test_late_observations_null_patches_and_corrections(self):
        observation = self.demo['observation']
        self.assertTrue(self.apply(self.preview('observation')).applied)
        row = observation['data']['items'][0]
        for identifier, patch in (
            ('late', row | {'value': '2', 'observed_at': '2026-12-09T10:05:00-03:00'}),
            ('correction', row | {'value': None, 'observed_at': '2026-12-09T10:20:00-03:00'}),
            ('omitted', {key: value for key, value in row.items() if key != 'value'}),
        ):
            msg = observation | {'id': identifier, 'data': {'items': [patch]}}
            if identifier == 'correction':
                msg['corrects'] = observation['id']
            review = self.session.preview([raw(msg)], now=NOW)
            self.assertTrue(self.apply(review).applied)
        state = self.session.export_state('with-history', now=NOW)['data']
        self.assertIsNone(state['observations'][0]['value'])
        self.assertEqual(state['observations'][0]['message_id'], 'correction')
        self.assertEqual(state['records'][1]['effects'], ['LATE_OBSERVATION'])
        self.assertEqual(state['records'][2]['corrects'], observation['id'])

    def test_session_reference_and_temporality_failures(self):
        self.assertEqual(self.preview('evaluation').items[0].code, 'UNKNOWN_REFERENCE')
        plan = self.demo['plan']
        for changes, code in (
            ({'session': 'outra'}, 'SESSION_MISMATCH'),
            ({'created_at': '2026-12-09T12:00:00-03:00'}, 'FUTURE_DATA'),
            ({'data': plan['data'] | {'valid_until': '2026-12-09T10:45:00-03:00'}}, 'EXPIRED_DATA'),
        ):
            with self.subTest(code=code):
                review = self.session.preview([raw(plan | changes)], now=NOW)
                self.assertEqual(review.items[0].code, code)

    def test_stale_snapshot_and_forged_confirmation_field(self):
        self.assertTrue(self.apply(self.preview('plan', 'observation')).applied)
        self.assertTrue(self.apply(self.preview('ordem'), confirmed_ids=('msg-ordem',)).applied)
        self.assertEqual(self.preview('evaluation').items[0].code, 'STALE_SNAPSHOT')
        fill = self.demo['fill']
        forged = fill | {'data': fill['data'] | {'confirmed': True}}
        check = self.session.preview([raw(forged)], now=NOW)
        self.assertEqual(check.items[0].code, 'UNKNOWN_FIELD')

    def test_consultation_is_idempotent_without_changing_snapshot(self):
        query = messages('EXAMPLES.json')['QUERY']['valid']
        original = raw(query)
        before = self.session.export_state('same', now=NOW)
        self.assertTrue(self.apply(self.session.preview([original], now=NOW)).applied)
        self.assertEqual(self.session.export_state('same', now=NOW), before)
        self.assertEqual(self.session.preview([original], now=NOW).items[0].status, 'ALREADY_APPLIED')
        conflict = raw(query | {'origin': 'other-origin'})
        self.assertEqual(self.session.preview([conflict], now=NOW).items[0].code, 'EVENT_CONFLICT')

    def test_export_report_and_pending_keep_references_and_are_outbound_only(self):
        self.assertTrue(self.apply(self.preview('plan', 'observation')).applied)
        examples = messages('EXAMPLES.json')
        for kind, export in (('REPORT', self.session.export_report),
                             ('PENDING', self.session.export_pending)):
            with self.subTest(kind=kind):
                expected = examples[kind]['valid']
                fields = {key: value for key, value in expected['data'].items() if key != 'snapshot_id'}
                message = export(expected['id'], now=expected['created_at'], **fields)
                self.assertEqual(message, expected)
                self.assertEqual(self.session.preview([raw(message)], now=NOW).items[0].code,
                                 'DIRECTION_NOT_ALLOWED')
                with self.assertRaisesRegex(CommunicationError, 'UNKNOWN_REFERENCE'):
                    export('new', now=NOW, **(fields | {'references': ['unknown']}))

    def test_expired_preview_cannot_apply_and_rejected_original_is_returned(self):
        original = raw(self.demo['plan'])
        result = self.session.apply(self.preview('plan'), authorized=True,
                                    now='2026-12-09T16:00:00-03:00')
        self.assertFalse(result.applied)
        self.assertEqual((result.items[0].original, result.items[0].code), (original, 'EXPIRED_DATA'))

    def test_encerramento_requires_human_and_does_not_invent_a_position(self):
        closing = messages('EXAMPLES.json')['CLOSE_PNL']['valid']
        original = raw(closing)
        self.assertEqual(self.session.preview([original], now=NOW).items[0].code, 'UNKNOWN_REFERENCE')
        session = Session(closing['session'], position_ids=(closing['position_id'],))
        review = session.preview([original], now=NOW)
        self.assertEqual(review.items[0].status, 'CONFIRMATION_REQUIRED')
        self.assertFalse(session.apply(review, authorized=True, now=NOW).applied)
        self.assertTrue(session.apply(review, authorized=True, now=NOW,
                                      confirmed_ids=(closing['id'],)).applied)
        record = session.applied_records()[0]
        self.assertEqual((record.original, record.message['data']['pnl']), (original, '-1.00'))
        self.assertNotIn('price', record.message['data'])

    def test_portuguese_keys_are_accepted_and_normalized(self):
        plan = {
            'schema': 'strategos/1', 'id': 'msg-plano', 'tipo': 'PLANO',
            'sessao': self.demo['plan']['session'], 'criado_em': self.demo['plan']['created_at'],
            'origem': 'agente-simulado', 'plano_id': 'plano-1',
            'dados': {
                'ativo': 'SINT3', 'revisao': 1, 'principal': 'Synthetic long hypothesis.',
                'cenarios': [{
                    'id': 'cenario-1', 'lado': 'compra',
                    'entrada': {'minimo': '9.90', 'maximo': '10.00', 'unidade': 'BRL/acao'},
                    'unidade': 'BRL/acao', 'condicoes': [], 'combinacao': 'ALL', 'estado': 'aguardando',
                }],
                'validade': '2026-12-09T16:00:00-03:00',
            },
        }
        normalized = validate(raw(plan))
        self.assertEqual(normalized['type'], 'PLAN')
        self.assertEqual(normalized['data']['asset'], 'SINT3')
        self.assertEqual(normalized['data']['scenarios'][0]['side'], 'buy')

    def test_duplicate_content_inside_the_window_is_a_single_record(self):
        plan = self.demo['plan']
        self.assertTrue(self.apply(self.preview('plan')).applied)
        duplicate = plan
        review = self.session.preview([raw(duplicate)], now=NOW)
        self.assertEqual(review.items[0].status, 'ALREADY_APPLIED')
        self.assertTrue(self.apply(review).applied)
        records = self.session.export_state('after-retry', now=NOW)['data']['records']
        self.assertEqual([item['id'] for item in records], [plan['id']])

    def test_zero_is_known_and_patch_preserves_other_field(self):
        observation = self.demo['observation']
        row = observation['data']['items'][0]
        zero = row | {'field': 'volume_financeiro', 'unit': 'BRL', 'value': '0'}
        first = observation | {'data': {'items': [row, zero]}}
        self.assertTrue(self.apply(self.session.preview([raw(first)], now=NOW)).applied)
        second = observation | {'id': 'price-only', 'data': {'items': [
            row | {'value': '10.00', 'observed_at': '2026-12-09T10:20:00-03:00'},
        ]}}
        self.assertTrue(self.apply(self.session.preview([raw(second)], now=NOW)).applied)
        exported = self.session.export_state('partial-update', now=NOW)['data']['observations']
        self.assertEqual({item['field']: item['value'] for item in exported},
                         {'price': '10.00', 'volume_financeiro': '0'})
