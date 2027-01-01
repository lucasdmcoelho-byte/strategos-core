from dataclasses import FrozenInstanceError, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, localcontext
import unittest

from strategos.treasury import (
    Allocation, Commitment, ConfirmedSession, ConsumedLoss, Coverage, Evidence, MarginBasis, MarginObservation,
    MoneyObservation, SessionBook, SessionConfig, TreasuryError, Verification, project,
)


D = Decimal
NOW = datetime(2026, 12, 10, 10, tzinfo=timezone(timedelta(hours=-3)))
NEXT = NOW + timedelta(days=1)
ZERO = Allocation(D(0), D(0), D(0))


def evidence(name, *, valid_until=NOW + timedelta(hours=3), state=Verification.VALID):
    return Evidence(name, 'synthetic-fixture', NOW, NOW, 'version-1', 'explicit validity', valid_until, state)


def gross(value='5000'):
    return MarginObservation(evidence('margem'), MarginBasis.GROSS, D(value))


def settings(**changes):
    return replace(SessionConfig('session', 'conta', date(2026, 12, 10),
                                 gross(), D(500), D(150), D(100), D(80),
                                 account_timezone=NOW.tzinfo), **changes)


def snapshot(config=None, *, now=NOW, version=1, commitments=(), losses=(), operation=None,
             current_margin=None, material=()):
    _, session = SessionBook().confirm(config or settings(), now=NOW)
    equity = MoneyObservation(evidence('patrimonio'), D(2000))
    return project(session, version=version, at=now, commitments=commitments, consumed_losses=losses,
                   equity=equity, operation_id=operation, margin=current_margin, material_pending=material)


class SessionTests(unittest.TestCase):
    def test_T01_freezes_risk_and_requires_configuration(self):
        book, session = SessionBook().confirm(settings(), now=NOW)
        with self.assertRaises(FrozenInstanceError):
            session.config.daily_risk = D(200)
        for key in ('daily_risk', 'trade_risk', 'margin', 'safety', 'net_goal'):
            with self.subTest(key=key), self.assertRaisesRegex(TreasuryError, 'INCOMPLETE_CONFIGURATION'):
                book.confirm(settings(account_id='outra', **{key: None}), now=NOW)

    def test_T26_prevents_another_active_or_same_day_session(self):
        book, _ = SessionBook().confirm(settings(), now=NOW)
        next_config = settings(id='dia-seguinte', operational_day=NEXT.date())
        with self.assertRaisesRegex(TreasuryError, 'SESSION_ACTIVE'):
            book.confirm(next_config, now=NEXT)
        closed = book.close('session', now=NOW + timedelta(hours=1))
        with self.assertRaisesRegex(TreasuryError, 'DAY_ALREADY_CONFIGURED'):
            closed.confirm(settings(id='tentativa'), now=NOW + timedelta(hours=2))
        updated, session = closed.confirm(next_config, now=NEXT)
        self.assertEqual(len(updated.sessions), 2)
        self.assertEqual(session.config.daily_risk, D(100))
        other, _ = book.confirm(settings(id='paralela', account_id='outra'), now=NOW)
        self.assertEqual(len(other.sessions), 2)

    def test_invalid_decimals_and_naive_time_are_rejected(self):
        for invalid in (1.5, False, D('NaN'), D('Infinity'), D('-1')):
            with self.subTest(value=invalid), self.assertRaises(TreasuryError):
                settings(daily_risk=invalid)
        with self.assertRaises(TreasuryError):
            SessionBook().confirm(settings(), now=NOW.replace(tzinfo=None))

    def test_same_instant_in_utc_cannot_reopen_operational_day(self):
        config = replace(settings(), account_timezone=NOW.tzinfo)
        book, _ = SessionBook().confirm(config, now=NOW)
        evening = NOW.replace(hour=23)
        utc_representation = evening.astimezone(timezone.utc)
        self.assertEqual(utc_representation, evening)
        self.assertNotEqual(utc_representation.date(), evening.date())
        closed = book.close(config.id, now=evening)
        with self.assertRaisesRegex(TreasuryError, 'OPERATIONAL_DAY_MISMATCH'):
            closed.confirm(replace(config, id='tentativa', operational_day=utc_representation.date()),
                           now=utc_representation)
        with self.assertRaisesRegex(TreasuryError, 'DAY_ALREADY_CONFIGURED'):
            closed.confirm(replace(config, id='mesmo-dia'), now=utc_representation)
        next_instant = (evening + timedelta(hours=1)).astimezone(timezone.utc)
        updated, opened = closed.confirm(replace(config, id='novo-dia', operational_day=NEXT.date()),
                                         now=next_instant)
        self.assertEqual(len(updated.sessions), 2)
        self.assertEqual(opened.config.operational_day, NEXT.date())

    def test_canonical_reference_must_be_supplied_and_cannot_be_swapped(self):
        with self.assertRaisesRegex(TreasuryError, 'MISSING_CANONICAL_TIMEZONE'):
            SessionBook().confirm(replace(settings(), account_timezone=None), now=NOW)
        config = replace(settings(), account_timezone=NOW.tzinfo)
        book, _ = SessionBook().confirm(config, now=NOW)
        closed = book.close(config.id, now=NOW + timedelta(hours=1))
        changed = replace(config, id='mudanca', operational_day=NEXT.date(), account_timezone=timezone.utc)
        with self.assertRaisesRegex(TreasuryError, 'CANONICAL_TIMEZONE_MISMATCH'):
            closed.confirm(changed, now=NEXT)

    def test_loaded_history_rejects_duplicate_id_day_and_overlapping_sessions(self):
        config = replace(settings(), account_timezone=NOW.tzinfo)
        first = ConfirmedSession(config, NOW, NEXT + timedelta(hours=1))
        changed = replace(config, id='outro-evento')
        duplicated_day = ConfirmedSession(changed, NOW + timedelta(hours=2), NOW + timedelta(hours=3))
        duplicate_other_account = ConfirmedSession(replace(config, account_id='outra'), NOW, NOW)
        active = ConfirmedSession(replace(config, id='nova', operational_day=NEXT.date()), NEXT)
        for items, code in (
            ((first, duplicate_other_account), 'DUPLICATE_IDENTITY'),
            ((first, duplicated_day), 'DAY_ALREADY_CONFIGURED'),
            ((active, first), 'OVERLAPPING_SESSIONS'),
            ((replace(first, closed_at=None), active), 'OVERLAPPING_SESSIONS'),
        ):
            with self.subTest(code=code), self.assertRaisesRegex(TreasuryError, code):
                SessionBook(items)

    def test_loaded_history_accepts_adjacent_intervals_and_compares_timezone_semantics(self):
        config = replace(settings(), account_timezone=NOW.tzinfo)
        first = ConfirmedSession(config, NOW, NEXT)
        same_offset = timezone(timedelta(hours=-3), 'Another label for the same offset')
        second = ConfirmedSession(replace(config, id='nova', operational_day=NEXT.date(),
                                          account_timezone=same_offset), NEXT.astimezone(timezone.utc))
        self.assertEqual(len(SessionBook((second, first)).sessions), 2)
        different = replace(second, config=replace(second.config, account_timezone=timezone.utc))
        with self.assertRaisesRegex(TreasuryError, 'CANONICAL_TIMEZONE_MISMATCH'):
            SessionBook((first, different))


