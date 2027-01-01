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
    return dict(schema='strategos/1.2', id=identifier, type=kind, session=SESSION,
                created_at=NOW, origin='fixture', data=data, **refs)


def order(identifier, position='pos-1', *, effect='open', side='buy', hour='10:00', qty=100,
          intent=None):
    data = dict(action='register', asset='VALE3', side=side, quantity=qty, limit_price='10.20',
                unit='BRL/share', operator_declaration='Synthetic fact', timestamp=at(hour),
                position_id=position, operation_id='operacao-1', position_effect=effect)
    if intent is not None:
        data['intent_id'] = intent
    return packet('ORDER', 'msg-' + identifier, data, order_id=identifier)


def change(order_id, action, hour, **fields):
    return packet('ORDER', 'msg-' + action, dict(action=action, operator_declaration='Synthetic fact',
                                                timestamp=at(hour), **fields), order_id=order_id)


def fill(order_id, fill_id, qty, price, hour):
    return packet('FILL', 'msg-' + fill_id, dict(fill_id=fill_id, quantity=qty, price=price,
                                               unit='BRL/share', timestamp=at(hour)), order_id=order_id)


def closing(identifier, qty, hour, **fields):
    return packet('CLOSE_PNL', identifier, dict(quantity=qty, pnl='7.50', base='after_costs',
                                                      timestamp=at(hour), currency='BRL', **fields),
                  position_id='pos-1')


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
        exported = app.export_state('export', now=NOW, detailed=True, **selectors)
        self.assertEqual(validate(json.dumps(exported)), exported)
        return exported['data']['operational']

    def test_order_fill_add_reduce_and_close_by_reported_pl(self):
        with Operations(self.path, SESSION) as app:
            self.assertFalse(apply(app, order('o1'), confirm=False).applied)
            self.assertTrue(apply(app, order('o1')).applied)
            self.assertEqual(self.state(app)['positions'], [])
            self.assertTrue(apply(app, fill('o1', 'f1', 50, '10.00', '10:01')).applied)
            part = self.state(app)
            self.assertEqual(part['orders'][0]['state'], 'PARTIAL')
            self.assertEqual(part['orders'][0]['pending_quantity'], 50)
            self.assertTrue(apply(app, fill('o1', 'f2', 50, '10.10', '10:02')).applied)
            self.assertEqual(self.state(app)['positions'][0]['average_gross_entry_price'], '10.05000000')
            self.assertTrue(apply(app, order('o2', effect='increase', hour='10:03', qty=50),
                                  fill('o2', 'f3', 50, '10.20', '10:04')).applied)
            self.assertTrue(apply(app, order('o3', effect='reduce', side='sell', hour='10:05', qty=50),
                                  fill('o3', 'f4', 50, '10.50', '10:06')).applied)
            self.assertTrue(apply(app, closing('anotacao', 50, '10:07', fill_id='f4')).applied)
            position = self.state(app)['positions'][0]
            self.assertEqual(position['open_quantity'], 100)
            self.assertIsNone(position['remaining_average_price'])
            self.assertTrue(apply(app, closing('sem-price', 100, '10:08')).applied)
            final = self.state(app)
            self.assertEqual(final['positions'][0]['open_quantity'], 0)
            self.assertEqual(final['positions'][0]['state'], 'CLOSED')
            self.assertIsNone(final['positions'][0]['reported_results'][-1]['exit_price'])
        with Operations(self.path, SESSION) as app:
            self.assertEqual(self.state(app), final)

    def test_cancel_request_confirm_and_late_fill_rebuild_timeline(self):
        with Operations(self.path, SESSION) as app:
            self.assertTrue(apply(app, order('o1')).applied)
            self.assertTrue(apply(app, change('o1', 'request_cancel', '10:05')).applied)
            self.assertEqual(self.state(app)['orders'][0]['pending_quantity'], 100)
            self.assertTrue(apply(app, change('o1', 'cancel', '10:06')).applied)
            late = fill('o1', 'antes', 30, '10.00', '10:04')
            self.assertTrue(apply(app, late).applied)
            self.assertTrue(apply(app, fill('o1', 'depois', 90, '10.30', '10:07')).applied)
            snapshot = self.state(app)
            current = snapshot['orders'][0]
            self.assertEqual((current['state'], current['pending_quantity'],
                              current['executed_quantity']), ('CANCELLED', 0, 120))
            issues = {event['message']['id']: event['pending'] for event in snapshot['events']}
            self.assertEqual(issues['msg-antes'], [])
            self.assertIn('FILL_AFTER_CANCEL', issues['msg-depois'])
            self.assertIn('FILL_ABOVE_ORDER', issues['msg-depois'])
            self.assertIn('PRICE_OUTSIDE_ORDER_LIMIT', issues['msg-depois'])
            self.assertEqual(apply(app, late).items[0].status, 'ALREADY_APPLIED')
            conflict = late | {'id': 'id-alternativo'}
            self.assertEqual(apply(app, conflict).items[0].code, 'EVENT_CONFLICT')

    def test_amendment_confirmation_and_correction_preserve_original(self):
        with Operations(self.path, SESSION) as app:
            old_fill = fill('o1', 'f1', 35, '10.00', '10:03')
            self.assertTrue(apply(app, order('o1'), old_fill).applied)
            self.assertTrue(apply(app, change('o1', 'amend', '10:04', quantity=80)).applied)
            self.assertEqual(self.state(app)['orders'][0]['pending_quantity'], 45)
            corrected = old_fill | {'id': 'correcao', 'corrects': old_fill['id'],
                                    'data': old_fill['data'] | {'quantity': 40}}
            self.assertTrue(apply(app, corrected).applied)
            summary = self.state(app)
            self.assertEqual(summary['orders'][0]['pending_quantity'], 40)
            self.assertEqual(summary['positions'][0]['open_quantity'], 40)
            self.assertIn(old_fill, [row['message'] for row in summary['events']])
            self.assertEqual(apply(app, corrected | {'id': 'outra-correcao'}).items[0].code,
                             'STALE_CORRECTION')

    def test_intent_calculation_and_fill_quantities_are_distinct(self):
        fixtures = Path(__file__).resolve().parents[0] / 'fixtures/communication/ROUND_TRIP.json'
        plan = json.loads(fixtures.read_text(encoding='utf-8'))['plan']
        plan.update(session=SESSION, created_at=at('09:00'))
        plan['data'].update(asset='VALE3', valid_until=at('18:00'))
        scenario = plan['data']['scenarios'][0]['id']
        refs = dict(plan_id=plan['plan_id'], base_revision=1)
        with Operations(self.path, SESSION, synthetic_calculator=True) as app:
            self.assertTrue(apply(app, plan).applied)
            calculation = packet('CALCULATION_REQUEST', 'calc', dict(scenario_id=scenario, calculation_mode='capital',
                                 entry='10', exit='10.05', adverse_exit='9.95', objective='25',
                                 selected=500), **refs)
            intention = packet('INTENT', 'intencao', dict(asset='VALE3', side='buy', quantity=500,
                               order_type='limit', limit_price='10.20', unit='BRL/share',
                               scenario_id=scenario, calculo_id='calc'), **refs)
            calculation['created_at'] = at('09:15')
            intention['created_at'] = at('09:30')
            self.assertTrue(apply(app, calculation, intention).applied)
            self.assertEqual(self.state(app)['orders'], [])
            self.assertTrue(apply(app, order('o1', qty=500, intent='intencao'),
                                  fill('o1', 'f1', 450, '10.10', '10:01')).applied)
            exported = self.state(app, plan_id=refs['plan_id'])
            row = exported['orders'][0]
            self.assertEqual((row['required_quantity'], row['admissible_quantity'],
                              row['selected_quantity'], row['executed_quantity']),
                             (600, 400, 500, 450))
            self.assertIn('FILL_ABOVE_ADMISSIBLE', exported['events'][-1]['pending'])

    def test_unknown_fill_price_is_pending_and_observation_cannot_fill_order(self):
        with Operations(self.path, SESSION) as app:
            self.assertTrue(apply(app, order('o1')).applied)
            observation = packet('OBSERVATION', 'observado', {'items': [
                dict(asset='VALE3', field='price', value='10.20', unit='BRL/share', observed_at=NOW,
                     source='fixture', valid_until=at('18:00')),
            ]})
            self.assertTrue(apply(app, observation).applied)
            self.assertEqual(self.state(app)['orders'][0]['executed_quantity'], 0)
            self.assertTrue(apply(app, fill('o1', 'pendente', 30, None, '10:01')).applied)
            state = self.state(app)
            self.assertEqual(state['positions'][0]['open_quantity'], 30)
            self.assertIsNone(state['positions'][0]['average_gross_entry_price'])
            self.assertIn('UNKNOWN_FILL_PRICE', state['events'][-1]['pending'])

    def test_fact_before_local_order_registration_is_kept_as_pending(self):
        with Operations(self.path, SESSION) as app:
            self.assertTrue(apply(app, fill('o1', 'f-cedo', 30, '10.00', '10:03')).applied)
            pending = self.state(app)
            self.assertEqual(pending['positions'], [])
            self.assertIsNone(pending['events'][0]['asset'])
            self.assertIn('ORDER_NOT_YET_RECORDED', pending['events'][0]['pending'])
            self.assertTrue(apply(app, order('o1')).applied)
        with Operations(self.path, SESSION) as app:
            reconciled = self.state(app)
            self.assertEqual(reconciled['positions'][0]['open_quantity'], 30)
            self.assertEqual(reconciled['events'][-1]['pending'], [])

    def test_cancel_after_full_fill_keeps_executed_state(self):
        with Operations(self.path, SESSION) as app:
            self.assertTrue(apply(app, order('o1'), fill('o1', 'f1', 100, '10', '10:01'),
                                  change('o1', 'cancel', '10:02')).applied)
            summary = self.state(app)
            self.assertEqual(summary['orders'][0]['state'], 'FILLED')
            self.assertIn('UPDATE_ON_FILLED_ORDER', summary['events'][-1]['pending'])
