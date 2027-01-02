from __future__ import annotations

"""Trusted local bridge between operational facts and the central treasury."""
from .data_access import run_query as run_query, run_query_many as run_query_many


from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import astuple, replace
from datetime import date, datetime, timezone, tzinfo
from decimal import Decimal, ROUND_CEILING, ROUND_DOWN, localcontext
import json
from pathlib import Path

from . import CONTEXT, CalculationError, Costs, Result, Scenario, _decimal, by_capital, by_quantity
from .battle_trail import append_note as append_note, install as install, query as query
from .calculation_transfer import LocalProfile as LocalProfile, _amounts as _amounts, calculate as calculate
from .codec import _dump as _dump, _read_wire as _read_wire
from .json_types import as_int, as_list, as_object, as_text
from .communication import _time as _time
from .communication_types import Application as Application
from .geometry_protocol import VERSION as GEOMETRY_VERSION, decode_geometry, geometry, validate_geometry_state
from .integration_types import (
    GeometryPreview as GeometryPreview,
    GeometryReference as GeometryReference,
    ImportPreview as ImportPreview,
    OpeningPreview as OpeningPreview,
    PriceCase as PriceCase,
    Pricing as Pricing,
    Quote as Quote,
    Summary as Summary,
)
from .operations import OperationalSession as OperationalSession, Operations as Operations, _Projection as _Projection
from .participation import anticipatory_participation as anticipatory_participation
from .reconciliation import Charge as Charge, JournalRecord as JournalRecord, Movement as Movement, MovementKind as MovementKind, PositionKey as PositionKey, Report as Report, Reversal as Reversal, ResultBase as ResultBase, Stamp as Stamp
from .tariff_profile import (
    ACCOUNT as ACCOUNT,
    DOCUMENTED as DOCUMENTED,
    PROFILE as PROFILE,
    REFERENCE_PRODUCTS as REFERENCE_PRODUCTS,
    UNKNOWN as UNKNOWN,
    AccountTariff as AccountTariff,
    BrokerEvidence as BrokerEvidence,
    estimate as estimate,
    projected_cost as projected_cost,
)
from .tax_provision import TaxPolicy as TaxPolicy
from .treasury import Allocation as Allocation, Evidence as Evidence, MarginObservation as MarginObservation, MoneyObservation as MoneyObservation, SessionConfig as SessionConfig, TreasuryError as TreasuryError, Verification as Verification, ZERO as ZERO, _instant as _instant, _label as _label, _money as _money, _require as _require, _utc as _utc
from .treasury_store import (
    ExternalLimit as ExternalLimit,
    Fact as Fact,
    FactKind as FactKind,
    FinancialStore as FinancialStore,
    Terms as Terms,
    _create_financial_tables as _create_financial_tables,
    _ensure_financial_history_append_only as _ensure_financial_history_append_only,
)














def _geometry_text(value: Decimal | None) -> str | None:
    return None if value is None else format(value, 'f')


def _terms(value: object) -> Terms:
    assert isinstance(value, Terms)
    return value


GeometryKey = tuple[str, str, int, str]
GeometryHistory = dict[GeometryKey, list[GeometryReference]]






class _BoundOperations(Operations):
    def _check_binding(self) -> None:
        pass  # The parent integration checks the account binding under the writer lock.

    @contextmanager
    def _writing(self) -> Iterator[None]:
        _require(self._db.in_transaction, 'INTEGRATED_TRANSACTION_REQUIRED', self.session_id)
        yield


