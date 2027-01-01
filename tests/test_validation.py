import unittest
from dataclasses import replace
from decimal import Decimal as D, localcontext, Inexact
import strategos as core


def fixture():
    return core.Scenario('synthetic-s1', core.Config('synthetic-i1', 100, D('.01'), 1000000, D('1000')),
                         core.Costs('synthetic-c1', D('2'), D('.0001')), 1, D('10'), D('10.10'))


class ValidationSlice(unittest.TestCase):
    def test_invalid_quantities(self):
        for q in [True, False, 100.0, D('100'), '100', 0, -100, 101, 1000100, 10**100]:
            with self.subTest(q=q), self.assertRaises(ValueError):
                core.by_quantity(fixture(), q)

    def test_finite_strict_decimal_prices(self):
        for value in [10.0, 10, '10', True, D('NaN'), D('sNaN'), D('Infinity'), D('-Infinity'), D('0'), D('-1'), D('10.001'), D('1001'), D('1e9999')]:
            with self.subTest(value=str(value)), self.assertRaises(ValueError):
                replace(fixture(), entry=value)

    def test_invalid_direction(self):
        for value in [0, 2, True, 1.0, '1']:
            with self.subTest(value=value), self.assertRaises(ValueError):
                replace(fixture(), direction=value)

    def test_config_domain_and_types(self):
        c = fixture().config
        for changes in [dict(lot=True), dict(lot=0), dict(lot=1.0), dict(tick=D('0')),
                        dict(tick=D('NaN')), dict(max_quantity=True), dict(max_quantity=10**13),
                        dict(max_quantity=99), dict(max_price=D('-1')), dict(max_price=D('10.001')),
                        dict(id=''), dict(tick=D('.000000001'))]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replace(c, **changes)

    def test_cost_domain(self):
        for changes in [dict(fixed=D('-1')), dict(fixed=2), dict(bilateral_rate=D('-1')),
                        dict(bilateral_rate=D('1')), dict(bilateral_rate=D('NaN')),
                        dict(fixed=D('1234567890123456789'))]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replace(fixture().costs, **changes)

    def test_unknown_fields_not_silently_discarded(self):
        with self.assertRaises(TypeError):
            core.Config('i', 100, D('.01'), 1000, D('20'), financial_override=True)

    def test_context_independent_and_not_mutated(self):
        with localcontext() as ctx:
            ctx.prec = 2
            ctx.traps[Inexact] = True
            r = core.by_quantity(fixture(), 100)
            self.assertEqual(r.N, D('7.799000'))
            self.assertEqual(core.display(r.N), '7.80')
            self.assertEqual(ctx.prec, 2)
            self.assertFalse(ctx.flags[Inexact])

    def test_new_entry_reference_coherence(self):
        self.assertTrue(hasattr(core, 'validate_new_entry'), 'reference validation missing')
        s = fixture()
        core.validate_new_entry(s, target=D('10.10'), invalidation=D('9.90'), displacement=D('.10'))
        short = replace(s, direction=-1, exit=D('9.90'))
        core.validate_new_entry(short, target=D('9.90'), invalidation=D('10.10'), displacement=D('.10'))
        for target, invalidation, move, code in [
            ('9.90', '9.80', '.10', 'DIRECAO_INCOERENTE'),
            ('10.10', '10.20', '.10', 'DIRECAO_INCOERENTE'),
            ('10.10', '9.90', '.20', 'ENTRADA_INVALIDA'),
            ('10.101', '9.90', '.101', 'PRECO_FORA_DA_GRADE')]:
            with self.subTest(code=code), self.assertRaisesRegex(ValueError, code):
                core.validate_new_entry(s, target=D(target), invalidation=D(invalidation), displacement=D(move))
