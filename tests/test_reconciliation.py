"""Synthetic financial fixtures for the approved D07-0.1 convention."""

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, localcontext
from fractions import Fraction
import unittest

from strategos.reconciliation import (
    Charge, CostComponent, Journal, Movement, MovementKind, PositionKey, Report, Reversal, ResultBase,
    Stamp, normalize_charge,
)
from strategos.treasury import (
    Evidence, MarginBasis, MarginObservation, SessionBook, SessionConfig, TreasuryError, Verification,
    project as project_treasury,
)


D = Decimal
DAY = date(2026, 12, 1)
START = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
AS_OF = START + timedelta(days=2)
LONG = PositionKey('conta', 'posicao', 'operacao', 1)
SHORT = PositionKey('conta', 'vendida', 'sell', -1)


def stamp(minute, *, late=0, reconciled=True, day=DAY):
    fact = START + timedelta(minutes=minute)
    recorded = fact + timedelta(days=late)
    return Stamp(fact, day, recorded, recorded if reconciled else None, recorded)


def movement(identifier, minute, qty, price, *, close=False, key=LONG, complete=True,
             reconciled=True, fragments=(), eligible=True):
    return Movement(identifier, identifier, key, stamp(minute, reconciled=reconciled),
                    MovementKind.REDUCTION if close else MovementKind.ENTRY,
                    qty, D(price) if price is not None else None, complete,
                    eligible=eligible, fragments=fragments)


def charge(identifier, for_id, amount, *, minute=1, key=LONG, late=0, reconciled=True,
           confirmed=None, components=None):
    if components is None:
        components = (CostComponent('primary', f'source-{identifier}', D(amount)),)
    return Charge(identifier, identifier, key, stamp(minute, late=late, reconciled=reconciled),
                  for_id, components, D(confirmed) if confirmed is not None else None)


def report(identifier, for_id, qty, amount, *, minute=10, key=LONG, reconciled=True):
    return Report(identifier, for_id, key, stamp(minute, reconciled=reconciled), qty,
                  D(amount), ResultBase.NET, 'source-informada')

def reversal(record, identifier, minute):
    return Reversal(identifier, record.id, record.key, stamp(minute, late=2), 'correction')


def project(*records, as_of=AS_OF):
    return Journal().append(*records).snapshot('conta', as_of=as_of)