class IntegratedTreasury:
    """One SQLite authority at the canonical path of a local installation."""

    def __init__(self, installation: Path | str, account: str, session: str, *, clock: Callable[[], datetime] | None = None) -> None:
        self.path = Path(installation).resolve() / 'strategos.db'
        self.account = account
        self.session = session
        self.clock = clock if clock is not None else lambda: datetime.now(timezone.utc)
        self._ops = _BoundOperations(self.path, session)
        self._db = self._ops._db
        self._finance = FinancialStore._bind(self._db, self.clock)
        try:
            with self._transaction():
                self._install()
        except BaseException:
            self._ops.close()
            raise

    def __enter__(self) -> IntegratedTreasury:
        return self

    def __exit__(self, *exc: object) -> None:
        self._ops.close()

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        orig = self._ops._session, self._ops._last_batch
        try:
            with self._db, localcontext(CONTEXT):
                run_query(self._db, 'begin_immediate')
                self._refresh()
                yield
        except BaseException:
            self._ops._session, self._ops._last_batch = orig
            raise

    def _ops_session(self) -> OperationalSession:
        session = self._ops._session
        assert isinstance(session, OperationalSession)
        return session

    def _refresh(self) -> None:
        current = run_query(self._db, 'select_batches_2', (self.session,)).fetchone()[0]
        if current != self._ops._last_batch:
            session = self._ops._make_session(None)
            session._register_evidence_ids(self._ops._evidence_ids())
            self._ops._session = session
            self._ops._last_batch = self._ops._replay()

    @contextmanager
    def _reading(self) -> Iterator[None]:
        if self._db.in_transaction:
            yield
        else:
            with self._db:
                run_query(self._db, 'begin')
                self._refresh()
                yield

    def _install(self) -> None:
        if run_query(self._db, 'select_sqlite_schema_3').fetchone() is None:
            _create_financial_tables(self._db)
            for statement in (
                'create_integration_meta', 'insert_integration_meta', 'create_integration_accounts', 'create_integration_prices', 'create_integration_reservations', 'create_integration_facts',
                'create_integration_terms', 'create_integration_commands', 'create_integration_authorizations', 'create_integration_releases', 'create_integration_calculations',
            ):
                run_query(self._db, statement)
        versions = run_query(self._db, 'select_integration_meta').fetchall()
        if versions == [(1,)]:
            run_query(self._db, 'create_integration_geometry')
            run_query(self._db, 'index_geometry_scope')
            run_query(self._db, 'update_integration_meta')
            versions = [(2,)]
        if versions == [(2,)]:
            run_query(self._db, 'create_integration_geometry_wire')
            run_query(self._db, 'update_integration_meta_2')
            versions = [(3,)]
        if versions == [(3,)]:

            install(self._db)
            run_query(self._db, 'update_integration_meta_3')
            versions = [(4,)]
        if versions == [(4,)]:
            run_query(self._db, 'create_IF')
            run_query(self._db, 'update_integration_meta_4')
            versions = [(5,)]
        if versions == [(5,)]:
            run_query(self._db, 'create_IF_2')
            run_query(self._db, 'update_integration_meta_5')
            versions = [(6,)]
        if versions == [(6,)]:
            run_query(self._db, 'create_IF_3')
            run_query(self._db, 'create_IF_4')
            run_query(self._db, 'update_integration_meta_6')
            versions = [(7,)]
        _require(versions == [(7,)],
                 'INCOMPATIBLE_INTEGRATED_VERSION', str(self.path))
        _ensure_financial_history_append_only(self._db)
        binding = run_query(self._db, 'select_integration_accounts_2', (self.account, self.session)).fetchall()
        _require(not binding or binding == [(self.account, self.session)],
                 'DUPLICATE_FINANCIAL_AUTHORITY', self.account)
        if not binding:
            _require(not self._ops.applied_records(), 'OPERATIONAL_MIGRATION_REQUIRED', self.session)
            run_query(self._db, 'insert_integration_accounts', (self.account, self.session))

    def battle_trail(self, session: str | None = None, **filters: object) -> dict[str, object]:

        with self._reading():
            asset = filters.get('asset')
            plan = filters.get('plan')
            scenario = filters.get('scenario')
            nature = filters.get('nature')
            assert asset is None or isinstance(asset, str)
            assert plan is None or isinstance(plan, str)
            assert scenario is None or isinstance(scenario, str)
            assert nature is None or isinstance(nature, str)
            return query(self._db, session or self.session, asset=asset, plan=plan, scenario=scenario, nature=nature)

    def battle_sessions(self) -> tuple[str, ...]:
        with self._reading():
            return tuple(row[0] for row in run_query(self._db, 'select_integration_accounts_3'))

    def disputed_price_ids(self) -> set[object]:
        with self._reading():
            return {ref for raw, in run_query(self._db, 'select_battle_notes_3', (self.session,)) for ref in json.loads(raw).get('references', ())}

    def price_disputed(self, row: dict[str, object], disputes: set[object] | None = None) -> bool:
        links = self.disputed_price_ids() if disputes is None else disputes
        return any(isinstance(ref, str) and ref.startswith(f"operacional:{row.get('message_id')}/") for ref in links)

    def add_battle_note(self, identifier: str, nature: str, text: str, **details: object) -> str:

        with self._transaction():
            reference = details.get('reference')
            corrects = details.get('corrects')
            fact = details.get('fact')
            available = details.get('available')
            evidence = details.get('evidence')
            assets = details.get('assets', ())
            assert reference is None or isinstance(reference, str)
            assert corrects is None or isinstance(corrects, str)
            assert fact is None or isinstance(fact, str)
            assert available is None or isinstance(available, str)
            assert evidence is None or isinstance(evidence, dict)
            assert isinstance(assets, tuple)
            return append_note(self._db, self.session, identifier, self.clock().isoformat(),
                               nature, text, reference=reference, corrects=corrects, fact=fact,
                               available=available, evidence=evidence, assets=assets)

    def open_session(self, command: str, config: SessionConfig) -> object:
        _require(config.account_id == self.account, 'ACCOUNT_MISMATCH', config.account_id)
        with self._transaction():
            return self._finance.open_session(command, config)

    def preview_opening(self, config: SessionConfig, equity: MoneyObservation, *, tariff_profile: str | None = None) -> OpeningPreview:
        with self._reading():
            return self._preview_opening(config, equity, tariff_profile)

    def _preview_opening(self, config: SessionConfig, equity: MoneyObservation, tariff_profile: str | None = None) -> OpeningPreview:

        if tariff_profile is not None:
            _require(tariff_profile == PROFILE.id and config.operational_day >= PROFILE.b3_since,
                     'TARIFF_PROFILE_UNAVAILABLE', str(tariff_profile))
        _require(config.account_id == self.account, 'ACCOUNT_MISMATCH', config.account_id)
        state, version, _, last = self._finance._read(self.account)
        now = _utc(self.clock())
        _require(last is None or now >= last, 'CLOCK_WENT_BACKWARDS', self.account)
        with localcontext(CONTEXT):
            state.apply('open', (config,), now)
            state.apply('observation', (None, equity), now)
            financial = state.view(version + 2, now).financial
        return OpeningPreview(config, equity, version, financial, tariff_profile)

    def confirm_opening(self, preview: OpeningPreview, *, authorized: bool) -> object:
        _require(authorized is True, 'AUTHORIZATION_REQUIRED', preview.config.id)
        with self._transaction():
            version = self._finance._read(self.account)[1]
            _require(version == preview.base_version, 'OBSOLETE_PREVIEW', 'Session opening.')
            current = self._preview_opening(preview.config, preview.equity, preview.tariff_profile).financial
            prior = preview.financial
            _require((current.risk, current.margin, current.exposure, current.reasons) ==
                     (prior.risk, prior.margin, prior.exposure, prior.reasons),
                     'OBSOLETE_PREVIEW', 'Validity or availability changed.')
            self._finance.open_session('abertura-' + preview.config.id, preview.config)
            if preview.tariff_profile is not None:
                run_query(self._db, 'insert_integration_tariff_profiles', (self.account, preview.config.id, preview.tariff_profile))
            return self._finance.observe('patrimonio-' + preview.config.id, self.account, equity=preview.equity)

    def tariff_profile(self, financial_session: str) -> str | None:
        with self._reading():
            row = run_query(self._db, 'select_integration_tariff_profiles', (self.account, financial_session)).fetchone()
            return row[0] if row else None

    def active_tariff_profile(self) -> str | None:
        with self._reading():
            sessions = self._finance._read(self.account)[0].book.sessions
            return self.tariff_profile(sessions[-1].config.id) if sessions else None

    def estimate_tariff(self, financial_session: str, day: date, allocations: object, **inputs: object) -> object:

        _require(self.tariff_profile(financial_session) == PROFILE.id,
                 'TARIFF_PROFILE_UNAVAILABLE', financial_session)
        assert isinstance(allocations, (list, tuple))
        adtv = inputs.get('adtv')
        first_tier = inputs.get('first_tier', False)
        broker = inputs.get('broker')
        exceptional = inputs.get('exceptional')
        assert adtv is None or isinstance(adtv, Decimal)
        assert isinstance(first_tier, bool)
        assert exceptional is None or isinstance(exceptional, Decimal)
        assert broker is None or isinstance(broker, BrokerEvidence)
        return estimate(day, allocations, adtv=adtv, first_tier=first_tier, broker=broker, exceptional=exceptional)

    def publish_account_tariff(self, terms: AccountTariff, *, authorized: bool = False) -> None:

        _require(authorized is True, 'AUTHORIZATION_REQUIRED', 'tariff registration')
        _require(type(terms) is AccountTariff, 'INVALID_INPUT', 'tariff registration')
        proof = terms.evidence
        terms.costing()
        body = _dump((proof, terms.asset, terms.direction, terms.product, terms.month, terms.adtv,
                      terms.brokerage_cycle, terms.brokerage_taxes_cycle, terms.exceptional_cycle))
        with self._transaction():
            _require(proof.recorded_at <= self.clock(), 'INVALID_TIMESTAMP', proof.id)
            old = run_query(self._db, 'select_integration_account_tariffs', (self.account, proof.id)).fetchone()
            if old:
                _require(old[0] == body, 'EVIDENCE_MISMATCH', proof.id)
                return
            prior = run_query(self._db, 'select_integration_account_tariffs_2', (self.account, PROFILE.id, terms.asset, terms.direction)).fetchone()
            if prior:
                decoded = _read_wire(json.loads(prior[0]))
                assert isinstance(decoded, tuple)
                previous = AccountTariff(*decoded)
                _require(terms.month >= previous.month and proof.observed_at >= previous.evidence.observed_at,
                         'SUPERSEDED_EVIDENCE', proof.id)
            run_query(self._db, 'insert_integration_account_tariffs', (self.account, PROFILE.id, terms.asset, terms.direction, proof.id, body))

    def tariff_cost(self, config: SessionConfig, asset: str, direction: int) -> tuple[str, Costs | None]:

        with self._reading():
            profile = self.tariff_profile(config.id)
            if profile is None:
                return 'LOCAL_PREMISES', None
            instant = self.clock()
            assert config.account_timezone is not None
            today = instant.astimezone(config.account_timezone).date()
            if profile != PROFILE.id or today != config.operational_day or today < PROFILE.b3_since:
                return UNKNOWN, None
            row = run_query(self._db, 'select_integration_account_tariffs_2', (self.account, profile, asset, direction)).fetchone()
            if row:
                decoded_terms = _read_wire(json.loads(row[0]))
                assert isinstance(decoded_terms, tuple)
                terms = AccountTariff(*decoded_terms)
                if terms.month != today.replace(day=1) or terms.evidence.status_at(instant) is not Verification.VALID:
                    return UNKNOWN, None
                costs = terms.costing()
                return (ACCOUNT, costs) if costs is not None else (UNKNOWN, None)
            if REFERENCE_PRODUCTS.get(asset) not in ('share', 'etf') or direction not in (-1, 1):
                return UNKNOWN, None
            return DOCUMENTED, projected_cost(f'{profile}:{DOCUMENTED}:B3_PRIMEIRA_FAIXA', ZERO)

    def current_pricing(self, asset: str, direction: int) -> Pricing | None:
        with self._reading():
            found = self._pricing(asset, direction)
            if found and found[1].evidence.status_at(self.clock()) is Verification.VALID:
                return found[1]
            return None

    def reservation_details(self, intent_id: str) -> tuple[object, object]:
        with self._reading():
            row = run_query(self._db, 'select_integration_reservation_events_7', (self.account, intent_id)).fetchone()
            return (_read_wire(json.loads(row[0])), row[1]) if row else (None, None)

    def commitments_for_position(self, position_id: str) -> tuple[object, ...]:
        with self._reading():
            ids = {row[0] for row in run_query(self._db, 'select_integration_reservation_events_8', (self.account, position_id))}
            return tuple(row for row in self._finance.view(self.account).commitments
                         if row.id in ids and row.open_quantity)

    def close_session(self, command: str, identifier: str) -> object:
        with self._transaction():
            return self._finance.close_session(command, self.account, identifier)

    def observe(self, command: str, **observations: object) -> object:
        with self._transaction():
            margin = observations.get('margin')
            equity = observations.get('equity')
            assert margin is None or isinstance(margin, MarginObservation)
            assert equity is None or isinstance(equity, MoneyObservation)
            return self._finance.observe(command, self.account, margin=margin, equity=equity)

    def set_policy(self, command: str, policy: TaxPolicy, *, supersedes: str | None = None) -> object:
        with self._transaction():
            return self._finance.set_policy(command, self.account, policy, supersedes=supersedes)

    def publish_pricing(self, pricing: Pricing) -> object:
        _require(pricing.account == self.account, 'ACCOUNT_MISMATCH', pricing.account)
        proof = pricing.evidence
        with self._transaction():
            _require(_utc(proof.recorded_at) <= _utc(self.clock()), 'INVALID_TIMESTAMP', proof.id)
            existing = run_query(self._db, 'select_integration_prices_5', (self.account, proof.id, proof.version)).fetchone()
            if existing:
                _require(existing[1] == pricing.wire(), 'EVIDENCE_CONFLICT', proof.id)
                return existing[0]
            current = self._pricing(pricing.asset, pricing.direction)
            _require(not current or _utc(proof.observed_at) >= _utc(current[1].evidence.observed_at),
                     'SUPERSEDED_EVIDENCE', proof.id)
            return run_query(self._db, 'insert_integration_prices', (self.account, pricing.asset, pricing.direction, proof.id, proof.version, pricing.wire())).lastrowid

    def _pricing(self, asset: str, direction: int) -> tuple[int, Pricing] | None:
        row = run_query(self._db, 'select_integration_prices_3', (self.account, asset, direction)).fetchone()
        return (row[0], Pricing.from_wire(row[1])) if row else None

    def _pricing_version(self, sequence: int) -> Pricing:
        row = run_query(self._db, 'select_integration_prices_4', (self.account, sequence)).fetchone()
        _require(row is not None, 'UNKNOWN_EVIDENCE', str(sequence))
        assert row is not None
        return Pricing.from_wire(row[0])

    def _pending(self) -> tuple[str, ...]:
        return tuple(row[0] for row in run_query(self._db, 'select_integration_fact_events_5', (self.account,)))

    def quote(self, plan: str, revision: int, scenario: str, *, selected: int | None = None, goal: Decimal | None = None, operation: str | None = None) -> Quote:
        with self._reading():
            return self._quote(plan, revision, scenario, selected=selected, goal=goal, operation=operation)

    def _quote(self, plan: str, revision: int, scenario: str, *, selected: int | None, goal: Decimal | None, operation: str | None) -> Quote:
        instant = self.clock()
        view = self._finance.view(self.account)
        data = as_object(self._ops.export_state('preview-integrada', now=instant.isoformat(), plan_id=plan)['data'])
        plans = as_list(data['plans'])
        head = as_object(plans[0])
        _require(head['revision'] == revision, 'STALE_REVISION', plan)
        contexts = as_list(data['context'])
        current = as_object(contexts[0])
        current_plan = as_object(current['current'])
        case = next((as_object(item) for item in as_list(current_plan['scenarios']) if as_object(item)['id'] == scenario), None)
        _require(case is not None, 'UNKNOWN_REFERENCE', scenario)
        assert case is not None
        operation = operation or 'op-' + as_text(head['asset'])
        direction = {'buy': 1, 'sell': -1}.get(as_text(case['side']))
        found = self._pricing(as_text(head['asset']), direction) if direction is not None else None
        reasons: list[str] = []
        disputes = self.disputed_price_ids()
        observations = [as_object(row) for row in as_list(data['observations'])]
        if any(row['field'] == 'price' and self.price_disputed(row, disputes) for row in observations):
            reasons.append('DISPUTED_PRICE')

        anticipatory = case['state'] == 'waiting' and anticipatory_participation(
            case, found[1] if found else None, observations, instant)
        if (head['state'] != 'active' or (case['state'] != 'confirmed' and not anticipatory)
                or case['entry'] is None or case.get('missing_data')):
            reasons.append('SCENARIO_NOT_AUTHORIZABLE')
        if not found or found[1].evidence.status_at(instant) is not Verification.VALID:
            reasons.append('EVIDENCE_UNAVAILABLE')
            return Quote(plan, revision, scenario, selected, goal, operation, view.version,
                         found[0] if found else None, None, None, (), tuple(reasons))
        if self._pending():
            reasons.append('SYNC_PENDING')

        _, p = found
        funds = self._finance._read(self.account)[0].view(view.version, instant, operation).financial

        basis, costs = self.tariff_cost(funds.session.config, p.asset, p.direction)
        cost_id = costs.id if costs else None
        projected_capacity: int | None = None
        if basis == UNKNOWN or (costs is None and p.costs is None):
            reasons.append('UNDETERMINED_TARIFF')
            return Quote(plan, revision, scenario, selected, goal, operation, view.version,
                         found[0], None, None, (), tuple(reasons),
                         cost_basis=UNKNOWN)
        reasons.extend(code for code in funds.reasons if code != 'EXTERNAL_CONSTRAINTS_NOT_EVALUATED')
        if p.provision_rate is None:
            reasons.append('UNKNOWN_PROJECTED_PROVISION')
        current_quantity = sum(row.pending_quantity + row.open_quantity
                               for row in view.commitments if row.asset == p.asset)
        external = max(0, p.external_quantity - current_quantity)
        chosen_costs = costs or p.costs
        assert chosen_costs is not None
        model = Scenario(scenario, p.instrument, chosen_costs, p.direction, p.conservative.entry, p.conservative.exit)
        exposure_price = max(item.entry for item in (p.ideal, p.conservative, p.adverse))
        with localcontext(CONTEXT):
            margin_cap = None if funds.margin.usable is None else min(
                p.instrument.max_quantity, int(funds.margin.usable // p.margin_per_share))
            exposure = funds.exposure.internal_remaining
            trade_budget, daily_budget = funds.risk.operation_capacity, funds.risk.free
            if basis == ACCOUNT:
                trade_budget = None if trade_budget is None else trade_budget.quantize(Decimal('.01'), rounding=ROUND_DOWN)
                daily_budget = None if daily_budget is None else daily_budget.quantize(Decimal('.01'), rounding=ROUND_DOWN)
            result = by_capital(model, exposure_budget=None if exposure is None else max(ZERO, exposure),
                                margin_quantity_limit=margin_cap, liquidity_quantity_limit=min(p.liquidity, external),
                                adverse_entry=p.adverse.entry, adverse_exit=p.adverse.exit,
                                exposure_entry=exposure_price, trade_budget=trade_budget,
                                daily_budget=daily_budget, goal=goal, selected_quantity=selected,
                                provision=p.provision())
            scenarios: tuple[Result, ...] = () if selected is None else tuple(
                by_quantity(replace(model, entry=item.entry, exit=item.exit), selected, provision=p.provision())
                for item in (p.ideal, p.conservative, p.adverse)
            )
            reasons.extend(result.reasons)
            if basis == DOCUMENTED:
                projected_capacity = result.admissible_quantity if not reasons else None
                reasons.append('DOCUMENTED_TARIFF_DOES_NOT_AUTHORIZE')
            if reasons:
                result = replace(result, admissible_quantity=None, status='ADMISSIBILITY_UNDETERMINED',
                                 selection_status='ADMISSIBILITY_UNDETERMINED' if selected else None,
                                 calculation=None)
            allocation = None
            if selected is not None and result.admissible_quantity is not None and selected <= result.admissible_quantity:
                risk = max(ZERO, -scenarios[2].N)
                if basis == ACCOUNT:
                    risk = risk.quantize(Decimal('.01'), rounding=ROUND_CEILING)
                allocation = Allocation(risk, selected * p.margin_per_share,
                                        selected * exposure_price)
        return Quote(plan, revision, scenario, selected, goal, operation, view.version,
                     found[0], result, allocation, scenarios, tuple(dict.fromkeys(reasons)),
                     cost_basis=basis, cost_id=cost_id, projected_capacity=projected_capacity)

    def financial_planning(self, assets: set[str], *, goal: Decimal | None = None, quantities: dict[str, int] | None = None) -> dict[str, object]:
        """Read-only matrix, remaining daily target, and a balanced split between assets."""
        with self._reading(), localcontext(CONTEXT):
            return self._financial_planning(set(assets), goal, quantities or {})

    def _financial_planning(self, assets: set[str], goal: Decimal | None, quantities: dict[str, int]) -> dict[str, object]:
        view = self._summary()
        config = view.financial.financial.session.config
        realized = view.target_today.for_target if view.target_today else None
        if (realized is None and not view.pending and view.net == ZERO and view.provision
                and not view.provision.reasons
                and all(day.competence != config.operational_day for day in view.provision.days)):
            realized = ZERO
        if realized is None:
            remaining: Decimal | None = None
        else:
            assert config.net_goal is not None
            remaining = max(ZERO, config.net_goal - realized)
        if goal is not None:
            _money(goal, 'objective')
            _require(goal == goal.quantize(Decimal('.01')), 'INVALID_INPUT', 'objective em centavos')
        target = remaining if goal is None else goal
        data = as_object(self._ops.export_state('planejamento-financeiro', now=self.clock().isoformat(), detailed=True)['data'])
        active = {as_text(plan['plan_id']): plan for plan in view.plans
                  if plan['state'] == 'active' and as_text(plan['asset']) in assets}
        cases: list[tuple[str, str, int, str]] = []
        for raw_context in as_list(data['context']):
            context = as_object(raw_context)
            current = context['current']
            head = active.get(as_text(context['plan_id'])) if current else None
            if not head:
                continue
            current_plan = as_object(current)
            for raw_case in as_list(current_plan['scenarios']):
                case = as_object(raw_case)
                if case['side'] in ('buy', 'sell') and case['state'] in ('confirmed', 'waiting'):
                    cases.append((as_text(head['asset']), as_text(head['plan_id']), as_int(head['revision']), as_text(case['id'])))
        eligible = sorted({row[0] for row in cases})
        shares: dict[str, Decimal] = {}
        if target is not None and eligible:
            cents, extra = divmod(int(target * 100), len(eligible))
            shares = {asset: Decimal(cents + (index < extra)).scaleb(-2)
                      for index, asset in enumerate(eligible)}
        matrix: list[dict[str, object]] = []
        for asset, plan, revision, case_id in sorted(cases):
            goal_share = shares.get(asset) or None
            quote = self.quote(plan, revision, case_id, selected=quantities.get(asset), goal=goal_share)
            if quote.selected is None and quote.calculation and quote.calculation.required_quantity:
                quote = self.quote(plan, revision, case_id, selected=quote.calculation.required_quantity, goal=goal_share)
            matrix.append({
                'asset': asset, 'plan': plan, 'cenario': case_id, 'tariff_basis': quote.cost_basis,
                'projected_quantity': quote.selected,
                'required_quantity': quote.calculation.required_quantity if quote.calculation else None,
                'admissible_quantity': quote.calculation.admissible_quantity if quote.calculation else None,
                'conditional_capacity': quote.projected_capacity, 'pending': quote.reasons,
                'projections': tuple(dict(gross=item.B, estimated_cost=item.C, after_costs=item.N,
                                       provision=item.delta_T, after_provision=item.L) for item in quote.scenarios),
            })
        return {'remaining_goal': {'goal': config.net_goal, 'managerial_realized': realized, 'remaining': remaining},
                'possibility_matrix': matrix, 'objective_distribution': shares,
                'criterion': 'Equal split by asset, with the remainder in cents. Scenarios of the same asset are alternatives. '
                            'Quantities do not add simultaneous capacity. Projections are in ideal, conservative, and adverse order. '
                            'The documentary estimate covers only B3 in the first tier.'}

    def _messages(self) -> dict[str, dict[str, object]]:
        messages: dict[str, dict[str, object]] = {}
        for record in self._ops.applied_records():
            assert record.message is not None
            messages[as_text(record.message['id'])] = record.message
        return messages

    def save_geometry(self, identifier: str, asset: str, plan: str, revision: int, scenario: str,
                      reference: Decimal | None, target: Decimal | None, *,
                      source: str, observed_at: datetime, valid_until: datetime) -> None:
        _label(identifier, 'id')
        _label(source, 'source')
        _instant(observed_at, 'observed_at')
        _instant(valid_until, 'valid_until')
        for value in (reference, target):
            if value is not None:
                _decimal(value, 'geometry', positive=True)
        with self._transaction():
            self._save_geometry(identifier, asset, plan, revision, scenario, reference, target,
                                source=source, observed_at=observed_at, valid_until=valid_until,
                                now=_utc(self.clock()))

    def _save_geometry(self, identifier: str, asset: str, plan: str, revision: int, scenario: str,
                       reference: Decimal | str | None, target: Decimal | str | None, *,
                       source: str, observed_at: datetime, valid_until: datetime, now: datetime) -> None:
        data = (asset, plan, revision, scenario, None if reference is None else str(reference),
                None if target is None else str(target), source, _utc(observed_at).isoformat(),
                _utc(valid_until).isoformat())
        prior = run_query(self._db, 'select_integration_geometry_3', (self.account, self.session, identifier)).fetchone()
        if prior is not None:
            _require(prior == data, 'EVENT_CONFLICT', identifier)
            return
        _require(_utc(observed_at) <= now < _utc(valid_until), 'GEOMETRY_OUTSIDE_VALIDITY', identifier)
        self._geometry_scope(asset, plan, revision, scenario, now)
        run_query(self._db, 'insert_integration_geometry', (self.account, self.session, identifier, *data, now.isoformat()))


    def _geometry_scope(self, asset: str, plan: str, revision: int, scenario: str, now: datetime) -> None:
        state = as_object(self._ops.export_state('context-geometria', now=now.isoformat(), plan_id=plan,
                                                 detailed=True)['data'])
        plans = as_list(state['plans'])
        head = as_object(plans[0])
        _require(len(plans) == 1 and (head['asset'], head['revision'])
                 == (asset, revision), 'GEOMETRY_REVISION_MISMATCH', plan)
        current = as_object(as_object(as_list(state['context'])[0])['current'])
        _require(any(as_object(item)['id'] == scenario for item in as_list(current['scenarios'])),
                 'UNKNOWN_REFERENCE', scenario)


    def preview_geometry(self, raw: str) -> GeometryPreview:
        with self._reading():
            return self._preview_geometry(raw, _utc(self.clock()))

    def _preview_geometry(self, raw: str, now: datetime) -> GeometryPreview:
        message = decode_geometry(raw)
        identifier = as_text(message['id'])
        _require(message['session'] == self.session, 'SESSION_MISMATCH', self.session)
        stored = run_query(self._db, 'select_integration_geometry_wire', (self.account, self.session, identifier)).fetchone()
        if stored:
            _require(decode_geometry(stored[0]) == message, 'EVENT_CONFLICT', identifier)
            return GeometryPreview(raw, message, 'ALREADY_APPLIED', identifier)
        payload = as_object(message['data'])
        scope: GeometryKey = (as_text(payload['asset']), as_text(message['plan_id']),
                              as_int(message['base_revision']), as_text(payload['scenario_id']))
        history = self.geometry_history()
        records = history.get(scope, [])
        latest = records[-1] if records else None
        _require(not any(item.id == identifier for items in history.values() for item in items),
                 'EVENT_CONFLICT', identifier)
        if 'corrects' in message:
            _require(latest is not None and latest.id == message['corrects'],
                     'GEOMETRY_CORRECTION_MISMATCH', 'The correction must point to the latest reference of the same scenario.')
        observed, deadline = (_time(payload[key], '$.data.' + key) for key in ('observed_at', 'valid_until'))
        created = _time(message['created_at'], '$.created_at')
        _require(observed <= created <= now < deadline, 'GEOMETRY_OUTSIDE_VALIDITY', identifier)
        if latest and 'corrects' not in message:
            _require(latest.observed_at <= observed, 'GEOMETRY_OBSERVATION_SUPERSEDED', identifier)
        self._geometry_scope(*scope, now)
        return GeometryPreview(raw, message, 'READY', latest.id if latest else None)

    def apply_geometry(self, preview: GeometryPreview, *, authorized: bool) -> str:
        _require(authorized is True, 'AUTHORIZATION_REQUIRED', 'Confirme o record da geometria.')
        with self._transaction():
            now = _utc(self.clock())
            checked = self._preview_geometry(preview.raw, now)
            _require(checked == preview, 'OBSOLETE_PREVIEW', 'Generate a new geometry preview.')
            if checked.status == 'ALREADY_APPLIED':
                return checked.status
            msg, data = checked.message, as_object(checked.message['data'])
            reference = data['initial_reference']
            target = data['target_price']
            assert reference is None or isinstance(reference, str)
            assert target is None or isinstance(target, str)
            self._save_geometry(as_text(msg['id']), as_text(data['asset']), as_text(msg['plan_id']),
                                as_int(msg['base_revision']), as_text(data['scenario_id']),
                                reference, target,
                                source=as_text(data['source']),
                                observed_at=_time(data['observed_at'], '$.data.observed_at'),
                                valid_until=_time(data['valid_until'], '$.data.valid_until'), now=now)
            run_query(self._db, 'insert_integration_geometry_wire', (self.account, self.session, as_text(msg['id']), preview.raw))
            return 'APPLIED'

    def export_geometry(self, identifier: str, *, asset: str | None = None, plan_id: str | None = None) -> dict[str, object]:
        with self._reading():
            now = _utc(self.clock())
            packet = self.export_state(identifier, asset=asset, plan_id=plan_id, detailed=True)
            data = as_object(packet['data'])
            histories = self.geometry_history()
            contexts = {as_text(as_object(row)['plan_id']): as_object(as_object(row)['current'])
                        for row in as_list(data['context'])}
            plans = {as_text(as_object(row)['plan_id']): as_object(row) for row in as_list(data['plans'])}
            scopes: dict[GeometryKey, list[GeometryReference] | tuple[()]] = {
                key: records for key, records in histories.items()
                if key[1] in plans and (asset is None or key[0] == asset)
            }
            for key, head in plans.items():
                for raw_case in as_list(contexts[key]['scenarios']):
                    case_row = as_object(raw_case)
                    scopes.setdefault((as_text(head['asset']), key, as_int(head['revision']), as_text(case_row['id'])), ())
            originals = dict(run_query(self._db, 'select_integration_geometry_wire_2', (self.account, self.session)))
            out: list[dict[str, object]] = []
            for (scope_asset, plan, revision, scenario), records in scopes.items():
                head = plans[plan]
                found_case = next((as_object(row) for row in as_list(contexts[plan]['scenarios'])
                                   if as_object(row)['id'] == scenario), None)
                case = found_case if found_case is not None else {}
                side_value = case.get('side') if revision == head['revision'] else None
                side = as_text(side_value) if isinstance(side_value, str) else None
                latest = records[-1] if records else None
                state = None
                if head['state'] == 'invalidated' or case.get('state') == 'invalidated':
                    state = 'INVALIDATED'
                elif revision != head['revision']:
                    state = 'HISTORICAL_REVISION'
                elif head['state'] == 'expired' or case.get('state') == 'expired' or (latest and not latest.valid_at(now)):
                    state = 'EXPIRED'
                observations = [as_object(row) for row in as_list(data['observations']) if as_object(row)['asset'] == scope_asset]
                if any(row['field'] == 'price' and self.price_disputed(row) for row in observations):
                    state = state or 'UNKNOWN'
                    observations = []
                motion = geometry(side, latest.reference if latest and not state else None,
                                  latest.target if latest and not state else None, observations, now)
                price = motion['price']
                assert price is None or isinstance(price, Decimal)
                totals: dict[str, str | None] = {}
                for label, field in (
                    ('total', 'total'), ('traveled', 'traveled'), ('remaining', 'remaining'),
                    ('consumed_percent', 'percent'),
                ):
                    amount = motion[field]
                    assert amount is None or isinstance(amount, Decimal)
                    totals[label] = _geometry_text(amount)
                out.append({
                    'asset': scope_asset, 'plan_id': plan, 'revision': revision, 'scenario_id': scenario,
                    'side': side, 'state': state or motion['state'],
                    'history': [{
                        'id': row.id, 'source': row.source,
                        'initial_reference': _geometry_text(row.reference), 'target_price': _geometry_text(row.target),
                        'observed_at': row.observed_at.isoformat(), 'valid_until': row.valid_until.isoformat(),
                        'applied_at': row.recorded_at.isoformat(),
                        'original_message': decode_geometry(originals[row.id]) if row.id in originals else None,
                    } for row in records],
                    'last_valid_price': _geometry_text(price), 'observation': motion['observation'],
                    'geometry': totals,
                })
            packet['schema'] = GEOMETRY_VERSION
            data['geometries'] = out
            validate_geometry_state(packet)
            return packet

    def geometry_history(self) -> GeometryHistory:
        with self._reading():
            rows = run_query(self._db, 'select_integration_geometry_2', (self.account, self.session))
            history: GeometryHistory = {}
            for asset, plan, revision, scenario, identifier, reference, target, source, observed, recorded, expires in rows:
                item = GeometryReference(identifier, None if reference is None else Decimal(reference),
                                         None if target is None else Decimal(target), source,
                                         datetime.fromisoformat(observed), datetime.fromisoformat(recorded),
                                         datetime.fromisoformat(expires))
                history.setdefault((asset, plan, revision, scenario), []).append(item)
            return history

    def _position_quota(self, projection: _Projection, zone: tzinfo) -> tuple[dict[tuple[object, date], int], set[object]]:
        opened: dict[tuple[object, date], int] = {}
        violations: set[object] = set()
        for event, asset, _, at in projection.openings:
            key = (asset, at.astimezone(zone).date())
            opened[key] = opened.get(key, 0) + 1
            if opened[key] > 2:
                violations.add(event)
        return opened, violations

    def _check_position_quota(self, terms: Terms, position_id: str | None, *, existing: str | None = None) -> str | None:
        view = self._finance.view(self.account)
        config = view.financial.session.config
        projection = self._ops_session().operational_projection()
        assert config.account_timezone is not None
        opened, _ = self._position_quota(projection, config.account_timezone)
        active = {key: row for key, row in projection.positions.items() if row.open_quantity}
        if position_id is not None:
            position = active.get(position_id)
            _require(position is not None and (position.asset, position.trade) == (terms.asset, terms.operation_id),
                     'ADDITION_WITHOUT_COMPATIBLE_POSITION', position_id)
            assert position is not None
            return position.side
        linked = dict(run_query(self._db, 'select_integration_reservation_events_2', (self.account,)))
        pending = {('posicao', linked[item.id]) if linked.get(item.id) else ('compromisso', item.id)
                   for item in view.commitments if item.asset == terms.asset and item.pending_quantity > 0
                   and linked.get(item.id) not in active}
        if existing is not None:
            bound = linked.get(existing)
            if bound in active:
                return None
            pending.discard(('posicao', bound) if bound else ('compromisso', existing))
        _require(opened.get((terms.asset, config.operational_day), 0) + len(pending) < 2,
                 'DAILY_POSITION_LIMIT', terms.asset)
        return None

    def authorize(self, command: str, intent_id: str, quote: Quote, *, authorized: bool = False, position_id: str | None = None) -> object:
        return self._authorize(command, intent_id, quote, authorized=authorized, position_id=position_id)

    def authorize_increase(self, command: str, order_id: str, intent_id: str, quote: Quote, *, authorized: bool = False) -> object:
        return self._authorize(command, intent_id, quote, authorized=authorized, order_id=order_id)

    def _authorize(self, command: str, intent_id: str, quote: Quote, *, authorized: bool,
                   order_id: str | None = None, position_id: str | None = None) -> object:
        _require(authorized is True, 'AUTHORIZATION_REQUIRED', intent_id)
        with self._transaction():
            payload = _dump(('autorizar', intent_id, quote, order_id) if position_id is None
                            else ('autorizar', intent_id, quote, order_id, position_id))
            if quote.cost_basis == 'LOCAL_PREMISES':
                legacy = json.loads(payload)
                for field in ('cost_basis', 'cost_id', 'projected_capacity'):
                    legacy[2]['value'].pop(field)
                payload = json.dumps(legacy, separators=(',', ':'), sort_keys=True)
            existing = self._previous_command(command, payload)
            if existing is not None:
                return existing
            intent = self._messages().get(intent_id)
            _require(intent is not None and intent['type'] == 'INTENT', 'UNKNOWN_INTENT', intent_id)
            assert intent is not None
            requested = as_object(intent['data'])
            _require((quote.plan, quote.revision, quote.scenario, quote.selected) ==
                     (intent.get('plan_id'), intent.get('base_revision'), requested.get('scenario_id'),
                      requested['quantity']), 'INTENT_MISMATCH', intent_id)
            current = self.quote(quote.plan, quote.revision, quote.scenario, selected=quote.selected,
                                 goal=quote.goal, operation=quote.operation)
            previous = run_query(self._db, 'select_integration_authorizations', (self.account, intent_id)).fetchone()
            _require(previous is None, 'INTENT_ALREADY_RESERVED', intent_id)
            _require(current.pricing_version == quote.pricing_version, 'SUPERSEDED_EVIDENCE', intent_id)
            _require(current.financial_version == quote.financial_version, 'OBSOLETE_SNAPSHOT', intent_id)
            _require(current == quote, 'QUOTE_MISMATCH', intent_id)
            _require(current.allocation is not None, 'INADMISSIBLE_PARTICIPATION', intent_id)
            assert current.pricing_version is not None and current.allocation is not None
            assert quote.selected is not None
            price = self._pricing_version(current.pricing_version)
            limit = Decimal(as_text(requested['limit_price']))
            _require((requested['asset'], requested['side']) ==
                     (price.asset, 'buy' if price.direction == 1 else 'sell')
                     and (limit <= price.adverse.entry if price.direction == 1 else limit >= price.adverse.entry),
                     'PRICE_OUTSIDE_EVIDENCE', intent_id)
            external = ExternalLimit(self.account, price.asset, price.external_quantity, price.evidence)
            terms = Terms('reserva-' + intent_id, price.asset, quote.operation or 'op-' + price.asset,
                          quote.selected, current.allocation)
            basis = terms.quantity
            if order_id is None:
                side = self._check_position_quota(terms, position_id)
                _require(side is None or side == requested['side'], 'ADDITION_WITHOUT_COMPATIBLE_POSITION',
                         position_id or intent_id)
                version = self._finance.reserve(command, self.account, terms, external,
                                                 expected_version=current.financial_version)
                run_query(self._db, 'insert_integration_reservations', (self.account, intent_id, terms.id, position_id, current.pricing_version, _dump(terms), version))
                self._append_reservation(intent_id, terms.id, None, position_id, current.pricing_version,
                                         None, terms, version, 'human', 'reserve')
            else:
                binding = self._reservation(order_id)
                _require(binding is not None and binding[1] == current.pricing_version,
                         'AMENDMENT_WITHOUT_COMMON_BASIS', order_id)
                assert binding is not None
                item = next(row for row in self._finance.view(self.account).commitments if row.id == binding[0])
                _require((item.asset, item.operation_id) == (terms.asset, terms.operation_id)
                         and item.pending_quantity > 0 and not item.cancellation_requested,
                         'INCOMPATIBLE_AMENDMENT', order_id)
                self._check_position_quota(terms, None, existing=item.id)
                with localcontext(CONTEXT):
                    added: list[Decimal | None] = []
                    for left, right in zip(astuple(item.pending), astuple(terms.allocation)):
                        assert isinstance(left, Decimal) and isinstance(right, Decimal)
                        added.append(left + right)
                    allocation = Allocation(*added)
                basis += item.pending_quantity
                terms = replace(terms, id=item.id, quantity=item.selected_quantity + terms.quantity,
                                allocation=allocation)
                version = self._finance.amend(command, self.account, terms, external,
                                               expected_version=current.financial_version)
                previous = run_query(self._db, 'select_integration_reservation_events_9', (self.account, terms.id)).fetchone()
                self._append_reservation(intent_id, terms.id, order_id, position_id, current.pricing_version,
                                         None if previous is None else previous[0], terms, version, 'human', 'amend')
            run_query(self._db, 'insert_integration_terms', (self.account, terms.id, version, _utc(self.clock()).isoformat(),
                              current.pricing_version, basis, _dump(terms)))
            run_query(self._db, 'insert_integration_authorizations', (self.account, intent_id))
            self._save_command(command, payload, version)
            return version

    def _previous_command(self, command: str, payload: str) -> object:
        row = run_query(self._db, 'select_integration_commands_2', (self.account, command)).fetchone()
        if row is not None:
            _require(row[0] == payload, 'EVENT_CONFLICT', command)
            return row[1]
        return None

    def _save_command(self, command: str, payload: str, version: object) -> None:
        run_query(self._db, 'insert_integration_commands', (self.account, command, payload, version))

    def _reservation(self, order_id: object) -> tuple[object, object, object] | None:
        row = run_query(self._db, 'select_integration_reservation_events_3', (self.account, order_id)).fetchone()
        return None if row is None else (row[0], row[1], row[2])

    def _import_snapshot(self) -> tuple[object, object, object]:
        return (
            self._ops._last_batch,
            run_query(self._db, 'select_events_2', (self.account,)).fetchone()[0],
            run_query(self._db, 'select_integration_prices_6', (self.account,)).fetchone()[0],
        )

    def preview(self, originals: Iterable[str]) -> ImportPreview:
        with self._reading():
            packed = tuple(originals)
            return ImportPreview(packed, self._import_snapshot(),
                                 self._ops.preview(packed, now=self.clock().isoformat()))

    def assets(self) -> list[dict[str, object]]:
        with self._reading():
            return self._ops.rows(now=self.clock().isoformat())

    def external_change_version(self) -> object:
        """Version observed by this connection for commits from other connections."""
        return run_query(self._db, 'pragma_data_version').fetchone()[0]

    def supervision_read(self) -> object:
        return self._reading()

    def movement_for(self, event_id: str) -> Movement:
        with self._reading():
            row = run_query(self._db, 'select_integration_fact_events_6', (self.account, event_id)).fetchone()
            journal = self._finance.view(self.account).journal.records
            movement = next((record for record in reversed(journal) if isinstance(record, Movement)
                             and row and record.economic_id == row[0]), None)
            _require(movement is not None, 'UNKNOWN_MOVEMENT', event_id)
            assert movement is not None
            return movement

    def apply(self, originals: Iterable[str], *, authorized: bool, confirmed_ids: Iterable[str] = (),
              reviewed: ImportPreview | None = None) -> Application:
        with self._transaction():
            now = self.clock()
            packed = tuple(originals)
            preview = self._ops.preview(packed, now=now.isoformat())
            if reviewed is not None:
                _require(reviewed.originals == packed and reviewed.snapshot == self._import_snapshot()
                         and reviewed.review == preview, 'OBSOLETE_PREVIEW', 'Generate a new preview.')
            result = self._ops.apply(preview, authorized=authorized, now=now.isoformat(),
                                     confirmed_ids=confirmed_ids)
            if result.applied:
                for item in result.items:
                    if item.status != 'APPLIED':
                        continue
                    assert item.message is not None
                    if item.message['type'] in {'ORDER', 'FILL', 'CLOSE_PNL'}:
                        run_query(self._db, 'savepoint_bridge_fact')
                        try:
                            self._bridge(item.message, now)
                        except TreasuryError as error:
                            run_query(self._db, 'rollback_to_bridge_fact')
                            if error.code in {'INCONSISTENT_HISTORY', 'INCONSISTENT_PROJECTION'}:
                                raise
                            self._record_link(item.message, item.message.get('position_id'), None, None,
                                              None, error.code)
                        run_query(self._db, 'release_bridge_fact')
                    elif item.message['type'] == 'CALCULATION_REQUEST':
                        self._store_calculation(item.message, now)
        return result

    def _store_calculation(self, request: dict[str, object], now: datetime) -> None:
        data = as_object(request['data'])
        plan = as_text(request['plan_id'])
        context = as_object(self._ops.export_state('context-calculo', now=now.isoformat(), plan_id=plan)['data'])
        current = as_object(as_object(as_list(context['context'])[0])['current'])
        scenario = next(as_object(item) for item in as_list(current['scenarios']) if as_object(item)['id'] == data['scenario_id'])
        profile: LocalProfile | None = None
        extra: list[str] = []
        result: dict[str, object] | None = None
        wire_inputs = dict(data)
        try:
            selected = data.get('selected')
            goal = data.get('objective')
            assert selected is None or isinstance(selected, int)
            preview = self.quote(plan, as_int(request['base_revision']), as_text(scenario['id']),
                                 selected=selected, goal=Decimal(as_text(goal)) if goal is not None else None)
            extra = list(preview.reasons)
            if preview.calculation is not None:
                assert preview.pricing_version is not None
                p = self._pricing_version(preview.pricing_version)
                financial = self._finance.view(self.account).financial
                _, tariff = self.tariff_cost(financial.session.config, p.asset, p.direction)
                chosen = tariff or p.costs
                assert chosen is not None
                profile = LocalProfile(f'snapshot-{preview.financial_version}', p.instrument, chosen,
                                       p.provision(), financial.risk.operation_capacity, financial.risk.free)
                model = p.adverse if data['calculation_mode'] == 'risk' else p.conservative
                wire_inputs.update(entry=format(model.entry, 'f'), exit=format(model.exit, 'f'),
                                   adverse_exit=format(p.adverse.exit, 'f'))
                if data['calculation_mode'] == 'capital':
                    outcome = preview.calculation
                    result = calculate(None, scenario, wire_inputs)
                    result.update(status=outcome.status, reasons=[], required=outcome.required_quantity,
                                  admissible=outcome.admissible_quantity, selected=outcome.selected_quantity,
                                  objective_status=outcome.objective_status, selection_status=outcome.selection_status,
                                  risk_quantity=outcome.risk_quantity,
                                  configurations=[profile.id, profile.instrument.id, profile.costs.id],
                                  premises_used={
                                      key: value for key, value in wire_inputs.items()
                                      if key in {'entry', 'exit', 'adverse_exit', 'objective', 'selected'}
                                  })
                    if p.provision() is not None:
                        configurations = result['configurations']
                        assert isinstance(configurations, list)
                        configurations.append(p.evidence.id)
                    _amounts(result, outcome.calculation)
                else:
                    result = calculate(profile, scenario, wire_inputs)
                configurations = result['configurations']
                assert isinstance(configurations, list)
                configurations.extend(item for item in (
                    profile.id, f'precos-{preview.pricing_version}') if item not in configurations)
        except (TreasuryError, CalculationError) as error:
            extra.append(error.code)
        if result is None:
            result = calculate(None, scenario, wire_inputs)
        reasons = result['reasons']
        assert isinstance(reasons, list)
        result['reasons'] = list(dict.fromkeys((*reasons, *extra)))
        if extra and data['calculation_mode'] in {'risk', 'capital'}:
            result['status'] = 'ADMISSIBILITY_UNDETERMINED'
        run_query(self._db, 'insert_integration_calculations', (self.account, request['id'], json.dumps(result, ensure_ascii=False)))

    def export_calculation(self, request_id: str, identifier: str) -> dict[str, object]:
        with self._reading():
            row = run_query(self._db, 'select_integration_calculations', (self.account, request_id)).fetchone()
            _require(row is not None, 'UNKNOWN_REFERENCE', request_id)
            assert row is not None
            reference = self._messages()[request_id]
            stored = json.loads(row[0])
            assert isinstance(stored, dict)
            return self._ops_session()._export(
                'CALCULATION_RESULT', identifier, self.clock().isoformat(), stored | {'request_id': request_id},
                plan_id=reference['plan_id'], base_revision=reference['base_revision'],
            )

    def _record_link(self, event: dict[str, object], position: object, commitment: object, movement: object,
                     financial_fact: object, reason: object) -> None:
        run_query(self._db, 'insert_integration_facts', (self.account, event['id'], position, commitment, movement, financial_fact, reason))
        self._append_fact_event(event['id'], position, commitment, movement, financial_fact, reason, None, None, 'human')

    def _append_reservation(self, intent: object, commitment: object, order_id: object, position_id: object,
                            price_seq: object, previous_terms: object, terms: Terms, version: object,
                            actor: str, reason: str) -> None:
        run_query(self._db, 'insert_integration_reservation_events', (self.account, intent, commitment, order_id, position_id, price_seq, previous_terms, _dump(terms),
             version, actor, reason, _utc(self.clock()).isoformat()))

    def _reservation_event(self, commitment: object) -> tuple[object, ...] | None:
        row = run_query(self._db, 'select_integration_reservation_events_4', (self.account, commitment)).fetchone()
        return None if row is None else tuple(row)

    def _append_fact_event(self, identifier: object, position: object, commitment: object, movement: object,
                           financial_fact: object, reason: object, previous_resolved_by: object,
                           resolved_by: object, actor: str) -> None:
        run_query(self._db, 'insert_integration_fact_events', (self.account, identifier, position, commitment, movement, financial_fact, reason,
             previous_resolved_by, resolved_by, actor, _utc(self.clock()).isoformat()))

    def _fact_event(self, identifier: object) -> tuple[object, ...] | None:
        row = run_query(self._db, 'select_integration_fact_events_3', (self.account, identifier)).fetchone()
        return None if row is None else tuple(row)

    def _bridge(self, event: dict[str, object], now: datetime) -> None:
        kind, data = event['type'], as_object(event['data'])
        if kind == 'CLOSE_PNL' and 'corrects' in event:
            self._correct_report(event, now)
            return
        if kind == 'FILL' and 'corrects' in event:
            self._correct_reduction(event, now)
            return
        if kind == 'ORDER' and data['action'] == 'register':
            self._order(event)
            return
        messages = self._messages()
        order = next((item for item in messages.values() if item['type'] == 'ORDER'
                      and as_object(item['data'])['action'] == 'register' and 'corrects' not in item
                      and item['order_id'] == event.get('order_id')), None) if 'order_id' in event else None
        binding = self._reservation(event.get('order_id'))
        if kind == 'ORDER':
            if binding and data['action'] in ('request_cancel', 'cancel'):
                supersedes = None
                if 'corrects' in event:
                    original = run_query(self._db, 'select_integration_fact_events_8', (self.account, event['corrects'])).fetchone()
                    _require(original is not None and original[0] == binding[0] and original[1] is not None,
                             'ORDER_PENDING_RECONCILIATION', as_text(event['id']))
                    assert original is not None
                    supersedes = original[1]
                    assert supersedes is None or isinstance(supersedes, str)
                fact_kind = FactKind.CANCEL if data['action'] == 'cancel' else FactKind.REQUEST_CANCEL
                fact = Fact('op-' + as_text(event['id']), as_text(binding[0]), fact_kind, _time(data['timestamp'], '$.timestamp'),
                            supersedes=supersedes, discovered_at=now)
                self._finance.record_fact(self.account, fact)
                self._record_link(event, None, binding[0], None, fact.id, None)
            elif binding and binding[1] is not None and data['action'] == 'amend' and 'corrects' not in event and order:
                terms = _terms(_read_wire(json.loads(as_text(binding[2]))))
                price = self._pricing_version(as_int(binding[1]))
                order_data = as_object(order['data'])
                limit = Decimal(as_text(data.get('limit_price', order_data['limit_price'])))
                valid = (data.get('quantity', terms.quantity) == terms.quantity
                         and (limit <= price.adverse.entry if price.direction == 1 else limit >= price.adverse.entry))
                self._record_link(event, None, binding[0], None, None, None if valid else 'ORDER_PENDING_RECONCILIATION')
            else:
                self._record_link(event, None, binding[0] if binding else None, None, None,
                                  'ORDER_PENDING_RECONCILIATION')
            return
        self._execution(event, order, binding, messages, now)

    def _correct_reduction(self, event: dict[str, object], now: datetime) -> None:
        data = as_object(event['data'])
        row = run_query(self._db, 'select_integration_fact_events_4', (self.account, event['corrects'])).fetchone()
        _require(row is not None and row[1] is not None, 'FACT_PENDING_RECONCILIATION', as_text(event['id']))
        assert row is not None
        position, movement_id = row
        journal = self._finance.view(self.account).journal.records
        movement = next((item for item in reversed(journal) if isinstance(item, Movement)
                         and item.economic_id == movement_id), None)
        prior = as_object(self._messages()[as_text(event['corrects'])]['data'])
        _require(movement is not None and movement.kind is MovementKind.REDUCTION
                 and movement.quantity == data['quantity']
                 and _utc(_time(data['timestamp'], '$.timestamp')) == _utc(_time(prior['timestamp'], '$.timestamp')),
                 'CORRECTED_FILL_PENDING_RECONCILIATION', as_text(event['id']))
        assert movement is not None
        raw_price = data['price']
        reversal = Reversal('storno-op-' + as_text(event['id']), movement.id, movement.key,
                            Stamp(now, movement.stamp.competence, now, now, now), 'corrected-fill')
        corrected = replace(movement, id='op-' + as_text(event['id']), supersedes=None,
                            stamp=replace(movement.stamp, discovered_at=now, reconciled_at=None, applied_at=now),
                            price=Decimal(as_text(raw_price)) if raw_price is not None else None, costs_complete=False)
        self._finance.reconcile('diario-' + as_text(event['id']), self.account, reversal, corrected)
        self._record_link(event, position, None, movement_id, None, 'RECONCILIATION_PENDING')

    def _correct_report(self, event: dict[str, object], now: datetime) -> None:
        data = as_object(event['data'])
        original = run_query(self._db, 'select_integration_fact_events_4', (self.account, event['corrects'])).fetchone()
        _require(original is not None and original[1] is not None, 'FACT_PENDING_RECONCILIATION', as_text(event['id']))
        assert original is not None
        position, movement_id = original
        journal = self._finance.view(self.account).journal.records
        report = next((row for row in reversed(journal) if isinstance(row, Report)
                       and row.reduction_id == movement_id), None)
        _require(report is not None and data['quantity'] == report.quantity,
                 'QUANTITY_CORRECTION_PENDING_RECONCILIATION', as_text(event['id']))
        assert report is not None
        prior = as_object(self._messages()[as_text(event['corrects'])]['data'])
        _require(data.get('fill_id') == prior.get('fill_id') and data['timestamp'] == prior['timestamp'],
                 'CORRECTION_LINK_MISMATCH', as_text(event['id']))
        reversal = Reversal('storno-relato-' + as_text(event['id']), report.id, report.key,
                            Stamp(now, report.stamp.competence, now, now, now), 'corrected-report')
        record = replace(report, id='relato-' + as_text(event['id']), supersedes=None,
                         stamp=replace(report.stamp, discovered_at=now, reconciled_at=None, applied_at=now),
                         amount=Decimal(as_text(data['pnl'])), base=ResultBase(data['base']), source=as_text(event['origin']))
        self._finance.reconcile('diario-' + as_text(event['id']), self.account, reversal, record)
        self._record_link(event, position, None, movement_id, None, 'RECONCILIATION_PENDING')

    def _order(self, event: dict[str, object]) -> None:
        data = as_object(event['data'])
        row = run_query(self._db, 'select_integration_reservation_events_5', (self.account, data.get('intent_id'))).fetchone()
        commitment = None
        reason = None
        if data['position_effect'] != 'reduce':
            if row is None or row[1] is not None or 'corrects' in event:
                reason = 'ORDER_WITHOUT_LINKED_RESERVATION'
            else:
                terms = _terms(_read_wire(json.loads(row[2])))
                intended = as_object(self._messages()[as_text(data['intent_id'])]['data'])
                if ((row[3] is not None and (data['position_id'] != row[3] or data['position_effect'] != 'increase')) or
                        (data['asset'], data['operation_id'], data['quantity'], data['side'], Decimal(as_text(data['limit_price']))) !=
                        (terms.asset, terms.operation_id, terms.quantity, intended['side'],
                         Decimal(as_text(intended['limit_price'])))):
                    reason = 'ORDER_RESERVATION_MISMATCH'
                else:
                    commitment = row[0]
                    previous = self._reservation_event(commitment)
                    assert previous is not None
                    self._append_reservation(
                        previous[0], commitment, event['order_id'], data['position_id'], previous[4],
                        previous[5], _terms(_read_wire(json.loads(as_text(previous[5])))), previous[6], 'human', 'bind_order',
                    )
        self._record_link(event, data['position_id'], commitment, None, None, reason)

    def _execution(self, event: dict[str, object], order: dict[str, object] | None,
                   binding: tuple[object, object, object] | None, messages: dict[str, dict[str, object]],
                   now: datetime) -> None:
        kind, data = event['type'], as_object(event['data'])
        position = as_object(order['data'])['position_id'] if order else event.get('position_id')
        known_order = order or next((item for item in messages.values()
                                    if item['type'] == 'ORDER' and as_object(item['data'])['action'] == 'register'
                                    and as_object(item['data'])['position_id'] == position
                                    and as_object(item['data'])['position_effect'] != 'reduce'), None)
        if known_order is None or 'corrects' in event:
            self._record_link(event, position, None, None, None, 'FACT_PENDING_RECONCILIATION')
            return
        opening = kind == 'FILL' and order is not None and as_object(order['data'])['position_effect'] != 'reduce'
        scope = as_object(known_order['data'])
        operation = as_text(scope['operation_id'])
        side = 1 if scope['side'] == 'buy' else -1
        if not opening and order:
            side = -side
        key = PositionKey(self.account, as_text(position), operation, side)
        at = _time(data['timestamp'], '$.timestamp')
        canonical = self._finance.view(self.account).financial.session.config.account_timezone
        stamp = Stamp(at, at.astimezone(canonical).date(), now, None, now)
        record_id = 'op-' + as_text(event['id'])
        financial_fact = None
        quantity = as_int(data['quantity'])
        if opening:
            actual = None
            transferred = None
            price: Decimal | None = None
            if data['price'] is not None:
                price = Decimal(as_text(data['price']))
                actual = _safe_allocation(None, None, price * quantity)
            if binding and binding[1] is not None and data['price'] is not None:
                assert price is not None
                proof = run_query(self._db, 'select_integration_terms', (self.account, binding[0], _utc(at).isoformat())).fetchone()
                if proof:
                    p = self._pricing_version(proof[0])
                    terms = _terms(_read_wire(json.loads(proof[2])))
                    verified = price <= p.adverse.entry if side == 1 else price >= p.adverse.entry
                    if verified and quantity <= proof[1]:
                        transferred = _portion(terms.allocation, quantity, proof[1])
                        if transferred is not None:
                            actual = _safe_allocation(transferred.risk, transferred.margin, price * quantity)
            fact = Fact(record_id, as_text(binding[0]) if binding else record_id, FactKind.FILL, at, quantity,
                        transferred, actual, competence=stamp.competence, discovered_at=now)
            if binding:
                self._finance.record_fact(self.account, fact)
            else:
                assert order is not None
                self._finance.record_external(self.account, fact.commitment_id, as_text(scope['asset']), operation, fact)
                external_terms = Terms(record_id, as_text(scope['asset']), operation,
                                       quantity, Allocation(ZERO, ZERO, ZERO))
                run_query(self._db, 'insert_integration_reservations_2', (self.account, record_id, record_id, order['order_id'], position,
                     None, _dump(external_terms), self._finance.view(self.account).version))
                self._append_reservation(record_id, record_id, order['order_id'], position, None, None,
                                         external_terms, self._finance.view(self.account).version,
                                         'human', 'external')
            financial_fact = fact.id
        movement: str | None = record_id
        records: list[Movement | Report] = []
        if kind == 'CLOSE_PNL' and 'fill_id' in data:
            source = next((item for item in messages.values() if item['type'] == 'FILL'
                           and as_object(item['data'])['fill_id'] == data['fill_id'] and 'corrects' not in item), None)
            movement = 'op-' + as_text(source['id']) if source else None
            if movement:
                prior = next((item for item in self._finance.view(self.account).journal.records
                              if isinstance(item, Movement) and item.economic_id == movement), None)
                if prior:
                    key = prior.key
                    stamp = replace(stamp, competence=prior.stamp.competence)
        else:
            raw_price = data.get('price')
            assert movement is not None
            records.append(Movement(record_id, movement, key, stamp,
                                    MovementKind.ENTRY if opening else MovementKind.REDUCTION,
                                    quantity, Decimal(as_text(raw_price)) if raw_price is not None else None, False))
        if kind == 'CLOSE_PNL':
            journal = self._finance.view(self.account).journal.records
            if movement is not None and any(isinstance(row, Report) and row.reduction_id == movement for row in journal):
                self._record_link(event, position, None, movement, None, 'DUPLICATE_REPORT_PENDING_RECONCILIATION')
                return
            records.append(Report('relato-' + as_text(event['id']), movement, key, stamp, quantity,
                                  Decimal(as_text(data['pnl'])), ResultBase(data['base']), as_text(event['origin'])))
        self._finance.reconcile('diario-' + as_text(event['id']), self.account, *records)
        self._record_link(event, position, binding[0] if binding else (financial_fact if opening else None),
                          movement, financial_fact, 'RECONCILIATION_PENDING')

    def settle(self, command: str, event_id: str, *, costs_complete: bool, confirmed: bool,
               charges: tuple[Charge, ...] = (), report_id: str | None = None,
               eligible: bool | None = None, allocations: tuple[tuple[str, int], ...] | None = None) -> object:
        """Conciliate a recorded movement. Quantities may be attributed, never cash amounts."""
        _require(confirmed is True, 'AUTHORIZATION_REQUIRED', event_id)
        _require(type(costs_complete) is bool and type(charges) is tuple
                 and (allocations is None or type(allocations) is tuple), 'INVALID_INPUT', event_id)
        payload = _dump(('conciliar', event_id, costs_complete, charges, report_id, eligible, allocations))
        with self._transaction():
            existing = self._previous_command(command, payload)
            if existing is not None:
                return existing
            current = self._finance.view(self.account)
            row = run_query(self._db, 'select_integration_fact_events_4', (self.account, event_id)).fetchone()
            _require(row is not None and row[1] is not None, 'FACT_WITHOUT_RECONCILABLE_LINK', event_id)
            assert row is not None
            position, movement_id = row
            journal = current.journal.records
            movement = next((record for record in reversed(journal)
                             if isinstance(record, Movement) and record.economic_id == movement_id), None)
            _require(movement is not None, 'UNKNOWN_MOVEMENT', event_id)
            assert movement is not None
            now = self.clock()

            def approved(stamp: Stamp) -> Stamp:
                return replace(stamp, reconciled_at=now, applied_at=now)

            movement_needs_update = (
                movement.stamp.reconciled_at is None
                or movement.costs_complete != costs_complete
                or movement.eligible != eligible
                or bool(charges)
            )
            if movement_needs_update:
                corrected = replace(
                    movement, id='movimento-' + command,
                    supersedes=movement.id if movement.stamp.reconciled_at is None else None,
                    stamp=approved(movement.stamp), costs_complete=costs_complete, eligible=eligible,
                )
                records: list[JournalRecord] = []
                if movement.stamp.reconciled_at is not None:
                    records.append(Reversal(
                        'storno-movimento-' + command, movement.id, movement.key,
                        approved(movement.stamp), 'reconciliation-update',
                    ))
                records.append(corrected)
            else:
                corrected = movement
                records = []
            for cost in charges:
                _require(isinstance(cost, Charge) and cost.key == movement.key
                         and cost.movement_id == movement_id, 'COST_OUTSIDE_MOVEMENT', event_id)
                records.append(cost)
            if report_id is not None:
                reported = next((record for record in reversed(journal)
                                 if isinstance(record, Report) and record.reduction_id == movement_id), None)
                original = next((record for record in journal if isinstance(record, Report)
                                 and record.id == 'relato-' + report_id), None)
                _require(original is not None and reported is not None and original.reduction_id == movement_id,
                         'REPORT_OUTSIDE_MOVEMENT', report_id)
                assert reported is not None
                records.append(replace(reported, id='relato-' + command,
                                       stamp=approved(reported.stamp), supersedes=reported.id))
            _require(bool(records), 'NO_RECONCILIATION_CHANGES', event_id)
            version = self._finance.reconcile('conciliacao-' + command, self.account, *records)
            after = self._finance.view(self.account)
            ready = corrected.id not in after.reconciliation.pending
            if movement.kind is MovementKind.REDUCTION:
                result = next(item for item in after.reconciliation.outcomes if item.economic_id == movement_id)
                ready = result.reconciled_net is not None and self._release(
                    as_text(movement_id), position, result.applied_quantity, allocations, now, command,
                )
                version = self._finance.view(self.account).version
            if ready:
                pending_facts = run_query(self._db, 'select_integration_fact_events_7', (self.account, movement_id)).fetchall()
                for fact_id, previous in pending_facts:
                    self._append_fact_event(fact_id, None, None, movement_id, None, 'RECONCILIATION_PENDING',
                                            previous, command, 'reconciliation')
            else:
                fact_row = self._fact_event(event_id)
                assert fact_row is not None
                self._append_fact_event(event_id, fact_row[1], fact_row[2], fact_row[3], fact_row[4], fact_row[5],
                                        fact_row[6], None, 'reconciliation')
            self._save_command(command, payload, version)
            return version

    def _release(self, movement: str, position: object, quantity: int,
                 allocations: tuple[tuple[str, int], ...] | None, now: datetime, command: str) -> bool:
        rows = run_query(self._db, 'select_integration_releases', (self.account, movement)).fetchall()
        if rows:
            return sum(as_int(row[0]) for row in rows) == quantity
        identifiers = {row[0] for row in run_query(self._db, 'select_integration_reservation_events_6', (self.account, position))}
        items = {item.id: item for item in self._finance.view(self.account).commitments
                 if item.id in identifiers and item.open_quantity > 0}
        chosen = allocations
        if chosen is None:
            if len(items) == 1:
                chosen = ((next(iter(items)), quantity),)
            elif sum(item.open_quantity for item in items.values()) == quantity:
                chosen = tuple((item.id, item.open_quantity) for item in items.values())
            else:
                return False
        _require(len({key for key, _ in chosen}) == len(chosen)
                 and sum(qty for _, qty in chosen) == quantity
                 and all(key in items and type(qty) is int and 0 < qty <= items[key].open_quantity
                         for key, qty in chosen), 'INVALID_REDUCTION_ALLOCATION', movement)
        releases = [(identifier, qty, _portion(items[identifier].opened, qty, items[identifier].open_quantity))
                    for identifier, qty in chosen]
        if any(qty != items[identifier].open_quantity and (
            part is None or any(value is None for value in (part.risk, part.margin, part.exposure))
        ) for identifier, qty, part in releases):
            return False
        for index, (identifier, qty, part) in enumerate(releases):
            fact = Fact(f'liberacao-{command}-{index}', identifier, FactKind.EXIT, now, quantity=qty, actual=part)
            self._finance.record_fact(self.account, fact)
            run_query(self._db, 'insert_integration_releases', (self.account, movement, identifier, qty, fact.id))
        return True

    def summary(self) -> Summary:
        with self._reading():
            return self._summary()

    def calculation_request_ids(self) -> tuple[object, ...]:
        with self._reading():
            return tuple(row[0] for row in run_query(self._db, 'select_integration_calculations_2', (self.account,)))

    def export_state(self, identifier: str, **filters: object) -> dict[str, object]:
        with self._reading():
            packet = self._ops.export_state(identifier, now=self.clock().isoformat(), **filters)
            projection = self._ops_session().operational_projection()
            payload = as_object(packet['data'])
            operational = as_object(payload['operational'])
            events = as_list(operational['events'])
            if not events or not projection.openings:
                return packet
            try:
                financial = self._finance.view(self.account).financial
            except TreasuryError as error:
                if error.code == 'UNKNOWN_SESSION':
                    return packet
                raise
            assert financial.session.config.account_timezone is not None
            _, violations = self._position_quota(projection, financial.session.config.account_timezone)
            for raw_item in events:
                item = as_object(raw_item)
                message = as_object(item['message'])
                if message['id'] in violations:
                    pending = item['pending']
                    assert isinstance(pending, list)
                    pending.append('DAILY_POSITION_LIMIT')
            return packet

    def _summary(self) -> Summary:
        view = self._finance.view(self.account)
        now = self.clock()
        operational = self.export_state('consulta-local', detailed=True)['data']
        assert isinstance(operational, dict)
        month = view.financial.session.config.operational_day.replace(day=1)
        provision = view.provision(month) if any(policy.month == month for policy in view.policies) else None
        today = view.financial.session.config.operational_day
        recognized = [row for row in view.reconciliation.outcomes
                      if row.competence == today and row.reconciled_net is not None]
        material = self._pending()
        with localcontext(CONTEXT):
            if material or any(row.gross is None for row in recognized):
                gross: Decimal | None = None
            else:
                gross_total = ZERO
                for row in recognized:
                    assert row.gross is not None
                    gross_total += row.gross
                gross = gross_total
            if material:
                net: Decimal | None = None
            else:
                net_total = ZERO
                for row in recognized:
                    assert row.reconciled_net is not None
                    net_total += row.reconciled_net
                net = net_total
        target = next((day for day in provision.days if day.competence == today), None) if provision and not material else None
        expired: list[str] = []
        for asset, direction in run_query(self._db, 'select_integration_prices_2', (self.account,)):
            found = self._pricing(asset, direction)
            assert found is not None
            if found[1].evidence.status_at(now) is not Verification.VALID:
                expired.append(asset)
        payload = as_object(operational)
        return Summary(view, tuple(as_object(plan) for plan in as_list(payload['plans'])),
                       as_object(payload['operational']), material,
                       provision, tuple(sorted(set(expired))), gross, net, target)


def _portion(allocation: Allocation, quantity: int, total: int) -> Allocation | None:
    with localcontext(CONTEXT):
        return _safe_allocation(*(None if value is None else value * quantity / total
                                  for value in (allocation.risk, allocation.margin, allocation.exposure)))


def _safe_allocation(*amounts: Decimal | None) -> Allocation | None:
    try:
        return Allocation(*amounts)
    except TreasuryError as error:
        if error.code != 'OUTSIDE_CALCULABLE_DOMAIN':
            raise
        return None
