from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
import unittest

from strategos.treasury import TreasuryError
from strategos.reconciliation import Journal, Reversal
from test_reconciliation import AS_OF, START, charge, movement, report, project, stamp


class ReconciliationGuards(unittest.TestCase):
    def test_net_cannot_exceed_gross_less_known_cost(self):
        entry = movement('e', 1, 1, '10', complete=False)
        reduction = movement('r', 2, 1, '20', close=True)
        cost = charge('c', 'r', '2', minute=2)
        bad = project(entry, reduction, cost, report('relato', 'r', 1, '20'))
        row = bad.outcomes[0]
        self.assertEqual((row.gross, row.known_exit_cost, row.reconciled_net), (D(10), D(2), None))
        self.assertEqual(row.status, 'INCOMPATIBLE')
        legitimate = project(entry, reduction, cost, report('relato', 'r', 1, '8'))
        self.assertEqual(legitimate.outcomes[0].reconciled_net, D(8))

    def test_adjustments_require_matching_history_at_previous_cutoff(self):
        old = Journal().append(movement('e', 1, 1, '10')).snapshot('conta', as_of=START + timedelta(hours=1))
        unrelated = project(movement('e', 1, 1, '9'), movement('r', 2, 1, '20', close=True))
        backdated = project(movement('e', 1, 1, '10'), movement('r', 2, 1, '20', close=True))
        for view in (unrelated, backdated):
            with self.subTest(view=view), self.assertRaisesRegex(TreasuryError, 'HISTORY_WITHOUT_CONTINUITY'):
                view.adjustments_since(old)
        empty = Journal().snapshot('conta', as_of=START)
        with self.assertRaisesRegex(TreasuryError, 'HISTORY_WITHOUT_CONTINUITY'):
            backdated.adjustments_since(empty)
        self.assertEqual(old.adjustments_since(old), ())

    def test_closed_posting_correction_requires_an_explicit_reversal(self):
        closed = movement('closed', 1, 1, '10')
        correction = replace(closed, id='corrected', supersedes=closed.id, price=D('11'),
                             stamp=stamp(2, late=1))
        with self.assertRaisesRegex(TreasuryError, 'CLOSED_RECORD_REQUIRES_REVERSAL'):
            Journal().append(closed).append(correction)

    def test_dependents_must_be_reversed_before_their_opening_posting(self):
        opening = movement('opening', 1, 2, '10')
        reduction = movement('reduction', 2, 1, '11', close=True)
        reversal = Reversal('storno-opening', opening.id, opening.key, stamp(3, late=1), 'correction')
        with self.assertRaisesRegex(TreasuryError, 'DEPENDENT_POSTINGS_REQUIRE_REVERSAL'):
            Journal().append(opening, reduction, reversal)