class CostTests(unittest.TestCase):
    def test_A_exact_thirds_and_final_residue(self):
        opening = movement('entry', 1, 3, '10')
        fee = charge('custo', 'entry', '1')
        reductions = [movement(f'r{i}', i + 2, 1, '11', close=True) for i in range(3)]
        partial = project(opening, fee, reductions[0])
        cost = partial.positions[0]
        self.assertEqual((cost.mathematical_cost, cost.book_cost), (Fraction(2, 3), D('.67')))
        self.assertEqual(cost.total_entry_cost, cost.exact_apportioned + cost.mathematical_cost)
        self.assertEqual(cost.total_entry_cost, cost.posted_entry_cost + cost.book_cost)
        final = project(opening, fee, *reductions)
        self.assertEqual([row.entry_cost for row in final.outcomes], [D('.33'), D('.34'), D('.33')])
        self.assertEqual(final.positions[0].quantity, 0)
        self.assertEqual(final.positions[0].book_cost, D(0))

    def test_B_exact_half_even_with_low_caller_decimal_precision(self):
        with localcontext() as context:
            context.prec = 2
            result = project(movement('entry', 1, 2, '10'), charge('custo', 'entry', '.01'),
                             movement('r1', 2, 1, '11', close=True),
                             movement('r2', 3, 1, '11', close=True))
        self.assertEqual([row.entry_cost for row in result.outcomes], [D('.01'), D(0)])

    def test_C_new_entry_uses_exact_residual(self):
        records = (movement('entry', 1, 3, '10'), charge('custo', 'entry', '1'),
                   movement('r1', 2, 1, '11', close=True), movement('aumento', 3, 1, '13'),
                   charge('custo-2', 'aumento', '.33', minute=3))
        position = project(*records).positions[0]
        self.assertEqual((position.mathematical_cost, position.book_cost), (Fraction(299, 300), D('1')))
        self.assertEqual(position.average_ratio, Fraction(11))
        final = project(*records, *(movement(f'r{i}', i + 3, 1, '14', close=True) for i in range(2, 5)))
        self.assertEqual([row.entry_cost for row in final.outcomes], [D('.33'), D('.34'), D('.33'), D('.33')])
        self.assertEqual(final.positions[0].posted_entry_cost, D('1.33'))

    def test_D_E_late_cost_and_corrections_replay_old_competence(self):
        base = charge('custo', 'entry', '1')
        late = charge('custo-tardio', 'entry', '.02', late=1)
        r1 = movement('r1', 2, 1, '11', close=True)
        r2 = movement('r2', 3, 1, '11', close=True)
        initial = Journal().append(movement('entry', 1, 3, '10'), base, r1, r2)
        prior = initial.snapshot('conta', as_of=START + timedelta(hours=1))
        self.assertEqual([row.entry_cost for row in prior.outcomes], [D('.33'), D('.34')])
        updated = initial.append(late)
        new = updated.snapshot('conta', as_of=AS_OF)
        self.assertEqual([row.entry_cost for row in new.outcomes], [D('.34'), D('.34')])
        self.assertEqual(new.positions[0].book_cost, D('.34'))
        self.assertEqual(new.adjustments_since(prior)[0].competence, DAY)
        storno_r2 = reversal(r2, 'storno-r2', 4)
        storno_r1 = reversal(r1, 'storno-r1', 5)
        storno_base = reversal(base, 'storno-base', 6)
        correction = replace(base, id='correcao', stamp=stamp(7, late=2), supersedes=None,
                             components=(CostComponent('primary', 'source-custo', D('.97')),))
        corrected = updated.append(storno_r2, storno_r1, storno_base, correction,
                                   replace(r1, id='r1-corrigido', stamp=stamp(8, late=2), supersedes=None),
                                   replace(r2, id='r2-corrigido', stamp=stamp(9, late=2), supersedes=None)
                                   ).snapshot('conta', as_of=AS_OF + timedelta(days=3))
        self.assertEqual([row.entry_cost for row in corrected.outcomes], [D('.33'), D('.33')])
        self.assertEqual(corrected.positions[0].book_cost, D('.33'))
        self.assertIn(base, corrected.history)
        self.assertIn(storno_base, corrected.history)
        self.assertIn(correction, corrected.history)
        self.assertEqual(sum(row.delta_net for row in corrected.adjustments_since(new)), D('.02'))
        closed = initial.append(movement('r3', 4, 1, '11', close=True), late).snapshot('conta', as_of=AS_OF)
        self.assertEqual((closed.positions[0].quantity, closed.positions[0].posted_entry_cost), (0, D('1.02')))

    def test_F_grouped_fragments_and_G_explicit_exit_cost(self):
        prefix = (movement('entry', 1, 3, '10'), charge('custo', 'entry', '1'),
                  movement('r1', 2, 1, '9', close=True))
        single = project(*prefix, movement('r2', 3, 2, '9', close=True))
        grouped = project(*prefix, movement('r2', 3, 2, '9', close=True, fragments=(1, 1)))
        self.assertEqual(single.outcomes, grouped.outcomes)
        self.assertEqual(single.risk_inputs(DAY), grouped.risk_inputs(DAY))
        self.assertEqual(grouped.outcomes[-1].entry_cost, D('.67'))
        other = project(movement('e1', 1, 200, '10'), charge('c1', 'e1', '8'),
                        movement('e2', 2, 200, '10.10'), movement('exit', 3, 100, '10.20', close=True),
                        charge('cs', 'exit', '1', minute=3))
        row, position = other.outcomes[0], other.positions[0]
        self.assertEqual((row.gross, row.entry_cost, row.exit_cost, row.reconciled_net),
                         (D(15), D(2), D(1), D(12)))
        self.assertEqual((position.quantity, position.average_ratio, position.book_cost),
                         (300, Fraction('10.05'), D(6)))

    def test_normalization_aggregates_source_and_preserves_confirmed_difference(self):
        parts = (CostComponent('a', 'linha-a', D('.004')), CostComponent('b', 'linha-b', D('.004')))
        fee = charge('custo', 'entry', '0', confirmed='.03', components=parts)
        actual = normalize_charge(fee)
        self.assertEqual((actual.original, actual.estimated, actual.recognized, actual.difference),
                         (D('.008'), D('.01'), D('.03'), D('.02')))
        self.assertEqual(actual.record.components, parts)
        book = Journal().append(movement('entry', 1, 1, '10'), fee)
        self.assertEqual(len(book.append(fee).records), 2)
        with self.assertRaisesRegex(TreasuryError, 'DUPLICATE_ECONOMIC_IDENTITY'):
            book.append(replace(fee, id='nova-message'))
        with self.assertRaisesRegex(TreasuryError, 'DUPLICATE_SOURCE_COMPONENT'):
            book.append(replace(fee, id='outro', economic_id='outra-cobranca'))

    def test_source_precision_beyond_price_scale_still_decides_exact_tie(self):
        parts = (CostComponent('a', 'linha-a', D('.004999999999')),
                 CostComponent('b', 'linha-b', D('.000000000001')))
        view = normalize_charge(charge('tie', 'entry', '0', components=parts))
        self.assertEqual(view.record.components[1].amount.as_tuple().exponent, -12)
        self.assertEqual((view.original, view.estimated), (D('.005'), D('.01')))


