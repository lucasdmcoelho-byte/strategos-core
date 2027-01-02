from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D
import unittest

from strategos.reconciliation import Journal, Reversal
from strategos.tax_provision import TaxEvidence, TaxPolicy, estimate_projected, project_month
from test_reconciliation import AS_OF, DAY, START, LONG, PositionKey, movement, report, stamp


def policy(**changes):
    return replace(TaxPolicy('provision', 'sintetica-v1', 'conta', DAY, D('.20'), (), (),
                             coverage_complete=True), **changes)


def day_records(day, net, *, key=LONG, eligible=True):
    other = PositionKey(key.account, f'{key.position}-{day}', f'{key.operation}-{day}', key.side)
    opening = movement(f'e-{day}', day * 10, 1, '10', key=other)
    reduction = movement(f'r-{day}', day * 10 + 1, 1, None, key=other, close=True, eligible=eligible)
    raw = report(f'p-{day}', reduction.economic_id, 1, net, minute=day * 10 + 2, key=other)
    competence = DAY + timedelta(days=day - 1)
    return tuple(replace(item, stamp=replace(item.stamp, competence=competence,
                         fact_at=item.stamp.fact_at + timedelta(days=day - 1),
                         discovered_at=item.stamp.discovered_at + timedelta(days=day - 1),
                         reconciled_at=item.stamp.reconciled_at + timedelta(days=day - 1),
                         applied_at=item.stamp.applied_at + timedelta(days=day - 1)))
                 for item in (opening, reduction, raw))


class TaxTests(unittest.TestCase):
    def test_T24_three_days_release_separate_from_targets(self):
        ledger = Journal().append(*day_records(1, '100'), *day_records(2, '-50'), *day_records(3, '100'))
        balances = project_month(ledger.snapshot('conta', as_of=AS_OF + timedelta(days=1)), policy())
        self.assertEqual([row.estimated_tax for row in balances.days], [D(20), D(10), D(30)])
        self.assertEqual([row.for_target for row in balances.days], [D(80), D(-50), D(80)])
        self.assertEqual([row.release for row in balances.days], [D(0), D(10), D(0)])
        self.assertEqual((balances.eligible_net, balances.estimated_tax, balances.month_after_provision),
                         (D(150), D(30), D(120)))
        self.assertEqual(sum(row.for_target for row in balances.days), D(110))

    def test_T14_confirmed_irrf_not_deducted_twice_and_actual_separate(self):
        ledger = Journal().append(*day_records(1, '100')).snapshot('conta', as_of=AS_OF)
        base = policy(confirmed_irrf=(TaxEvidence('irrf', 'source', D(1)),),
                      tax_reported=TaxEvidence('real', 'source-sintetica', D('22')))
        result = project_month(ledger, base)
        self.assertEqual((result.estimated_tax, result.irrf, result.additional_provision,
                          result.month_after_provision, result.days[0].for_target),
                         (D(20), D(1), D(19), D(80), D(80)))
        self.assertEqual(result.tax_reported.amount, D(22))
        unknown = project_month(ledger, policy(confirmed_irrf=None))
        self.assertIsNone(unknown.additional_provision)
        self.assertEqual(unknown.estimated_tax, D(20))

    def test_documented_losses_only_and_unknown_basis(self):
        ledger = Journal().append(*day_records(1, '100')).snapshot('conta', as_of=AS_OF)
        result = project_month(ledger, policy(documented_losses=(TaxEvidence('perda', 'origin-anterior', D(30)),)))
        self.assertEqual((result.taxable_base, result.estimated_tax), (D(70), D(14)))
        for configured in (policy(documented_losses=None), policy(rate=None), policy(coverage_complete=False)):
            result = project_month(ledger, configured)
            self.assertIsNone(result.estimated_tax)
            self.assertIsNone(result.days[0].for_target)
        self.assertEqual(estimate_projected(D(100), policy()), D(20))
        self.assertEqual(estimate_projected(D(-100), policy()), D(0))

    def test_T27_previous_period_correction_stays_on_economic_date(self):
        old = day_records(1, '-20')
        prior = Journal().append(*old)
        reversal = Reversal('estorno-antigo', old[-1].id, old[-1].key, stamp(12, late=40), 'correction')
        correction = replace(old[-1], id='ajuste-antigo', amount=D(-12), supersedes=None,
                             stamp=stamp(13, late=40))
        corrected = prior.append(reversal, correction)
        before = prior.snapshot('conta', as_of=AS_OF)
        after = corrected.snapshot('conta', as_of=START + timedelta(days=41))
        self.assertEqual([x.amount for x in before.risk_inputs(DAY)[0]], [D(20)])
        self.assertEqual([x.amount for x in after.risk_inputs(DAY)[0]], [D(12)])
        self.assertEqual(after.risk_inputs(DAY + timedelta(days=40))[0], ())
        self.assertEqual(after.adjustments_since(before)[0].competence, DAY)
        self.assertEqual(project_month(after, policy()).days[0].net, D(-12))
        next_policy = policy(month=date(2027, 1, 1))
        next_month = project_month(after, next_policy)
        self.assertEqual((next_month.days, next_month.eligible_net), ((), D(0)))

    def test_eligibility_scope_and_missing_reconciliation(self):
        records = (*day_records(1, '100', eligible=False), *day_records(2, '12', eligible=None))
        result = project_month(Journal().append(*records).snapshot('conta', as_of=AS_OF), policy())
        self.assertEqual(result.days[0].for_target, D(100))
        self.assertIsNone(result.days[1].for_target)
        self.assertIsNone(result.eligible_net)

    def test_unassociated_report_does_not_certify_month_at_zero(self):
        report_only = report('sem-link', 'reducao-a-conciliar', 100, '-20')
        ledger = Journal().append(report_only).snapshot('conta', as_of=AS_OF)
        result = project_month(ledger, policy())
        self.assertIsNone(result.net)
        self.assertIsNone(result.estimated_tax)
        self.assertIn('ECONOMIC_LINK_PENDING', result.reasons)