class FinancialProjectionTests(unittest.TestCase):
    def test_T03_T04_risk_margin_and_exposure_are_distinct(self):
        obligations = (Commitment('ordem', 'op', Allocation(D(15), D(1000), D(1800)),
                                  Allocation(D(25), D(2000), D(3000))),)
        prior_loss = ConsumedLoss('perda-1', 'op', D(20))
        with localcontext() as context:
            context.prec = 2
            view = snapshot(commitments=obligations, losses=(prior_loss,), operation='op')
        self.assertEqual((view.risk.remaining, view.risk.free, view.risk.deficit), (D(40), D(40), D(0)))
        self.assertEqual(view.risk.operation_capacity, D(20))
        self.assertEqual((view.margin.remaining, view.margin.usable, view.margin.deficit),
                         (D(1500), D(1500), D(0)))
        self.assertEqual((view.exposure.internal_ceiling, view.exposure.internal_remaining),
                         (D(8000), D(3200)))
        self.assertEqual(view.reference_at, NOW)
        self.assertEqual(view.margin.evidence.id, 'margem')

    def test_T05_query_has_no_effect_and_goal_does_not_increase_risk(self):
        setup = settings()
        before = snapshot(setup)
        other_goal = snapshot(settings(net_goal=D(10000)))
        self.assertEqual(before, snapshot(setup))
        self.assertEqual(before.risk, other_goal.risk)
        self.assertEqual(before.commitments, ())

    def test_deficit_is_preserved_without_negative_capacity(self):
        view = snapshot(commitments=(Commitment('ordem', 'op', Allocation(D(15), D(4900), D(0)), ZERO),),
                        losses=(ConsumedLoss('perda', 'op', D(110)),))
        self.assertEqual((view.risk.remaining, view.risk.free, view.risk.deficit), (D(-25), D(0), D(25)))
        self.assertEqual((view.margin.remaining, view.margin.usable, view.margin.deficit),
                         (D(-400), D(0), D(400)))

    def test_T21_cancellation_of_covered_commitment_cannot_credit_external_margin(self):
        commitment = Commitment('ordem', 'op', Allocation(D(20), D(120), D(300)), ZERO)
        liquid = MarginObservation(evidence('disponivel'), MarginBasis.NET, D(500),
                                   (Coverage('ordem', D(120)),), D(50))
        setup = settings(margin=liquid, safety=D(50))
        before = snapshot(setup, commitments=(commitment,))
        after = snapshot(setup)
        self.assertEqual((before.margin.pending, after.margin.pending), (D(120), D(0)))
        self.assertEqual((before.margin.usable, after.margin.usable), (D(500), D(500)))
        self.assertEqual(after.margin.covered_at_reference, D(120))
        new_liquid = replace(liquid, evidence=evidence('novo'), amount=D(620), coverage=())
        self.assertEqual(snapshot(setup, current_margin=new_liquid).margin.usable, D(620))

    def test_distinct_economic_commitment_does_not_inherit_old_coverage(self):
        liquid = MarginObservation(evidence('disponivel'), MarginBasis.NET, D(500),
                                   (Coverage('ordem-cancelada', D(120)),), D(50))
        new_commitment = Commitment('nova-ordem', 'op', Allocation(D(20), D(120), D(0)), ZERO)
        margin = snapshot(settings(margin=liquid, safety=D(50)), commitments=(new_commitment,)).margin
        self.assertEqual((margin.covered_at_reference, margin.uncovered, margin.usable),
                         (D(120), D(120), D(380)))

    def test_net_coverage_partial_transfer_and_unknown_coverage(self):
        liquid = MarginObservation(evidence('disponivel'), MarginBasis.NET, D(500),
                                   (Coverage('compromisso', D(100)),), D(20))
        setup = settings(margin=liquid, safety=D(50))
        before = Commitment('compromisso', 'op', Allocation(D(20), D(150), D(0)), ZERO)
        after = replace(before, pending=Allocation(D(8), D(60), D(0)),
                        opened=Allocation(D(12), D(90), D(0)))
        self.assertEqual(snapshot(setup, commitments=(before,)).margin.usable, D(420))
        self.assertEqual(snapshot(setup, commitments=(after,)).margin.usable, D(420))
        uncertain = replace(liquid, coverage=None)
        result = snapshot(settings(margin=uncertain, safety=D(50)), commitments=(after,))
        self.assertIsNone(result.margin.usable)
        self.assertIn('UNKNOWN_MARGIN_COVERAGE', result.reasons)
        self.assertEqual(result.risk.free, D(80))

    def test_T15_T23_preserves_known_components_without_certifying_capacity(self):
        expired = replace(gross(), evidence=replace(evidence('expired'),
                          observed_at=NOW - timedelta(minutes=5), valid_until=NOW))
        pending = Commitment('ordem', 'op', Allocation(D(15), D(100), D(350)), ZERO)
        result = snapshot(settings(margin=expired), commitments=(pending,), losses=None,
                          material=('perda-nao-conciliada',))
        self.assertEqual(result.margin.validity, Verification.STALE)
        self.assertIsNone(result.margin.usable)
        self.assertEqual(result.margin.pending, D(100))
        self.assertEqual(result.risk.pending, D(15))
        self.assertIsNone(result.risk.free)
        self.assertIsNone(result.risk.operation_capacity)
        self.assertEqual(result.material_pending, ('perda-nao-conciliada',))

    def test_future_snapshot_and_duplicate_obligations_are_rejected_or_indeterminate(self):
        later = NOW + timedelta(minutes=1)
        future = MoneyObservation(replace(evidence('futuro'), observed_at=later, recorded_at=later), D(100))
        _, session = SessionBook().confirm(settings(), now=NOW)
        result = project(session, version=1, at=NOW, commitments=(), consumed_losses=(), equity=future)
        self.assertEqual(result.exposure.validity, Verification.CONDITIONAL)
        self.assertIsNone(result.exposure.internal_ceiling)
        repeated = Commitment('duplicado', 'op', ZERO, ZERO)
        with self.assertRaisesRegex(TreasuryError, 'DUPLICATE_IDENTITY'):
            snapshot(commitments=(repeated, repeated))

    def test_negative_net_reference_keeps_external_deficit(self):
        net = MarginObservation(evidence('deficit-externo'), MarginBasis.NET, D('-50'), (), D(500))
        result = snapshot(settings(margin=net))
        self.assertEqual((result.margin.reference_amount, result.margin.usable, result.margin.deficit),
                         (D(-50), D(0), D(50)))

    def test_closing_keeps_obligations_without_certifying_new_capacity(self):
        book, _ = SessionBook().confirm(settings(), now=NOW)
        closed_at = NOW + timedelta(minutes=30)
        closed = book.close('session', now=closed_at).sessions[0]
        obligation = Commitment('posicao', 'op', ZERO, Allocation(D(25), D(2000), D(3000)))
        result = project(closed, version=2, at=closed_at, commitments=(obligation,),
                         consumed_losses=(), equity=None)
        self.assertEqual((result.commitments, result.risk.opened, result.margin.opened),
                         ((obligation,), D(25), D(2000)))
        self.assertIsNone(result.risk.operation_capacity)
        self.assertIn('SESSION_CLOSED', result.reasons)
