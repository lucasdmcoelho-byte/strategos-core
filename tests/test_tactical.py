"""Synthetic fixtures from the approved calculation acceptance cases."""
import unittest
from dataclasses import replace
from decimal import Decimal as D, Inexact, localcontext

import strategos as core


def fixture():
    return core.Scenario(
        'synthetic-scenario', core.Config('synthetic-instrument', 100, D('.01'), 1000000, D('1000')),
        core.Costs('synthetic-costs', D('2'), D('.0001')), 1, D('10'), D('10.05'),
    )


class ObjectiveTests(unittest.TestCase):
    def test_missing_goal_is_indeterminate(self):
        self.assertEqual(core.by_objective(fixture()).reason, 'DADOS_INSUFICIENTES:OBJETIVO')

    def test_N05_minimum_lot_for_goal(self):
        provision = core.FixedProvision('synthetic-zero', D('0'))
        with localcontext() as ctx:
            ctx.prec = 2
            ctx.traps[Inexact] = True
            result = core.by_objective(fixture(), D('25'), provision=provision)
            self.assertEqual(ctx.prec, 2)
        self.assertEqual(result.status, 'CALCULADO')
        self.assertEqual(result.required_quantity, 600)
        self.assertEqual(result.calculation.L, D('26.797000'))
        self.assertEqual(result.calculation.config_ids[-1], provision.id)
        self.assertEqual(core.by_quantity(fixture(), 500).N, D('21.997500'))

    def test_P08_distinguishes_no_solution_from_domain_limit(self):
        s = fixture()
        provision = core.FixedProvision('synthetic-zero', D('0'))
        limited = replace(s, config=replace(s.config, max_quantity=500))
        adverse = replace(s, exit=D('9.95'))
        self.assertEqual(core.by_objective(limited, D('25'), provision=provision).status,
                         'FORA_DO_DOMINIO_CALCULAVEL')
        self.assertEqual(core.by_objective(adverse, D('25'), provision=provision).status,
                         'SEM_SOLUCAO')

    def test_P10_unknown_provision_and_explicit_signed_variation(self):
        result = core.by_objective(fixture(), D('25'))
        self.assertEqual((result.status, result.reason, result.required_quantity),
                         ('INDETERMINADO', 'CONFIGURACAO_PENDENTE:PROVISAO', None))
        provision = core.FixedProvision('synthetic-release', D('-5'))
        result = core.by_objective(fixture(), D('25'), provision=provision)
        self.assertEqual((result.required_quantity, result.calculation.L), (500, D('26.997500')))
        for bad in (True, 25.0, D('NaN'), D('-1')):
            with self.subTest(bad=bad), self.assertRaises(core.CalculationError):
                core.by_objective(fixture(), bad, provision=provision)


class DisplacementTests(unittest.TestCase):
    def test_omitted_quantity_or_goal_is_indeterminate(self):
        self.assertEqual(core.by_displacement(fixture(), goal=D(20)).reason,
                         'DADOS_INSUFICIENTES:QUANTIDADE')
        self.assertEqual(core.by_displacement(fixture(), 400).reason,
                         'DADOS_INSUFICIENTES:OBJETIVO')

    def test_N06_minimum_tick_for_goal(self):
        provision = core.FixedProvision('synthetic-zero', D('0'))
        result = core.by_displacement(fixture(), 400, D('20'), provision=provision)
        self.assertEqual((result.status, result.displacement, result.exit_price),
                         ('CALCULADO', D('.06'), D('10.06')))
        self.assertEqual(result.calculation.L, D('21.197600'))
        self.assertEqual(core.by_quantity(fixture(), 400).N, D('17.198000'))

    def test_sale_and_boundaries(self):
        s = replace(fixture(), direction=-1, exit=D('9.95'))
        provision = core.FixedProvision('synthetic-zero', D('0'))
        result = core.by_displacement(s, 400, D('20'), provision=provision)
        self.assertEqual((result.displacement, result.exit_price, result.calculation.L),
                         (D('.06'), D('9.94'), D('21.202400')))
        self.assertEqual(core.by_displacement(s, 100, D('1000'), provision=provision).status,
                         'SEM_SOLUCAO')
        buy = replace(fixture(), config=replace(s.config, max_price=D('10.05')))
        self.assertEqual(core.by_displacement(buy, 400, D('20'), provision=provision).status,
                         'FORA_DO_DOMINIO_CALCULAVEL')

    def test_skips_ticks_outside_supported_price_precision(self):
        config = core.Config('synthetic-wide', 1, D('.01'), 1, D('10000000000000001'))
        s = core.Scenario('synthetic-wide', config, core.Costs('synthetic-free', D(0), D(0)),
                          1, D('10000000000000000'), config.max_price)
        result = core.by_displacement(s, 1, D('.01'), provision=core.FixedProvision('zero', D(0)))
        self.assertEqual((result.exit_price, result.displacement),
                         (D('10000000000000000.1'), D('.1')))

    def test_missing_parameters_and_invalid_quantity(self):
        self.assertEqual(core.by_displacement(fixture(), 400, D('20')).reason,
                         'CONFIGURACAO_PENDENTE:PROVISAO')
        self.assertEqual(core.by_displacement(fixture(), None, D('20')).reason,
                         'DADOS_INSUFICIENTES:QUANTIDADE')
        with self.assertRaises(core.CalculationError):
            core.by_displacement(fixture(), 401, D('20'))


