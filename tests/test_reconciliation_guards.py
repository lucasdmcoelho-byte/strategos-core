from datetime import timedelta
from decimal import Decimal as D
import unittest

from strategos.treasury import TreasuryError
from strategos.reconciliation import Journal
from test_reconciliation import AS_OF, START, charge, movement, report, project


class ReconciliationGuards(unittest.TestCase):
    def test_net_cannot_exceed_gross_less_known_cost(self):
        entry = movement('e', 1, 1, '10', complete=False)
        reduction = movement('r', 2, 1, '20', close=True)
        cost = charge('c', 'r', '2', minute=2)
        bad = project(entry, reduction, cost, report('relato', 'r', 1, '20'))
        row = bad.outcomes[0]
        self.assertEqual((row.gross, row.known_exit_cost, row.reconciled_net), (D(10), D(2), None))
        self.assertEqual(row.status, 'INCOMPATIVEL')
        legitimate = project(entry, reduction, cost, report('relato', 'r', 1, '8'))
        self.assertEqual(legitimate.outcomes[0].reconciled_net, D(8))

    def test_adjustments_require_matching_history_at_previous_cutoff(self):
        old = Journal().append(movement('e', 1, 1, '10')).snapshot('conta', as_of=START + timedelta(hours=1))
        unrelated = project(movement('e', 1, 1, '9'), movement('r', 2, 1, '20', close=True))
        backdated = project(movement('e', 1, 1, '10'), movement('r', 2, 1, '20', close=True))
        for view in (unrelated, backdated):
            with self.subTest(view=view), self.assertRaisesRegex(TreasuryError, 'HISTORICO_SEM_CONTINUIDADE'):
                view.adjustments_since(old)
        empty = Journal().snapshot('conta', as_of=START)
        with self.assertRaisesRegex(TreasuryError, 'HISTORICO_SEM_CONTINUIDADE'):
            backdated.adjustments_since(empty)
        self.assertEqual(old.adjustments_since(old), ())
