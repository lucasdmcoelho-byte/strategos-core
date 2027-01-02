from datetime import timedelta
from dataclasses import replace
from decimal import Decimal as D
import unittest

import test_treasury_integration as fixtures
from strategos.tariff_profile import AccountTariff, PROFILE
from strategos.desktop_adapter import settlement_charges
from strategos.tax_provision import TaxPolicy
from strategos.treasury import MoneyObservation, TreasuryError, Verification
from test_treasury_domain import evidence, settings


class FinancialProfileIntegration(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.IntegrationTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def test_planning_and_account_evidence_are_distinct(self):
        f = self.fixture
        with f.app() as app:
            f.start(app, tariff_profile=PROFILE.id)
            quote = app.quote('plan-PETR4', 1, 'c', selected=10, goal=D('10'))
            self.assertEqual(quote.cost_basis, 'DOCUMENTED_ESTIMATE')
            self.assertGreater(quote.scenarios[1].C, D(0))
            self.assertIsNotNone(quote.calculation.required_quantity)
            self.assertIsNone(quote.allocation)
            self.assertIn('DOCUMENTED_TARIFF_DOES_NOT_AUTHORIZE', quote.reasons)
            # Public edition: call the planning function directly instead of the
            # desk question parser of the assistant layer, which is not part of this repository.
            planning = app.financial_planning({'PETR4', 'VALE3'}, goal=D('12.00'), quantities={'PETR4': 10})
            self.assertEqual(planning['remaining_goal']['goal'], D(150))
            self.assertEqual(planning['objective_distribution'], {'PETR4': D(6), 'VALE3': D(6)})
            self.assertEqual(planning['possibility_matrix'][0]['projections'][1]['gross'], D(10))
            terms = AccountTariff(evidence('conta-tarifa'), 'PETR4', 1, 'share', f.now.date().replace(day=1),
                                  D('400000'), D(0), D(0), D(0))
            app.publish_account_tariff(terms, authorized=True)
        with f.app() as app:
            quote = app.quote('plan-PETR4', 1, 'c', selected=10)
            self.assertEqual(quote.cost_basis, 'ACCOUNT_APPROVED')
            self.assertEqual(quote.scenarios[1].C, D('.04725'))
            self.assertIsNotNone(quote.allocation)
            f.now += timedelta(days=32)
            self.assertEqual(app.tariff_cost(settings(id='fixture'), 'PETR4', 1)[0], 'UNDETERMINED')

    def test_profile_has_no_implicit_numerical_cost_for_unknown_product(self):
        f = self.fixture
        with f.app() as app:
            config = settings()
            equity = MoneyObservation(evidence('test-equity'), D(2000))
            app.confirm_opening(app.preview_opening(config, equity, tariff_profile=PROFILE.id), authorized=True)
            self.assertEqual(app.tariff_cost(config, 'WINZ26', 1), ('UNDETERMINED', None))

    def test_expired_account_tariff_blocks_calculation_instead_of_reusing_saved_rate(self):
        f = self.fixture
        with f.app() as app:
            f.start(app, tariff_profile=PROFILE.id)
            month = f.now.date().replace(day=1)
            expires = f.now + timedelta(minutes=1)
            proof = replace(evidence('tarifa-expirada', valid_until=expires),
                            observed_at=f.now, recorded_at=f.now)
            terms = AccountTariff(proof, 'VALE3', 1, 'share', month, D(0), D(0), D(0), D(0))
            app.publish_account_tariff(terms, authorized=True)
            f.now = expires + timedelta(seconds=1)

            basis, costs = app.tariff_cost(settings(id='fixture'), 'VALE3', 1)
            quote = f.quote(app)

        self.assertEqual((basis, costs), ('UNDETERMINED', None))
        self.assertIn('UNDETERMINED_TARIFF', quote.reasons)
        self.assertIsNone(quote.calculation)
        self.assertIsNone(quote.allocation)

    def test_profile_estimate_blocks_reserve_and_reconciliation_uses_confirmed_costs(self):
        f = self.fixture
        with f.app() as app:
            f.start(app, tariff_profile=PROFILE.id)
            month = f.now.date().replace(day=1)
            app.set_policy('tax', TaxPolicy('policy', 'v1', 'conta', month, D('.20'), (), (), True))
            self.assertEqual(app.financial_planning({'VALE3'})['remaining_goal']['remaining'], D(150))
            documentary = f.quote(app)
            with self.assertRaisesRegex(TreasuryError, 'INADMISSIBLE_PARTICIPATION'):
                app.authorize('blocked', 'intencao-VALE3', documentary, authorized=True)
            proof = evidence('fixture-tariff', valid_until=f.now + timedelta(minutes=5))
            terms = AccountTariff(proof, 'VALE3', 1, 'share', month, D(0), D(0), D(0), D(0))
            with self.assertRaisesRegex(TreasuryError, 'AUTHORIZATION_REQUIRED'):
                app.publish_account_tariff(terms)
            app.publish_account_tariff(terms, authorized=True)
            confirmed = f.quote(app)
            self.assertEqual(confirmed.scenarios[1].C, D('.2898'))
            self.assertEqual(confirmed.allocation.risk, D('60.27'))
            app.authorize('reserve', 'intencao-VALE3', confirmed, authorized=True)
            self.assertTrue(f.apply(app, f.order(), f.fill('ordem', 'ent', 60, '10')).applied)
            entry = settlement_charges(app, 'ent', '[{"id":"cost-in","economic":"in","value":"0.10"}]')
            app.settle('entry-cost', 'ent', costs_complete=True, charges=entry, confirmed=True)
            f.now += timedelta(minutes=6)
            self.assertIn('UNDETERMINED_TARIFF', f.quote(app).reasons)
            self.assertTrue(f.apply(app, f.order('exit', effect='reduce', side='sell', intent=None),
                                    f.fill('exit', 'out', 60, '11')).applied)
            exit_cost = settlement_charges(app, 'out', '[{"id":"cost-out","economic":"out","value":"0.19"}]')
            app.settle('exit-cost', 'out', costs_complete=True, charges=exit_cost, eligible=True, confirmed=True)
            summary = app.summary()
            self.assertEqual((summary.gross, summary.net, summary.target_today.for_target),
                             (D(60), D('59.71'), D('47.77')))
            self.assertEqual(summary.financial.commitments[0].open_quantity, 0)
            self.assertEqual(app.financial_planning({'VALE3'})['remaining_goal']['remaining'], D('102.23'))
        with f.app() as app:
            self.assertEqual(app.summary(), summary)

    def test_conflicting_evidence_supersedes_prior_quote(self):
        f = self.fixture
        with f.app() as app:
            f.start(app, tariff_profile=PROFILE.id)
            month = f.now.date().replace(day=1)
            record = AccountTariff(evidence('old-terms'), 'VALE3', 1, 'share', month, D(0), D(0), D(0), D(0))
            app.publish_account_tariff(record, authorized=True)
            old = f.quote(app)
            disputed = replace(evidence('disputed-terms'), verification=Verification.CONFLICTING)
            app.publish_account_tariff(replace(record, evidence=disputed, adtv=None), authorized=True)
            self.assertIn('UNDETERMINED_TARIFF', f.quote(app).reasons)
            with self.assertRaisesRegex(TreasuryError, 'QUOTE_MISMATCH'):
                app.authorize('stale-quote', 'intencao-VALE3', old, authorized=True)
