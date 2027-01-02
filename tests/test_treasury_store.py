from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
import time
import unittest

from strategos.treasury import Allocation, Coverage, MarginBasis, MarginObservation, MoneyObservation, TreasuryError
from strategos.treasury import RiskDataState
from strategos.treasury_store import _dump as _dump_view
from strategos.treasury_store import (
    BlockedAuthorization, ExternalLimit, Fact, FactKind, FinancialStore, Terms, backup, restore,
)
from strategos.tax_provision import TaxPolicy
from strategos.reconciliation import Reversal, Stamp
from test_reconciliation import movement, report, stamp
from test_treasury_domain import NOW, NEXT, evidence, settings


ACCOUNT = 'conta'


def resources(risk, margin, exposure=0):
    return Allocation(D(risk), D(margin), D(exposure))


def proposal(identifier='a', asset='VALE3', *, quantity=100, risk=60, margin=400, exposure=1000):
    return Terms(identifier, asset, 'op-' + identifier, quantity, resources(risk, margin, exposure))


def limit(asset='VALE3', *, validity=NOW + timedelta(hours=3), cap=500):
    return ExternalLimit(ACCOUNT, asset, cap, evidence('restricoes-' + asset, valid_until=validity))


class StoreTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'financeiro.db'
        self.now = NOW

    def store(self, path=None):
        return FinancialStore(path or self.path, clock=lambda: self.now)

    def start(self, db):
        db.open_session('abertura', settings())
        db.observe('patrimonio', ACCOUNT, equity=MoneyObservation(evidence('equity'), D(2000)))

    def reserve(self, db, terms=None, external=None, command='reserva'):
        terms = terms or proposal()
        return db.reserve(command, ACCOUNT, terms, external or limit(terms.asset),
                          expected_version=db.view(ACCOUNT).version)

    def test_competing_connections_and_stale_token(self):
        with self.store() as db:
            self.start(db)
            initial = db.view(ACCOUNT).version
        ready = Barrier(2)

        def race(asset):
            with self.store() as db:
                ready.wait(timeout=10)
                try:
                    db.reserve('cmd-' + asset, ACCOUNT, proposal(asset, asset, risk=60, margin=3000),
                               limit(asset), expected_version=initial)
                    return asset, 'OK'
                except TreasuryError as error:
                    return asset, error.code

        with ThreadPoolExecutor(max_workers=2) as workers:
            results = dict(workers.map(race, ('VALE3', 'PETR4')))
        self.assertCountEqual(results.values(), ['OK', 'OBSOLETE_SNAPSHOT'])
        loser = next(asset for asset, status in results.items() if status != 'OK')
        with self.store() as db:
            state = db.view(ACCOUNT)
            self.assertEqual((state.financial.risk.free, state.financial.margin.usable), (D(40), D(1500)))
            with self.assertRaisesRegex(TreasuryError, 'INSUFFICIENT_RESOURCES'):
                db.reserve('retry', ACCOUNT, proposal(loser, loser, risk=60, margin=3000),
                           limit(loser), expected_version=state.version)
            self.assertEqual(db.view(ACCOUNT).version, state.version)

    def test_partial_late_fill_and_cancel_covered_net_reference(self):
        with self.store() as db:
            self.start(db)
            self.reserve(db)
            self.now = NOW + timedelta(minutes=1)
            ref = replace(evidence('liquida'), observed_at=self.now, recorded_at=self.now)
            db.observe('liquida', ACCOUNT, margin=MarginObservation(
                ref, MarginBasis.NET, D(4100), (Coverage('a', D(400)),), D(500)))
            self.now += timedelta(minutes=1)
            db.record_fact(ACCOUNT, Fact('pedido', 'a', FactKind.REQUEST_CANCEL, self.now))
            self.assertEqual(db.view(ACCOUNT).commitments[0].pending_quantity, 100)
            self.now += timedelta(minutes=1)
            db.record_fact(ACCOUNT, Fact('confirmed', 'a', FactKind.CANCEL, self.now))
            self.assertEqual(db.view(ACCOUNT).financial.margin.usable, D(4100))
            self.now += timedelta(minutes=1)
            flow = resources(24, 160, 400)
            db.record_fact(ACCOUNT, Fact('fill', 'a', FactKind.FILL, NOW + timedelta(seconds=30),
                                        quantity=40, transferred=flow, actual=flow))
            state = db.view(ACCOUNT)
            self.assertEqual((state.commitments[0].pending_quantity, state.commitments[0].open_quantity), (0, 40))
            self.assertEqual((state.financial.risk.pending, state.financial.risk.opened), (D(0), D(24)))
            self.assertEqual(state.financial.margin.usable, D(4100))
        with self.store() as db:
            self.assertEqual(db.view(ACCOUNT), state)

    def test_cancel_update_after_confirmation_is_flagged_without_reopening_request(self):
        with self.store() as db:
            self.start(db)
            self.reserve(db)
            self.now += timedelta(minutes=1)
            db.record_fact(ACCOUNT, Fact('cancel', 'a', FactKind.CANCEL, self.now))
            self.now += timedelta(minutes=1)
            db.record_fact(ACCOUNT, Fact('late-request', 'a', FactKind.REQUEST_CANCEL, self.now))

            commitment = db.view(ACCOUNT).commitments[0]
            self.assertTrue(commitment.cancelled)
            self.assertFalse(commitment.cancellation_requested)
            self.assertIn('UPDATE_AFTER_CANCEL', commitment.violations)

    def test_cancel_updates_after_full_fill_do_not_change_commitment_state(self):
        with self.store() as db:
            self.start(db)
            self.reserve(db)
            self.now += timedelta(minutes=1)
            flow = resources(24, 160, 400)
            db.record_fact(ACCOUNT, Fact('fill-all', 'a', FactKind.FILL, self.now, quantity=100,
                                         transferred=flow, actual=flow))
            self.now += timedelta(minutes=1)
            db.record_fact(ACCOUNT, Fact('request-after-fill', 'a', FactKind.REQUEST_CANCEL, self.now))
            self.now += timedelta(minutes=1)
            db.record_fact(ACCOUNT, Fact('cancel-after-fill', 'a', FactKind.CANCEL, self.now))

            commitment = db.view(ACCOUNT).commitments[0]
            self.assertFalse(commitment.cancelled)
            self.assertFalse(commitment.cancellation_requested)
            self.assertEqual((commitment.pending_quantity, commitment.open_quantity), (0, 100))
            self.assertIn('UPDATE_ON_FILLED_ORDER', commitment.violations)
            self.assertNotIn('FILL_ABOVE_AUTHORIZED_BALANCE', commitment.violations)

    def test_multiple_fills_are_counted_when_amending_remaining_quantity(self):
        with self.store() as db:
            self.start(db)
            self.reserve(db)
            first_at = NOW + timedelta(minutes=1)
            self.now = first_at
            db.record_fact(ACCOUNT, Fact(
                'first-fill', 'a', FactKind.FILL, first_at, quantity=20,
                transferred=resources(12, 80, 200), actual=resources(12, 80, 200),
            ))
            second_at = first_at + timedelta(minutes=1)
            self.now = second_at
            db.record_fact(ACCOUNT, Fact(
                'second-fill', 'a', FactKind.FILL, second_at, quantity=30,
                transferred=resources(18, 120, 300), actual=resources(18, 120, 300),
            ))
            self.now = second_at + timedelta(minutes=1)
            db.amend(
                'resize-after-fills', ACCOUNT, proposal(quantity=120, risk=30, margin=200, exposure=500), limit(),
                expected_version=db.view(ACCOUNT).version,
            )

            commitment = db.view(ACCOUNT).commitments[0]
            self.assertEqual(
                (commitment.selected_quantity, commitment.pending_quantity, commitment.open_quantity),
                (120, 70, 50),
            )

    def test_missing_transfer_keeps_pending_allocation_unknown(self):
        with self.store() as db:
            self.start(db)
            self.reserve(db)
            self.now += timedelta(minutes=1)
            db.record_fact(ACCOUNT, Fact(
                'fill-without-transfer', 'a', FactKind.FILL, self.now, quantity=10,
                actual=resources(6, 40, 100),
            ))

            commitment = db.view(ACCOUNT).commitments[0]
            self.assertEqual((commitment.pending_quantity, commitment.open_quantity), (90, 10))
            self.assertIn('UNDETERMINED_TRANSFER', commitment.violations)
            self.assertIsNone(commitment.pending.risk)

    def test_restart_idempotent_no_reuse_and_closing_preserves_commitment(self):
        with self.store() as db:
            self.start(db)
            version = db.view(ACCOUNT).version
            saved = self.reserve(db)
            self.now += timedelta(minutes=1)
            db.close_session('fim', ACCOUNT, 'session')
        with self.store() as db:
            self.assertEqual(db.reserve('reserva', ACCOUNT, proposal(), limit(), expected_version=version), saved)
            with self.assertRaisesRegex(TreasuryError, 'DAY_ALREADY_CONFIGURED'):
                db.open_session('nova', settings(id='tentativa'))
            self.assertEqual(db.view(ACCOUNT).commitments[0].pending_quantity, 100)
            self.now = NEXT
            newer = replace(evidence('nova-margem'), observed_at=NEXT, recorded_at=NEXT,
                            valid_until=NEXT + timedelta(hours=3))
            db.open_session('dia-seguinte', settings(id='nova', operational_day=NEXT.date(),
                                                    margin=MarginObservation(newer, MarginBasis.GROSS, D(5000))))
            self.assertEqual(db.view(ACCOUNT).commitments[0].pending_quantity, 100)
            with self.assertRaisesRegex(TreasuryError, 'DUPLICATE_IDENTITY'):
                self.reserve(db, command='reutilizar')

    def test_atomic_rollback_and_backup_restore(self):
        saved_path = self.path.with_name('copia.db')
        restored = self.path.with_name('restaurado.db')
        with self.store() as db:
            self.start(db)
            before = db.view(ACCOUNT)
            with closing(sqlite3.connect(self.path)) as fault, fault:
                fault.execute("CREATE TRIGGER abort_checkpoint BEFORE INSERT ON checkpoints "
                              "BEGIN SELECT RAISE(ABORT,'fixture'); END")
            with self.assertRaises(sqlite3.IntegrityError):
                self.reserve(db)
            self.assertEqual(db.view(ACCOUNT), before)
            with closing(sqlite3.connect(self.path)) as fault, fault:
                fault.execute('DROP TRIGGER abort_checkpoint')
            self.reserve(db)
            after = db.view(ACCOUNT)
        backup(self.path, saved_path)
        restore(saved_path, restored)
        with self.store(restored) as db:
            self.assertEqual(db.view(ACCOUNT), after)
            self.assertEqual(db.view(ACCOUNT, version=before.version), before)

    def test_expired_gate_and_external_facts_remain_recordable(self):
        with self.store() as db:
            self.start(db)
            self.now = NOW + timedelta(minutes=1)
            blocked = self.reserve(db, external=limit(validity=self.now))
            self.assertIsInstance(blocked, BlockedAuthorization)
            self.assertEqual(blocked.risk_data, RiskDataState.EXPIRED)
            self.assertEqual(db.view(ACCOUNT).commitments, ())
            self.assertTrue(any(row[2] == 'blocked' for row in db.history(ACCOUNT)))
            self.now += timedelta(hours=4)
            actual = resources(110, 5500, 9000)
            db.record_external(ACCOUNT, 'externa', 'PETR4', 'op-external',
                               Fact('externo', 'externa', FactKind.FILL, self.now, quantity=125, actual=actual))
            state = db.view(ACCOUNT)
            self.assertEqual(state.commitments[0].open_quantity, 125)
            self.assertIn('FACT_WITHOUT_AUTHORIZATION', state.commitments[0].violations)
            self.assertIsNone(state.financial.margin.usable)
            db.record_fact(ACCOUNT, Fact('fechamento', 'externa', FactKind.EXIT, self.now,
                                        quantity=125, actual=actual))
            self.assertEqual(db.view(ACCOUNT).commitments[0].open_quantity, 0)

    def test_blocked_reserve_resend_returns_the_same_block(self):
        with self.store() as db:
            self.start(db)
            self.now = NOW + timedelta(minutes=1)
            first = self.reserve(db, external=limit(validity=self.now))
            second = self.reserve(db, external=limit(validity=self.now))
            self.assertIsInstance(first, BlockedAuthorization)
            self.assertIsInstance(second, BlockedAuthorization)
            self.assertNotIsInstance(first, int)
            self.assertNotIsInstance(second, int)
            self.assertEqual(second, first)
            self.assertEqual(db.view(ACCOUNT).commitments, ())
            with self.assertRaisesRegex(TreasuryError, 'EVENT_CONFLICT'):
                self.reserve(db, terms=proposal(quantity=200, risk=70), external=limit(validity=self.now))

    def test_blocked_amend_resend_returns_the_same_block(self):
        with self.store() as db:
            self.start(db)
            self.reserve(db)
            self.now = NOW + timedelta(minutes=1)
            version = db.view(ACCOUNT).version
            updated = proposal(quantity=120, risk=70)
            first = db.amend('alteracao-bloqueada', ACCOUNT, updated, limit(validity=self.now),
                             expected_version=version)
            second = db.amend('alteracao-bloqueada', ACCOUNT, updated, limit(validity=self.now),
                              expected_version=version)
            self.assertIsInstance(first, BlockedAuthorization)
            self.assertIsInstance(second, BlockedAuthorization)
            self.assertNotIsInstance(first, int)
            self.assertNotIsInstance(second, int)
            self.assertEqual(second, first)
            self.assertEqual(db.view(ACCOUNT).commitments[0].pending_quantity, 100)
            with self.assertRaisesRegex(TreasuryError, 'EVENT_CONFLICT'):
                db.amend('alteracao-bloqueada', ACCOUNT, proposal(quantity=130, risk=80),
                         limit(validity=self.now), expected_version=version)

    def test_amend_uses_current_version_and_does_not_silently_change_quantity(self):
        with self.store() as db:
            self.start(db)
            self.reserve(db)
            before = db.view(ACCOUNT)
            updated = proposal(quantity=120, risk=70)
            with self.assertRaisesRegex(TreasuryError, 'EXTERNAL_LIMIT_EXCEEDED'):
                db.amend('tentativa', ACCOUNT, updated, limit(cap=110), expected_version=before.version)
            db.amend('alteracao', ACCOUNT, updated, limit(), expected_version=before.version)
            item = db.view(ACCOUNT).commitments[0]
            self.assertEqual((item.original_quantity, item.selected_quantity, item.pending_quantity),
                             (100, 120, 120))

    def test_capacity_not_resurrected_by_same_timestamp_amendments(self):
        with self.store() as db:
            self.start(db)
            self.reserve(db)
            ref = evidence('liquida')
            db.observe('net', ACCOUNT, margin=MarginObservation(
                ref, MarginBasis.NET, D(4100), (Coverage('a', D(400)),), D(500)))
            db.amend('menor', ACCOUNT, proposal(quantity=50, risk=30, margin=200), limit(),
                     expected_version=db.view(ACCOUNT).version)
            db.amend('maior', ACCOUNT, proposal(), limit(), expected_version=db.view(ACCOUNT).version)
            state = db.view(ACCOUNT)
            self.assertEqual(state.financial.margin.usable, D(3900))
            self.assertEqual(state.margin_reference.coverage, (Coverage('a', D(400)),))

    def test_loss_and_policy_recover_and_correction_keeps_competence(self):
        self.now = NEXT
        initial = replace(evidence('nova-margem'), observed_at=NEXT, recorded_at=NEXT,
                          valid_until=NEXT + timedelta(hours=3))
        config = settings(operational_day=NEXT.date(), margin=MarginObservation(initial, MarginBasis.GROSS, D(5000)))
        with self.store() as db:
            db.open_session('abertura', config)
            entry = movement('entry', 1, 10, '10')
            day = entry.stamp.competence
            reduction = movement('perda', 2, 10, '8', close=True)
            db.reconcile('originais', ACCOUNT, entry, reduction)
            policy = TaxPolicy('fiscal', 'v1', ACCOUNT, day.replace(day=1), D('.20'), (), (), True)
            db.set_policy('politica', ACCOUNT, policy)
            first = db.view(ACCOUNT)
            self.assertEqual(first.financial.risk.consumed, D(0))
            self.assertEqual(first.provision(policy.month).net, D(-20))
        with self.store() as db:
            self.assertEqual(db.view(ACCOUNT), first)
            direct_correction = replace(reduction, id='correcao-direta', price=D('8.80'),
                                        supersedes=reduction.id, stamp=stamp(2, late=1))
            with self.assertRaisesRegex(TreasuryError, 'CLOSED_RECORD_REQUIRES_REVERSAL'):
                db.reconcile('ajuste-sem-estorno', ACCOUNT, direct_correction)
            reversal = Reversal('estorno-perda', reduction.id, reduction.key,
                                stamp(2, late=1), 'corrected-result')
            corrected = replace(reduction, id='correcao', price=D('8.80'), supersedes=None,
                                stamp=stamp(3, late=1))
            db.reconcile('ajuste', ACCOUNT, reversal, corrected)
            state = db.view(ACCOUNT)
            self.assertEqual(state.financial.risk.consumed, D(0))
            self.assertEqual(state.provision(policy.month).net, D(-12))
            self.assertIn(reduction, state.reconciliation.history)
            self.assertIn(reversal, state.reconciliation.history)
        with self.store() as db:
            self.assertEqual(db.view(ACCOUNT), state)
            self.assertTrue(db.replay(ACCOUNT)[2])
            self.assertEqual(db.view(ACCOUNT, version=first.version).provision(policy.month).net, D(-20))

    def test_live_losses_survive_restart_and_unreconciled_loss_blocks_commitment(self):
        def accounted(row, at, *, accepted=True):
            return replace(row, stamp=Stamp(at, NOW.date(), at, at if accepted else None, at))

        with self.store() as db:
            self.start(db)
            entry = accounted(movement('entry', 1, 3, '20'), NOW)
            loss = accounted(movement('perda', 2, 1, '10', close=True), NOW)
            gain = accounted(movement('ganho', 3, 1, '55', close=True), NOW)
            db.reconcile('conciliado', ACCOUNT, entry, loss, gain)
            declared = accounted(report('relatado', 'sem-reducao', 1, '-15'), NOW, accepted=False)
            db.reconcile('informado', ACCOUNT, declared)
        with self.store() as db:
            view = db.view(ACCOUNT)
            self.assertEqual((view.financial.risk.consumed, view.financial.risk.free), (D(10), D(90)))
            self.assertIn('relatado', view.financial.material_pending)
            with self.assertRaisesRegex(TreasuryError, 'ADMISSIBILITY_UNDETERMINED'):
                self.reserve(db)

    def test_fact_before_linked_reservation_is_recorded_without_retroactive_consumption(self):
        with self.store() as db:
            self.start(db)
            self.now = NOW + timedelta(minutes=1)
            self.reserve(db)
            self.now += timedelta(minutes=1)
            flow = resources(6, 40, 100)
            db.record_fact(ACCOUNT, Fact('anterior', 'a', FactKind.FILL, NOW, quantity=10,
                                        transferred=flow, actual=flow))
            state = db.view(ACCOUNT).commitments[0]
            self.assertEqual((state.pending_quantity, state.open_quantity), (100, 10))
            self.assertIn('FACT_BEFORE_RESERVATION', state.violations)

    def test_previous_day_open_session_does_not_certify_refreshed_observations(self):
        with self.store() as db:
            self.start(db)
            self.now = NEXT
            newer = replace(evidence('novo-dia'), observed_at=NEXT, recorded_at=NEXT,
                            valid_until=NEXT + timedelta(hours=3))
            db.observe('atual', ACCOUNT, equity=MoneyObservation(newer, D(2000)),
                       margin=MarginObservation(replace(newer, id='margem-atual'), MarginBasis.GROSS, D(5000)))
            with self.assertRaisesRegex(TreasuryError, 'SESSION_OUTSIDE_OPERATIONAL_DAY'):
                self.reserve(db, external=ExternalLimit(ACCOUNT, 'VALE3', 500, newer))

    def test_linked_fact_correction_replays_and_preserves_original_snapshot(self):
        with self.store() as db:
            self.start(db)
            self.reserve(db)
            original = Fact('original', 'a', FactKind.FILL, NOW, quantity=40, transferred=resources(24, 160, 400),
                            actual=resources(24, 160, 400), competence=NOW.date(), discovered_at=NOW)
            before = db.record_fact(ACCOUNT, original)
            self.now = NOW + timedelta(minutes=5)
            change = replace(original, id='ajuste', supersedes='original', quantity=30,
                             transferred=resources(18, 120, 300), actual=resources(18, 120, 300),
                             discovered_at=self.now)
            after = db.record_fact(ACCOUNT, change)
            self.assertEqual(db.record_fact(ACCOUNT, original), before)
            self.assertEqual(db.record_fact(ACCOUNT, change), after)
            with self.assertRaisesRegex(TreasuryError, 'CORRECTION_WITHOUT_CURRENT_PREDECESSOR'):
                db.record_fact(ACCOUNT, replace(change, id='um-segundo-ajuste'))
        with self.store() as db:
            self.assertEqual(db.view(ACCOUNT, version=before).commitments[0].open_quantity, 40)
            corrected = db.view(ACCOUNT).commitments[0]
            self.assertEqual((corrected.pending_quantity, corrected.open_quantity), (70, 30))

    def test_replay_from_log_matches_checkpoint(self):
        with self.store() as db:
            self.start(db)
            self.reserve(db)
            rebuilt, stored, matched = db.replay(ACCOUNT)
            self.assertTrue(matched)
            self.assertEqual(_dump_view(rebuilt), stored)
            history = db.history(ACCOUNT, 'a')
            self.assertTrue(history)
            self.assertEqual(history[-1][5], 'human')
            self.assertIsNotNone(history[-1][6])
            self.assertIsNotNone(history[-1][7])

    def test_kill_mid_transaction_recovers_previous_commit(self):
        with self.store() as db:
            self.start(db)
            before = db.view(ACCOUNT)
        script = (
            'import os, sqlite3\n'
            f'db = sqlite3.connect({str(self.path)!r})\n'
            'db.execute("BEGIN IMMEDIATE")\n'
            'db.execute("INSERT INTO events(account,version,command_id,kind,body,applied_at,digest,actor) '
            'VALUES (\'conta\', 99, \'crash\', \'reserve\', \'[]\', \'2026-12-10T00:00:00+00:00\', \'x\', \'human\')")\n'
            'os._exit(1)\n'
        )
        crashed = subprocess.run([sys.executable, '-c', script], check=False)
        self.assertEqual(crashed.returncode, 1)
        with self.store() as db:
            self.assertEqual(db.view(ACCOUNT), before)
            self.reserve(db)
            self.assertEqual(db.view(ACCOUNT).commitments[0].pending_quantity, 100)

    def test_killed_writer_releases_busy_lock_for_waiting_financial_transaction(self):
        with self.store() as db:
            self.start(db)
            before = db.view(ACCOUNT)

        writer_ready = self.path.with_suffix('.writer-ready')
        contender_started = self.path.with_suffix('.contender-started')
        writer_script = (
            'import sqlite3, time\n'
            f'connection = sqlite3.connect({str(self.path)!r}, timeout=15)\n'
            'connection.execute("BEGIN IMMEDIATE")\n'
            'connection.execute("INSERT INTO events(account,version,command_id,kind,body,applied_at,digest,actor) '
            'VALUES (?,?,?,?,?,?,?,?)", ("conta", 99, "crash-mid-contention", "reserve", "[]", '
            '"2026-12-10T00:00:00+00:00", "x", "human"))\n'
            f'open({str(writer_ready)!r}, "w").close()\n'
            'time.sleep(60)\n'
        )
        contender_script = (
            f'open({str(contender_started)!r}, "w").close()\n'
            'from datetime import date, datetime, timedelta, timezone\n'
            'from decimal import Decimal\n'
            'from strategos.treasury import Evidence, MarginBasis, MarginObservation, SessionConfig, Verification\n'
            'from strategos.treasury_store import FinancialStore\n'
            'now = datetime.fromisoformat("2026-12-10T10:00:00-03:00")\n'
            'proof = Evidence("margin", "fixture", now, now, "v1", "explicit validity", '
            'now + timedelta(hours=3), Verification.VALID)\n'
            'config = SessionConfig("session", "conta", date(2026, 12, 10), '
            'MarginObservation(proof, MarginBasis.GROSS, Decimal(5000)), Decimal(500), '
            'Decimal(150), Decimal(100), Decimal(80), account_timezone=timezone(timedelta(hours=-3)))\n'
            f'with FinancialStore({str(self.path)!r}, clock=lambda: now) as db:\n'
            '    db.close_session("contended-close", "conta", "session")\n'
        )
        writer = subprocess.Popen([sys.executable, '-c', writer_script],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        contender = None
        try:
            deadline = time.monotonic() + 5
            while not writer_ready.exists() and writer.poll() is None and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertTrue(writer_ready.exists(), 'writer did not acquire BEGIN IMMEDIATE')

            contender = subprocess.Popen([sys.executable, '-c', contender_script],
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            deadline = time.monotonic() + 5
            while not contender_started.exists() and contender.poll() is None and time.monotonic() < deadline:
                time.sleep(.01)
            if not contender_started.exists():
                output, error = contender.communicate(timeout=1)
                self.fail(f'contending process did not start: {error or output}')
            time.sleep(.25)
            if contender.poll() is not None:
                output, error = contender.communicate()
                self.fail(f'contender exited while writer held lock: {error or output}')

            writer.terminate()
            writer.wait(timeout=5)
            output, error = contender.communicate(timeout=20)
            self.assertEqual(contender.returncode, 0, error or output)
        finally:
            if writer.poll() is None:
                writer.kill()
                writer.wait(timeout=5)
            if contender is not None and contender.poll() is None:
                contender.kill()
                contender.wait(timeout=5)

        with self.store() as db:
            self.assertEqual(db.view(ACCOUNT).version, before.version + 1)
            self.assertEqual([row[1] for row in db.history(ACCOUNT)],
                             ['abertura', 'patrimonio', 'contended-close'])
            self.assertEqual(db.history(ACCOUNT)[-1][2], 'close')
            self.assertEqual(db._db.execute('PRAGMA busy_timeout').fetchone(), (15000,))

    def test_event_and_checkpoint_history_rows_reject_sql_updates_and_deletes(self):
        with self.store() as db:
            self.start(db)
        statements = (
            ('UPDATE events SET actor=? WHERE account=? AND version=1', ('tamper', ACCOUNT)),
            ('DELETE FROM events WHERE account=? AND version=1', (ACCOUNT,)),
            ('UPDATE checkpoints SET state=? WHERE account=? AND version=1', ('{}', ACCOUNT)),
            ('DELETE FROM checkpoints WHERE account=? AND version=1', (ACCOUNT,)),
        )
        for statement, params in statements:
            with self.subTest(statement=statement), closing(sqlite3.connect(self.path)) as connection, connection:
                with self.assertRaisesRegex(sqlite3.IntegrityError, 'FINANCIAL_HISTORY_APPEND_ONLY'):
                    connection.execute(statement, params)

    def test_concurrent_writers_on_the_same_commitment(self):
        with self.store() as db:
            self.start(db)
            self.reserve(db)
            version = db.view(ACCOUNT).version
        ready = Barrier(2)

        def race(command):
            with self.store() as db:
                ready.wait(timeout=10)
                try:
                    db.amend(command, ACCOUNT, proposal(quantity=110, risk=66), limit(), expected_version=version)
                    return 'OK'
                except TreasuryError as error:
                    return error.code

        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(race, ('amend-a', 'amend-b')))
        self.assertCountEqual(results, ['OK', 'OBSOLETE_SNAPSHOT'])
        with self.store() as db:
            self.assertEqual(db.view(ACCOUNT).commitments[0].selected_quantity, 110)

    def test_replay_detects_checkpoint_tampering(self):
        with self.store() as db:
            self.start(db)
            self.reserve(db)
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute('DROP TRIGGER financial_checkpoints_no_update')
            connection.execute("UPDATE checkpoints SET state='{}' WHERE version=3")
        with self.store() as db:
            with self.assertRaisesRegex(TreasuryError, 'INCONSISTENT_PROJECTION'):
                db.view(ACCOUNT)
            self.assertEqual(db.view(ACCOUNT, version=2).commitments, ())