class RiskTests(unittest.TestCase):
    def test_P09_uses_execution_price_once_and_compares_unrounded_risk(self):
        s = fixture()
        inputs = dict(adverse_exit=D('9.95'), trade_budget=D('30'))
        at_limit = core.by_risk(s, daily_budget=D('27.997500'), **inputs)
        below_limit = core.by_risk(s, daily_budget=D('27.997499'), **inputs)
        self.assertEqual((at_limit.risk_quantity, at_limit.estimated_loss), (500, D('27.997500')))
        self.assertEqual(below_limit.risk_quantity, 400)

    def test_N07_both_budgets_and_lot_boundary(self):
        s = fixture()
        for trade, daily in (('30', '40'), ('40', '30')):
            with self.subTest(trade=trade, daily=daily):
                result = core.by_risk(s, adverse_exit=D('9.95'), trade_budget=D(trade),
                                      daily_budget=D(daily))
                self.assertEqual((result.status, result.risk_quantity, result.estimated_loss),
                                 ('CALCULADO', 500, D('27.997500')))
        self.assertEqual(core.by_quantity(replace(s, exit=D('9.95')), 600).N, D('-33.197000'))

    def test_missing_risk_inputs_zero_capacity_and_sale(self):
        s = fixture()
        self.assertEqual(core.by_risk(s, trade_budget=D(30), daily_budget=D(30)).reason,
                         'DADOS_INSUFICIENTES:SAIDA_ADVERSA')
        self.assertEqual(core.by_risk(s, adverse_exit=D('9.95'), daily_budget=D(30)).reason,
                         'CONFIGURACAO_PENDENTE:RISCO_POR_OPERACAO')
        self.assertEqual(core.by_risk(s, adverse_exit=D('9.95'), trade_budget=D(30)).reason,
                         'CONFIGURACAO_PENDENTE:RISCO_DIARIO')
        result = core.by_risk(s, adverse_exit=D('9.95'), trade_budget=D(30), daily_budget=D(0))
        self.assertEqual((result.risk_quantity, result.estimated_loss), (0, D(0)))
        short = replace(s, direction=-1)
        result = core.by_risk(short, adverse_exit=D('10.05'), trade_budget=D(30),
                              daily_budget=D(30))
        self.assertEqual((result.risk_quantity, result.estimated_loss), (500, D('28.002500')))
        with self.assertRaisesRegex(core.CalculationError, 'DIRECAO_INCOERENTE'):
            core.by_risk(short, adverse_exit=D('9.95'), trade_budget=D(30), daily_budget=D(30))

    def test_risk_accepts_only_valid_prices_and_budgets(self):
        for changes in ({'adverse_exit': D('9.951')}, {'trade_budget': False},
                        {'trade_budget': D('-1')}, {'daily_budget': D('Infinity')}):
            inputs = dict(adverse_exit=D('9.95'), trade_budget=D(30), daily_budget=D(30))
            with self.subTest(changes=changes), self.assertRaises(core.CalculationError):
                core.by_risk(fixture(), **(inputs | changes))


