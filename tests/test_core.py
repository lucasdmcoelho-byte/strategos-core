"""All inputs below are synthetic; none represent financial policy."""
import importlib.util
import unittest
from decimal import Decimal as D


class QuantitySlice(unittest.TestCase):
    def test_N01_N02_N03_N04_integral_results(self):
        self.assertIsNotNone(importlib.util.find_spec('strategos'), 'core not implemented')
        from strategos import Config, Costs, Scenario, by_quantity, display
        config = Config('synthetic-instrument-v1', 100, D('.01'), 1000000, D('1000'))
        costs = Costs('synthetic-cost-v1', D('2'), D('.0001'))
        for direction, q, exit_, gross, fee, net, shown in [
            (1, 100, '10.10', '10', '2.201000', '7.799000', '7.80'),
            (-1, 100, '9.90', '10', '2.199000', '7.801000', '7.80'),
            (1, 100, '9.90', '-10', '2.199000', '-12.199000', '-12.20'),
            (1, 400, '10.05', '20', '2.802000', '17.198000', '17.20'),
        ]:
            with self.subTest(direction=direction, q=q, exit=exit_):
                s = Scenario('synthetic-scenario', config, costs, direction, D('10'), D(exit_))
                r = by_quantity(s, q)
                self.assertEqual((r.B, r.C, r.N), (D(gross), D(fee), D(net)))
                self.assertEqual(display(r.N), shown)
                self.assertIsNone(r.L)
                self.assertIsNone(r.delta_T)
                self.assertEqual(r.reason, 'PENDING_CONFIGURATION:PROVISION')
                self.assertEqual(r.schema_version, 'strategos.core/1.0')
                self.assertEqual(r.scenario_id, s.id)
                self.assertEqual(r.config_ids, ('synthetic-instrument-v1', 'synthetic-cost-v1', None))


if __name__ == '__main__':
    unittest.main()
