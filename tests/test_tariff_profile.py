from dataclasses import replace
from datetime import date
from decimal import Decimal as D
import unittest

from strategos.tariff_profile import Allocation, BrokerEvidence, PROFILE, estimate, monthly_adtv, rates


DAY = date(2026, 12, 10)


class TariffProfileTests(unittest.TestCase):
    def test_progressivity_and_boundaries(self):
        self.assertEqual(rates('200000'), (D('.0000500'), D('.0001800')))
        self.assertEqual(rates('400000'), (D('.0000489'), D('.0001761')))
        expected = D('136347') / D('1000000000')
        self.assertEqual(sum(rates('1000000000')), expected)

    def test_bilateral_partial_and_unknown_costs(self):
        fills = [Allocation('PETR4', 'acao', side, qty, D(price)) for side, qty, price in
                 [('compra', 200, '41.53'), ('venda', 75, '41.80'), ('venda', 125, '41.80')]]
        result = estimate(DAY, fills, first_tier=True)
        self.assertEqual((result.negotiation, result.ccp), (D('.83'), D('2.99')))
        self.assertEqual(result.gross, D('54'))
        self.assertIsNone(result.total)
        self.assertTrue(result.first_tier)
        self.assertEqual(estimate(DAY, fills[:2], first_tier=True).unmatched, 125)
        self.assertIsNone(estimate(DAY, fills).negotiation)

    def test_short_and_evidence_for_zero(self):
        fills = (Allocation('BOVA11', 'etf', 'venda', 20, D('160')),
                 Allocation('BOVA11', 'etf', 'compra', 20, D('159')))
        proof = BrokerEvidence('nota anonimizada', DAY, DAY, 'etf', 'DMA', True, True)
        result = estimate(DAY, fills, adtv='100000', broker=proof, exceptional='0')
        self.assertEqual((result.brokerage, result.broker_taxes, result.gross),
                         (D('0'), D('0'), D('20')))
        self.assertEqual(result.total, D('1.45'))
        self.assertIsNone(estimate(date(2026, 12, 11), fills, adtv='100000', broker=proof).brokerage)

    def test_vigencia_and_adtv(self):
        with self.assertRaises(ValueError):
            estimate(date(2026, 8, 31), (), first_tier=True)
        self.assertEqual(monthly_adtv('12000000', 20), D('600000'))
        self.assertEqual(PROFILE.rlp_reported, date(2026, 12, 10))

    def test_tax_on_brokerage_depends_on_documented_incidence(self):
        fills = (Allocation('PETR4', 'acao', 'compra', 10, D('41')),
                 Allocation('PETR4', 'acao', 'venda', 10, D('42')))
        proof = BrokerEvidence('premissa sintética de teste', DAY, DAY, 'acao', 'DMA', False, False)
        self.assertIsNone(estimate(DAY, fills, first_tier=True, broker=proof).brokerage)
        priced = replace(proof, priced_brokerage=D('2'))
        self.assertIsNone(estimate(DAY, fills, first_tier=True, broker=priced).broker_taxes)
        taxed = replace(priced, taxes_due=True)
        self.assertEqual(estimate(DAY, fills, first_tier=True, broker=taxed).broker_taxes, D('.19'))