class CapitalTests(unittest.TestCase):
    def test_N08_exposure_known_without_margin_or_liquidity(self):
        result = core.by_capital(fixture(), exposure_budget=D('4000'))
        self.assertEqual(result.exposure_quantity, 400)
        self.assertIsNone(result.admissible_quantity)
        self.assertIsNone(result.calculation)
        self.assertEqual(result.status, 'ADMISSIBILIDADE_INDETERMINADA')
        self.assertIn('CONFIGURACAO_PENDENTE:MARGEM', result.reasons)
        self.assertIn('DADOS_INSUFICIENTES:LIQUIDEZ', result.reasons)

    def test_N09_and_P01_goal_never_changes_capacity(self):
        inputs = dict(exposure_budget=D('4000'), margin_quantity_limit=450,
                      liquidity_quantity_limit=700, adverse_exit=D('9.95'),
                      trade_budget=D('30'), daily_budget=D('30'),
                      provision=core.FixedProvision('synthetic-zero', D('0')))
        incompatible = core.by_capital(fixture(), goal=D('25'), selected_quantity=400, **inputs)
        compatible = core.by_capital(fixture(), goal=D('15'), selected_quantity=400, **inputs)
        self.assertEqual((incompatible.risk_quantity, incompatible.exposure_quantity,
                          incompatible.margin_quantity, incompatible.liquidity_quantity),
                         (500, 400, 400, 700))
        self.assertEqual((incompatible.required_quantity, incompatible.admissible_quantity,
                          incompatible.selected_quantity), (600, 400, 400))
        self.assertEqual(incompatible.objective_status, 'META_INCOMPATIVEL')
        self.assertEqual(compatible.objective_status, 'META_COMPATIVEL')
        self.assertEqual(compatible.admissible_quantity, 400)
        self.assertEqual(incompatible.calculation.L, D('17.198000'))

    def test_P02_P05_and_P10_selection_is_preserved_and_provision_is_optional_for_capacity(self):
        inputs = dict(exposure_budget=D('4000'), liquidity_quantity_limit=700,
                      adverse_exit=D('9.95'), trade_budget=D('30'), daily_budget=D('30'))
        unknown = core.by_capital(fixture(), selected_quantity=500, **inputs)
        self.assertEqual((unknown.risk_quantity, unknown.exposure_quantity), (500, 400))
        self.assertIsNone(unknown.admissible_quantity)
        self.assertEqual(unknown.selection_status, 'ADMISSIBILIDADE_INDETERMINADA')
        result = core.by_capital(fixture(), margin_quantity_limit=400, selected_quantity=500,
                                 goal=D('25'), **inputs)
        self.assertEqual((result.admissible_quantity, result.selected_quantity), (400, 500))
        self.assertEqual(result.selection_status, 'QUANTIDADE_SELECIONADA_EXCEDENTE')
        self.assertEqual(result.calculation.N, D('17.198000'))
        self.assertIsNone(result.calculation.L)
        self.assertIsNone(result.required_quantity)
        self.assertEqual(result.objective_status, 'INDETERMINADO')
        self.assertEqual(result.objective_reason, 'CONFIGURACAO_PENDENTE:PROVISAO')

    def test_zero_capacity_and_invalid_limits(self):
        inputs = dict(exposure_budget=D('4000'), liquidity_quantity_limit=0,
                      adverse_exit=D('9.95'), trade_budget=D('30'), daily_budget=D('30'))
        result = core.by_capital(fixture(), margin_quantity_limit=400, **inputs)
        self.assertEqual((result.status, result.admissible_quantity, result.calculation),
                         ('CALCULADO', 0, None))
        for bad in (True, -1, 400.0, D('400')):
            with self.subTest(bad=bad), self.assertRaises(core.CalculationError):
                core.by_capital(fixture(), margin_quantity_limit=bad, **inputs)