class ResultsTests(unittest.TestCase):
    def test_short_and_unreconciled_losses_do_not_erase_consumed_risk(self):
        records = (movement('v1', 1, 2, '12', key=SHORT), movement('v2', 2, 2, '14', key=SHORT),
                   movement('perda', 3, 1, '15', close=True, key=SHORT),
                   movement('ganho', 4, 1, '10', close=True, key=SHORT),
                   movement('pendente', 5, 1, '16', close=True, key=SHORT, reconciled=False))
        result = project(*records)
        self.assertEqual(result.positions[0].average_ratio, Fraction(13))
        self.assertEqual([row.calculated_net for row in result.outcomes], [D(-2), D(3), D(-3)])
        losses, pending = result.risk_inputs(DAY)
        self.assertEqual([loss.amount for loss in losses], [D(2)])
        self.assertTrue(pending)
        evidence = Evidence('margem', 'fixture', START, START, 'v1', 'synthetic deadline', AS_OF,
                            Verification.VALID)
        config = SessionConfig('s1', 'conta', DAY, MarginObservation(evidence, MarginBasis.GROSS, D(5000)),
                               D(0), D(100), D(100), D(50), timezone.utc)
        _, session = SessionBook().confirm(config, now=START)
        risk = project_treasury(session, version=1, at=START + timedelta(hours=1), commitments=(),
                                consumed_losses=losses, equity=None, material_pending=pending).risk
        self.assertEqual((risk.consumed, risk.free, risk.operation_capacity), (D(2), D(98), None))

    def test_unknown_costs_and_reported_net_share_one_reduction(self):
        entry = movement('e', 1, 2, '10', complete=False)
        fill = movement('exit', 2, 2, None, close=True)
        raw = report('relato', 'exit', 2, '7.50')
        before = project(entry, fill)
        self.assertIsNone(before.outcomes[0].reconciled_net)
        self.assertIsNone(before.outcomes[0].entry_cost)
        after = project(entry, fill, raw)
        self.assertEqual(len(after.outcomes), 1)
        self.assertIsNone(after.outcomes[0].exit_price)
        self.assertEqual(after.outcomes[0].reconciled_net, D('7.50'))
        self.assertEqual(after.positions[0].quantity, 0)
        self.assertFalse(after.risk_inputs(DAY)[0])

    def test_T20_incompatible_reduction_preserves_report_and_zero_effect(self):
        opening = movement('e', 1, 400, '10')
        r1 = movement('r1', 2, 200, '10', close=True)
        r2 = movement('r2', 3, 200, None, close=True)
        valid = report('valid', 'r2', 200, '7.50')
        excessive = movement('r3', 4, 10, None, close=True)
        invalid = report('incompativel', 'r3', 10, '-1')
        wrong_cost = charge('custo-excedente', 'r3', '1', minute=4)
        result = project(opening, r1, r2, valid, excessive, invalid, wrong_cost)
        self.assertEqual((result.positions[0].entries, result.positions[0].reductions,
                          result.positions[0].quantity), (400, 400, 0))
        self.assertEqual(result.outcomes[-1].status, 'INCOMPATIBLE')
        self.assertEqual(result.outcomes[-1].reported.amount, D(-1))
        self.assertIsNone(result.outcomes[-1].reconciled_net)
        self.assertEqual(sum(row.reconciled_net for row in result.outcomes if row.reconciled_net is not None),
                         D('7.50'))
        self.assertEqual(result.risk_inputs(DAY)[0], ())
        self.assertIsNone(result.charges[0].recognized)
        self.assertIn('custo-excedente', result.pending)

    def test_unmatched_incidence_keeps_original_cost_pending(self):
        unlinked = replace(charge('custo', 'e', '1'), movement_id=None)
        result = project(movement('e', 1, 1, '10'), unlinked)
        self.assertEqual(result.charges[0].estimated, D(1))
        self.assertIsNone(result.charges[0].recognized)
        self.assertIn('custo', result.pending)
        self.assertEqual(result.unallocated_competences, (DAY,))
