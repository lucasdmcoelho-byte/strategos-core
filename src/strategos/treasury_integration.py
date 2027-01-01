"""Trusted local bridge between operational facts and the central treasury."""

from contextlib import contextmanager
from dataclasses import astuple, dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal, ROUND_CEILING, ROUND_DOWN, localcontext
import json
from pathlib import Path
import sqlite3

from . import CONTEXT, CalculationError, Config, Costs, ProjectedProvision, Scenario, _decimal, _price, by_capital, by_quantity
from .calculation_transfer import LocalProfile, _amounts, calculate
from .communication import _time
from .geometry_protocol import VERSION as GEOMETRY_VERSION, decode_geometry, geometry, validate_geometry_state
from .operations import Operations
from .reconciliation import Charge, Movement, MovementKind, PositionKey, Report, ResultBase, Stamp
from .treasury import Allocation, Evidence, TreasuryError, Verification, ZERO, _instant, _label, _money, _require, _utc
from .treasury_store import (
    ExternalLimit, Fact, FactKind, FinancialStore, Terms, _create_financial_tables, _dump, _read_wire,
)


@dataclass(frozen=True)
class PriceCase:
    entry: Decimal
    exit: Decimal


@dataclass(frozen=True)
class Pricing:
    account: str
    asset: str
    direction: int
    evidence: Evidence
    instrument: Config
    costs: Costs | None
    ideal: PriceCase
    conservative: PriceCase
    adverse: PriceCase
    margin_per_share: Decimal
    external_quantity: int
    liquidity: int
    provision_rate: Decimal | None

    def __post_init__(self):
        for case in (self.ideal, self.conservative, self.adverse):
            if self.costs is None:
                _price(case.entry, self.instrument)
                _price(case.exit, self.instrument)
            else:
                Scenario('validacao', self.instrument, self.costs, self.direction, case.entry, case.exit)
        _money(self.margin_per_share, 'margin_per_share')
        _require(self.margin_per_share > ZERO, 'INVALID_MARGIN', self.asset)
        for number in (self.external_quantity, self.liquidity):
            _require(type(number) is int and 0 <= number <= 10**12, 'INVALID_LIMIT', self.asset)
        if self.provision_rate is not None:
            ProjectedProvision(self.evidence.id, self.provision_rate)

    def wire(self):
        return _dump((self.account, self.asset, self.direction, self.evidence, astuple(self.instrument),
                      None if self.costs is None else astuple(self.costs),
                      astuple(self.ideal), astuple(self.conservative), astuple(self.adverse),
                      self.margin_per_share, self.external_quantity, self.liquidity, self.provision_rate))

    def provision(self):
        if self.provision_rate is None:
            return None
        return ProjectedProvision(self.evidence.id, self.provision_rate)

    @classmethod
    def from_wire(cls, text):
        account, asset, direction, proof, instrument, costs, ideal, conservative, adverse, *remaining = _read_wire(
            json.loads(text)
        )
        return cls(account, asset, direction, proof, Config(*instrument), None if costs is None else Costs(*costs),
                   PriceCase(*ideal), PriceCase(*conservative), PriceCase(*adverse), *remaining)


@dataclass(frozen=True)
class Quote:
    plan: str
    revision: int
    scenario: str
    selected: int | None
    goal: Decimal | None
    operation: str | None
    financial_version: int
    pricing_version: int | None
    calculation: object
    allocation: Allocation | None
    scenarios: tuple
    reasons: tuple[str, ...]
    cost_basis: str = 'LOCAL_PREMISES'
    cost_id: str | None = None
    projected_capacity: int | None = None


@dataclass(frozen=True)
class Summary:
    financial: object
    plans: tuple
    operations: dict
    pending: tuple[str, ...]
    provision: object
    expired_pricing: tuple[str, ...]
    gross: Decimal | None
    net: Decimal | None
    target_today: object


@dataclass(frozen=True)
class ImportPreview:
    originals: tuple[str, ...]
    snapshot: tuple
    review: object


@dataclass(frozen=True)
class OpeningPreview:
    config: object
    equity: object
    base_version: int
    financial: object
    tariff_profile: str | None = None


def _geometry_text(value):
    return None if value is None else format(value, 'f')


@dataclass(frozen=True)
class GeometryPreview:
    raw: str
    message: dict
    status: str
    previous: str | None


@dataclass(frozen=True)
class GeometryReference:
    id: str
    reference: Decimal | None
    target: Decimal | None
    source: str
    observed_at: datetime
    recorded_at: datetime
    valid_until: datetime

    def valid_at(self, instant):
        return self.recorded_at <= instant < self.valid_until


class _BoundOperations(Operations):
    def _check_binding(self):
        pass  # The parent integration checks the account binding under the writer lock.

    @contextmanager
    def _writing(self):
        _require(self._db.in_transaction, 'INTEGRATED_TRANSACTION_REQUIRED', self.session_id)
        yield


class IntegratedTreasury:
    """One SQLite authority at the canonical path of a local installation."""

    def __init__(self, installation, account, session, *, clock=None):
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

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._ops.close()

    @contextmanager
    def _transaction(self):
        orig = self._ops._session, self._ops._last_batch
        try:
            with self._db, localcontext(CONTEXT):
                self._db.execute('BEGIN IMMEDIATE')
                self._refresh()
                yield
        except BaseException:
            self._ops._session, self._ops._last_batch = orig
            raise

    def _refresh(self):
        current = self._db.execute('SELECT COALESCE(MAX(id),0) FROM batches WHERE session=?',
                                   (self.session,)).fetchone()[0]
        if current != self._ops._last_batch:
            session = self._ops._make_session(None)
            session._register_evidence_ids(self._ops._evidence_ids())
            self._ops._session = session
            self._ops._last_batch = self._ops._replay()

    @contextmanager
    def _reading(self):
        if self._db.in_transaction:
            yield
        else:
            with self._db:
                self._db.execute('BEGIN')
                self._refresh()
                yield

    def _install(self):
        if self._db.execute("SELECT 1 FROM sqlite_schema WHERE name='integration_meta'").fetchone() is None:
            _create_financial_tables(self._db)
            statements = (
                'CREATE TABLE integration_meta (version INTEGER NOT NULL)',
                'INSERT INTO integration_meta VALUES (1)',
                'CREATE TABLE integration_accounts (account TEXT PRIMARY KEY, session TEXT NOT NULL UNIQUE REFERENCES sessions(id))',
                '''CREATE TABLE integration_prices (
                    seq INTEGER PRIMARY KEY, account TEXT NOT NULL REFERENCES integration_accounts(account),
                    asset TEXT NOT NULL, direction INTEGER NOT NULL, id TEXT NOT NULL, revision TEXT NOT NULL,
                    body TEXT NOT NULL, UNIQUE(account,id,revision)
                )''',
                '''CREATE TABLE integration_reservations (
                    account TEXT NOT NULL REFERENCES integration_accounts(account), intent TEXT NOT NULL,
                    commitment TEXT NOT NULL, order_id TEXT, position_id TEXT, price_seq INTEGER
                      REFERENCES integration_prices(seq), terms TEXT NOT NULL, financial_version INTEGER NOT NULL,
                    PRIMARY KEY(account,intent), UNIQUE(account,commitment), UNIQUE(account,order_id)
                )''',
                '''CREATE TABLE integration_facts (
                    account TEXT NOT NULL REFERENCES integration_accounts(account), id TEXT NOT NULL,
                    position_id TEXT, commitment TEXT, movement TEXT, financial_fact TEXT,
                    reason TEXT, resolved_by TEXT, PRIMARY KEY(account,id)
                )''',
                '''CREATE TABLE integration_terms (
                    account TEXT NOT NULL, commitment TEXT NOT NULL, version INTEGER NOT NULL,
                    authorized_at TEXT NOT NULL, price_seq INTEGER NOT NULL REFERENCES integration_prices(seq),
                    basis INTEGER NOT NULL, terms TEXT NOT NULL,
                    PRIMARY KEY(account,commitment,version),
                    FOREIGN KEY(account,commitment) REFERENCES integration_reservations(account,commitment)
                )''',
                '''CREATE TABLE integration_commands (
                    account TEXT NOT NULL REFERENCES integration_accounts(account), command TEXT NOT NULL,
                    body TEXT NOT NULL, version INTEGER NOT NULL, PRIMARY KEY(account,command)
                )''',
                '''CREATE TABLE integration_authorizations (
                    account TEXT NOT NULL REFERENCES integration_accounts(account), intent TEXT NOT NULL,
                    PRIMARY KEY(account,intent)
                )''',
                '''CREATE TABLE integration_releases (
                    account TEXT NOT NULL REFERENCES integration_accounts(account), movement TEXT NOT NULL,
                    commitment TEXT NOT NULL, quantity INTEGER NOT NULL, financial_fact TEXT NOT NULL,
                    PRIMARY KEY(account,movement,commitment)
                )''',
                '''CREATE TABLE integration_calculations (
                    account TEXT NOT NULL REFERENCES integration_accounts(account), request TEXT NOT NULL,
                    body TEXT NOT NULL, PRIMARY KEY(account,request)
                )''',
            )
            for statement in statements:
                self._db.execute(statement)
        versions = self._db.execute('SELECT version FROM integration_meta').fetchall()
        if versions == [(1,)]:
            self._db.execute('''CREATE TABLE integration_geometry (
                seq INTEGER PRIMARY KEY, account TEXT NOT NULL REFERENCES integration_accounts(account),
                session TEXT NOT NULL REFERENCES sessions(id), id TEXT NOT NULL, asset TEXT NOT NULL,
                plan TEXT NOT NULL, revision INTEGER NOT NULL, scenario TEXT NOT NULL,
                reference TEXT, target TEXT, source TEXT NOT NULL, observed TEXT NOT NULL,
                recorded TEXT NOT NULL, expires TEXT NOT NULL, UNIQUE(account,session,id)
            )''')
            self._db.execute('CREATE INDEX geometry_scope ON integration_geometry'
                             '(account,session,asset,plan,revision,scenario,seq)')
            self._db.execute('UPDATE integration_meta SET version=2')
            versions = [(2,)]
        if versions == [(2,)]:
            self._db.execute('''CREATE TABLE integration_geometry_wire (
                account TEXT NOT NULL, session TEXT NOT NULL, id TEXT NOT NULL, raw TEXT NOT NULL,
                PRIMARY KEY(account,session,id),
                FOREIGN KEY(account,session,id) REFERENCES integration_geometry(account,session,id)
            )''')
            self._db.execute('UPDATE integration_meta SET version=3')
            versions = [(3,)]
        if versions == [(3,)]:
            from .battle_trail import install

            install(self._db)
            self._db.execute('UPDATE integration_meta SET version=4')
            versions = [(4,)]
        if versions == [(4,)]:
            self._db.execute('''CREATE TABLE IF NOT EXISTS integration_tariff_profiles (
                account TEXT NOT NULL REFERENCES integration_accounts(account),
                financial_session TEXT NOT NULL, profile TEXT NOT NULL,
                PRIMARY KEY(account, financial_session)
            )''')
            self._db.execute('UPDATE integration_meta SET version=5')
            versions = [(5,)]
        if versions == [(5,)]:
            self._db.execute('''CREATE TABLE IF NOT EXISTS integration_account_tariffs (
                account TEXT NOT NULL REFERENCES integration_accounts(account),
                profile TEXT NOT NULL, asset TEXT NOT NULL, direction INTEGER NOT NULL,
                evidence TEXT NOT NULL, body TEXT NOT NULL, UNIQUE(account, evidence)
            )''')
            self._db.execute('UPDATE integration_meta SET version=6')
            versions = [(6,)]
        if versions == [(6,)]:
            self._db.execute('''CREATE TABLE IF NOT EXISTS integration_reservation_events (
                seq INTEGER PRIMARY KEY, account TEXT NOT NULL, intent TEXT NOT NULL,
                commitment TEXT NOT NULL, order_id TEXT, position_id TEXT, price_seq INTEGER,
                previous_terms TEXT, terms TEXT NOT NULL, financial_version INTEGER NOT NULL,
                actor TEXT NOT NULL, reason TEXT NOT NULL, applied_at TEXT NOT NULL
            )''')
            self._db.execute('''CREATE TABLE IF NOT EXISTS integration_fact_events (
                seq INTEGER PRIMARY KEY, account TEXT NOT NULL, id TEXT NOT NULL,
                position_id TEXT, commitment TEXT, movement TEXT, financial_fact TEXT,
                reason TEXT, previous_resolved_by TEXT, resolved_by TEXT,
                actor TEXT NOT NULL, applied_at TEXT NOT NULL
            )''')
            self._db.execute('UPDATE integration_meta SET version=7')
            versions = [(7,)]
        _require(versions == [(7,)],
                 'INCOMPATIBLE_INTEGRATED_VERSION', str(self.path))
        binding = self._db.execute('SELECT account,session FROM integration_accounts WHERE account=? OR session=?',
                                   (self.account, self.session)).fetchall()
        _require(not binding or binding == [(self.account, self.session)],
                 'DUPLICATE_FINANCIAL_AUTHORITY', self.account)
        if not binding:
            _require(not self._ops.applied_records(), 'OPERATIONAL_MIGRATION_REQUIRED', self.session)
            self._db.execute('INSERT INTO integration_accounts VALUES (?,?)', (self.account, self.session))

    def battle_trail(self, session=None, **filters):
        from .battle_trail import query

        with self._reading():
            return query(self._db, session or self.session, **filters)

    def battle_sessions(self):
        with self._reading():
            return tuple(row[0] for row in self._db.execute(
                'SELECT session FROM integration_accounts ORDER BY session'))

    def disputed_price_ids(self):
        with self._reading():
            return {ref for raw, in self._db.execute(
                "SELECT body FROM battle_notes WHERE session=? AND json_extract(body,'$.nature')='Disputed price'",
                (self.session,)) for ref in json.loads(raw).get('references', ())}

    def price_disputed(self, row, disputes=None):
        links = self.disputed_price_ids() if disputes is None else disputes
        return any(ref.startswith(f"operacional:{row.get('message_id')}/") for ref in links)

    def add_battle_note(self, identifier, nature, text, **details):
        from .battle_trail import append_note

        with self._transaction():
            return append_note(self._db, self.session, identifier, self.clock().isoformat(),
                               nature, text, **details)

    def open_session(self, command, config):
        _require(config.account_id == self.account, 'ACCOUNT_MISMATCH', config.account_id)
        with self._transaction():
            return self._finance.open_session(command, config)

    def preview_opening(self, config, equity, *, tariff_profile=None):
        with self._reading():
            return self._preview_opening(config, equity, tariff_profile)

    def _preview_opening(self, config, equity, tariff_profile=None):
        from .tariff_profile import PROFILE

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

    def confirm_opening(self, preview, *, authorized):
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
                self._db.execute('INSERT INTO integration_tariff_profiles VALUES (?,?,?)',
                                 (self.account, preview.config.id, preview.tariff_profile))
            return self._finance.observe('patrimonio-' + preview.config.id, self.account, equity=preview.equity)

    def tariff_profile(self, financial_session):
        with self._reading():
            row = self._db.execute(
                'SELECT profile FROM integration_tariff_profiles WHERE account=? AND financial_session=?',
                (self.account, financial_session),
            ).fetchone()
            return row[0] if row else None

    def active_tariff_profile(self):
        with self._reading():
            sessions = self._finance._read(self.account)[0].book.sessions
            return self.tariff_profile(sessions[-1].config.id) if sessions else None

    def estimate_tariff(self, financial_session, day, allocations, **inputs):
        from .tariff_profile import PROFILE, estimate

        _require(self.tariff_profile(financial_session) == PROFILE.id,
                 'TARIFF_PROFILE_UNAVAILABLE', financial_session)
        return estimate(day, allocations, **inputs)

    def publish_account_tariff(self, terms, *, authorized=False):
        from .tariff_profile import AccountTariff, PROFILE

        _require(authorized is True, 'AUTHORIZATION_REQUIRED', 'tariff registration')
        _require(type(terms) is AccountTariff, 'INVALID_INPUT', 'tariff registration')
        proof = terms.evidence
        terms.costing()
        body = _dump((proof, terms.asset, terms.direction, terms.product, terms.month, terms.adtv,
                      terms.brokerage_cycle, terms.brokerage_taxes_cycle, terms.exceptional_cycle))
        with self._transaction():
            _require(proof.recorded_at <= self.clock(), 'INVALID_TIMESTAMP', proof.id)
            old = self._db.execute('SELECT body FROM integration_account_tariffs WHERE account=? AND evidence=?',
                                   (self.account, proof.id)).fetchone()
            if old:
                _require(old[0] == body, 'EVIDENCE_MISMATCH', proof.id)
                return
            prior = self._db.execute(
                'SELECT body FROM integration_account_tariffs WHERE account=? AND profile=? AND asset=? '
                'AND direction=? ORDER BY rowid DESC LIMIT 1',
                (self.account, PROFILE.id, terms.asset, terms.direction),
            ).fetchone()
            if prior:
                previous = AccountTariff(*_read_wire(json.loads(prior[0])))
                _require(terms.month >= previous.month and proof.observed_at >= previous.evidence.observed_at,
                         'SUPERSEDED_EVIDENCE', proof.id)
            self._db.execute('INSERT INTO integration_account_tariffs VALUES (?,?,?,?,?,?)',
                             (self.account, PROFILE.id, terms.asset, terms.direction, proof.id, body))

    def tariff_cost(self, config, asset, direction):
        from .tariff_profile import ACCOUNT, DOCUMENTED, UNKNOWN, AccountTariff, PROFILE, REFERENCE_PRODUCTS, projected_cost

        with self._reading():
            profile = self.tariff_profile(config.id)
            if profile is None:
                return 'LOCAL_PREMISES', None
            instant = self.clock()
            today = instant.astimezone(config.account_timezone).date()
            if profile != PROFILE.id or today != config.operational_day or today < PROFILE.b3_since:
                return UNKNOWN, None
            row = self._db.execute(
                'SELECT body FROM integration_account_tariffs WHERE account=? AND profile=? AND asset=? '
                'AND direction=? ORDER BY rowid DESC LIMIT 1', (self.account, profile, asset, direction),
            ).fetchone()
            if row:
                terms = AccountTariff(*_read_wire(json.loads(row[0])))
                if terms.month != today.replace(day=1) or terms.evidence.status_at(instant) is not Verification.VALID:
                    return UNKNOWN, None
                costs = terms.costing()
                return (ACCOUNT, costs) if costs is not None else (UNKNOWN, None)
            if REFERENCE_PRODUCTS.get(asset) not in ('share', 'etf') or direction not in (-1, 1):
                return UNKNOWN, None
            return DOCUMENTED, projected_cost(f'{profile}:{DOCUMENTED}:B3_PRIMEIRA_FAIXA', ZERO)

    def current_pricing(self, asset, direction):
        with self._reading():
            found = self._pricing(asset, direction)
            if found and found[1].evidence.status_at(self.clock()) is Verification.VALID:
                return found[1]

    def reservation_details(self, intent_id):
        with self._reading():
            row = self._db.execute(
                'SELECT terms,position_id FROM integration_reservation_events WHERE account=? AND intent=? ORDER BY seq DESC LIMIT 1',
                (self.account, intent_id),
            ).fetchone()
            return (_read_wire(json.loads(row[0])), row[1]) if row else (None, None)

    def commitments_for_position(self, position_id):
        with self._reading():
            ids = {row[0] for row in self._db.execute(
                '''SELECT commitment FROM integration_reservation_events e WHERE account=? AND position_id=?
                   AND seq=(SELECT MAX(seq) FROM integration_reservation_events x
                            WHERE x.account=e.account AND x.commitment=e.commitment)''',
                (self.account, position_id),
            )}
            return tuple(row for row in self._finance.view(self.account).commitments
                         if row.id in ids and row.open_quantity)

    def close_session(self, command, identifier):
        with self._transaction():
            return self._finance.close_session(command, self.account, identifier)

    def observe(self, command, **observations):
        with self._transaction():
            return self._finance.observe(command, self.account, **observations)

    def set_policy(self, command, policy, *, supersedes=None):
        with self._transaction():
            return self._finance.set_policy(command, self.account, policy, supersedes=supersedes)

    def publish_pricing(self, pricing):
        _require(pricing.account == self.account, 'ACCOUNT_MISMATCH', pricing.account)
        proof = pricing.evidence
        with self._transaction():
            _require(_utc(proof.recorded_at) <= _utc(self.clock()), 'INVALID_TIMESTAMP', proof.id)
            existing = self._db.execute(
                'SELECT seq,body FROM integration_prices WHERE account=? AND id=? AND revision=?',
                (self.account, proof.id, proof.version),
            ).fetchone()
            if existing:
                _require(existing[1] == pricing.wire(), 'EVIDENCE_CONFLICT', proof.id)
                return existing[0]
            current = self._pricing(pricing.asset, pricing.direction)
            _require(not current or _utc(proof.observed_at) >= _utc(current[1].evidence.observed_at),
                     'SUPERSEDED_EVIDENCE', proof.id)
            return self._db.execute(
                'INSERT INTO integration_prices(account,asset,direction,id,revision,body) VALUES (?,?,?,?,?,?)',
                (self.account, pricing.asset, pricing.direction, proof.id, proof.version, pricing.wire()),
            ).lastrowid

    def _pricing(self, asset, direction):
        row = self._db.execute('SELECT seq,body FROM integration_prices WHERE account=? AND asset=? AND direction=? '
                               'ORDER BY seq DESC LIMIT 1', (self.account, asset, direction)).fetchone()
        return (row[0], Pricing.from_wire(row[1])) if row else None

    def _pricing_version(self, sequence):
        row = self._db.execute('SELECT body FROM integration_prices WHERE account=? AND seq=?',
                               (self.account, sequence)).fetchone()
        _require(row is not None, 'UNKNOWN_EVIDENCE', str(sequence))
        return Pricing.from_wire(row[0])

    def _pending(self):
        return tuple(row[0] for row in self._db.execute(
            '''SELECT id FROM integration_fact_events e WHERE account=? AND reason IS NOT NULL AND resolved_by IS NULL
               AND seq=(SELECT MAX(seq) FROM integration_fact_events x WHERE x.account=e.account AND x.id=e.id)
               ORDER BY seq''', (self.account,),
        ))

    def quote(self, plan, revision, scenario, *, selected=None, goal=None, operation=None):
        with self._reading():
            return self._quote(plan, revision, scenario, selected=selected, goal=goal, operation=operation)

    def _quote(self, plan, revision, scenario, *, selected, goal, operation):
        instant = self.clock()
        view = self._finance.view(self.account)
        data = self._ops.export_state('preview-integrada', now=instant.isoformat(), plan_id=plan)['data']
        head, = data['plans']
        _require(head['revision'] == revision, 'STALE_REVISION', plan)
        current, = data['context']
        case = next((item for item in current['current']['scenarios'] if item['id'] == scenario), None)
        _require(case is not None, 'UNKNOWN_REFERENCE', scenario)
        operation = operation or 'op-' + head['asset']
        direction = {'buy': 1, 'sell': -1}.get(case['side'])
        found = self._pricing(head['asset'], direction)
        info = {'plan': plan, 'revision': revision, 'scenario': scenario, 'selected': selected, 'goal': goal,
                'operation': operation, 'financial_version': view.version,
                'pricing_version': found[0] if found else None}
        reasons = []
        disputes = self.disputed_price_ids()
        if any(row['field'] == 'price' and self.price_disputed(row, disputes) for row in data['observations']):
            reasons.append('DISPUTED_PRICE')
        from .participation import anticipatory_participation

        anticipatory = case['state'] == 'waiting' and anticipatory_participation(
            case, found[1] if found else None, data['observations'], instant)
        if (head['state'] != 'active' or (case['state'] != 'confirmed' and not anticipatory)
                or case['entry'] is None or case.get('missing_data')):
            reasons.append('SCENARIO_NOT_AUTHORIZABLE')
        if not found or found[1].evidence.status_at(instant) is not Verification.VALID:
            reasons.append('EVIDENCE_UNAVAILABLE')
            return Quote(**info, calculation=None, allocation=None, scenarios=(), reasons=tuple(reasons))
        if self._pending():
            reasons.append('SYNC_PENDING')

        _, p = found
        funds = self._finance._read(self.account)[0].view(view.version, instant, operation).financial
        from .tariff_profile import ACCOUNT, DOCUMENTED, UNKNOWN

        basis, costs = self.tariff_cost(funds.session.config, p.asset, p.direction)
        info.update(cost_basis=basis, cost_id=costs.id if costs else None)
        if basis == UNKNOWN or (costs is None and p.costs is None):
            info['cost_basis'] = UNKNOWN
            reasons.append('UNDETERMINED_TARIFF')
            return Quote(**info, calculation=None, allocation=None, scenarios=(), reasons=tuple(reasons))
        reasons.extend(code for code in funds.reasons if code != 'EXTERNAL_CONSTRAINTS_NOT_EVALUATED')
        if p.provision_rate is None:
            reasons.append('UNKNOWN_PROJECTED_PROVISION')
        current_quantity = sum(row.pending_quantity + row.open_quantity
                               for row in view.commitments if row.asset == p.asset)
        external = max(0, p.external_quantity - current_quantity)
        model = Scenario(scenario, p.instrument, costs or p.costs, p.direction, p.conservative.entry, p.conservative.exit)
        exposure_price = max(item.entry for item in (p.ideal, p.conservative, p.adverse))
        with localcontext(CONTEXT):
            margin_cap = None if funds.margin.usable is None else min(
                p.instrument.max_quantity, int(funds.margin.usable // p.margin_per_share))
            exposure = funds.exposure.internal_remaining
            trade_budget, daily_budget = funds.risk.operation_capacity, funds.risk.free
            if basis == ACCOUNT:
                trade_budget, daily_budget = (
                    amount.quantize(Decimal('.01'), rounding=ROUND_DOWN) if amount is not None else None
                    for amount in (trade_budget, daily_budget)
                )
            result = by_capital(model, exposure_budget=None if exposure is None else max(ZERO, exposure),
                                margin_quantity_limit=margin_cap, liquidity_quantity_limit=min(p.liquidity, external),
                                adverse_entry=p.adverse.entry, adverse_exit=p.adverse.exit,
                                exposure_entry=exposure_price, trade_budget=trade_budget,
                                daily_budget=daily_budget, goal=goal, selected_quantity=selected,
                                provision=p.provision())
            scenarios = () if selected is None else tuple(
                by_quantity(replace(model, entry=item.entry, exit=item.exit), selected, provision=p.provision())
                for item in (p.ideal, p.conservative, p.adverse)
            )
            reasons.extend(result.reasons)
            if basis == DOCUMENTED:
                info['projected_capacity'] = result.admissible_quantity if not reasons else None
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
        return Quote(**info, calculation=result, allocation=allocation, scenarios=scenarios,
                     reasons=tuple(dict.fromkeys(reasons)))

    def financial_planning(self, assets, *, goal=None, quantities=None):
        """Read-only matrix, remaining daily target, and a balanced split between assets."""
        with self._reading(), localcontext(CONTEXT):
            return self._financial_planning(set(assets), goal, quantities or {})

    def _financial_planning(self, assets, goal, quantities):
        view = self._summary()
        config = view.financial.financial.session.config
        realized = view.target_today.for_target if view.target_today else None
        if (realized is None and not view.pending and view.net == ZERO and view.provision
                and not view.provision.reasons
                and all(day.competence != config.operational_day for day in view.provision.days)):
            realized = ZERO
        remaining = None if realized is None else max(ZERO, config.net_goal - realized)
        if goal is not None:
            _money(goal, 'objective')
            _require(goal == goal.quantize(Decimal('.01')), 'INVALID_INPUT', 'objective em centavos')
        target = remaining if goal is None else goal
        data = self._ops.export_state('planejamento-financeiro', now=self.clock().isoformat(), detailed=True)['data']
        active = {plan['plan_id']: plan for plan in view.plans
                  if plan['state'] == 'active' and plan['asset'] in assets}
        cases = []
        for context in data['context']:
            current = context['current']
            head = active.get(context['plan_id']) if current else None
            if not head:
                continue
            for case in current['scenarios']:
                if case['side'] in ('buy', 'sell') and case['state'] in ('confirmed', 'waiting'):
                    cases.append((head['asset'], head['plan_id'], head['revision'], case['id']))
        eligible = sorted({row[0] for row in cases})
        shares = {}
        if target is not None and eligible:
            cents, extra = divmod(int(target * 100), len(eligible))
            shares = {asset: Decimal(cents + (index < extra)).scaleb(-2)
                      for index, asset in enumerate(eligible)}
        matrix = []
        for asset, plan, revision, case in sorted(cases):
            goal_share = shares.get(asset) or None
            quote = self.quote(plan, revision, case, selected=quantities.get(asset), goal=goal_share)
            if quote.selected is None and quote.calculation and quote.calculation.required_quantity:
                quote = self.quote(plan, revision, case, selected=quote.calculation.required_quantity, goal=goal_share)
            matrix.append({
                'asset': asset, 'plan': plan, 'cenario': case, 'tariff_basis': quote.cost_basis,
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

    def _messages(self):
        return {record.message['id']: record.message for record in self._ops.applied_records()}

    def save_geometry(self, identifier, asset, plan, revision, scenario, reference, target, *,
                      source, observed_at, valid_until):
        _label(identifier, 'id')
        _label(source, 'source')
        _instant(observed_at, 'observed_at')
        _instant(valid_until, 'valid_until')
        for value in (reference, target):
            if value is not None:
                _decimal(value, 'geometry', positive=True)
        with self._transaction():
            return self._save_geometry(identifier, asset, plan, revision, scenario, reference, target,
                                       source=source, observed_at=observed_at, valid_until=valid_until,
                                       now=_utc(self.clock()))

    def _save_geometry(self, identifier, asset, plan, revision, scenario, reference, target, *,
                       source, observed_at, valid_until, now):
        data = (asset, plan, revision, scenario, None if reference is None else str(reference),
                None if target is None else str(target), source, _utc(observed_at).isoformat(),
                _utc(valid_until).isoformat())
        prior = self._db.execute(
            'SELECT asset,plan,revision,scenario,reference,target,source,observed,expires'
            ' FROM integration_geometry WHERE account=? AND session=? AND id=?',
            (self.account, self.session, identifier),
        ).fetchone()
        if prior is not None:
            _require(prior == data, 'EVENT_CONFLICT', identifier)
            return
        _require(_utc(observed_at) <= now < _utc(valid_until), 'GEOMETRY_OUTSIDE_VALIDITY', identifier)
        self._geometry_scope(asset, plan, revision, scenario, now)
        self._db.execute('''INSERT INTO integration_geometry
            (account,session,id,asset,plan,revision,scenario,reference,target,source,observed,expires,recorded)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)''',
            (self.account, self.session, identifier, *data, now.isoformat()))


    def _geometry_scope(self, asset, plan, revision, scenario, now):
        state = self._ops.export_state('context-geometria', now=now.isoformat(), plan_id=plan,
                                       detailed=True)['data']
        _require(len(state['plans']) == 1 and (state['plans'][0]['asset'], state['plans'][0]['revision'])
                 == (asset, revision), 'GEOMETRY_REVISION_MISMATCH', plan)
        _require(any(item['id'] == scenario for item in state['context'][0]['current']['scenarios']),
                 'UNKNOWN_REFERENCE', scenario)


    def preview_geometry(self, raw):
        with self._reading():
            return self._preview_geometry(raw, _utc(self.clock()))

    def _preview_geometry(self, raw, now):
        message = decode_geometry(raw)
        identifier = message['id']
        _require(message['session'] == self.session, 'SESSION_MISMATCH', self.session)
        stored = self._db.execute(
            'SELECT raw FROM integration_geometry_wire WHERE account=? AND session=? AND id=?',
            (self.account, self.session, identifier),
        ).fetchone()
        if stored:
            _require(decode_geometry(stored[0]) == message, 'EVENT_CONFLICT', identifier)
            return GeometryPreview(raw, message, 'ALREADY_APPLIED', identifier)
        scope = (message['data']['asset'], message['plan_id'], message['base_revision'],
                 message['data']['scenario_id'])
        history = self.geometry_history()
        records = history.get(scope, ())
        latest = records[-1] if records else None
        _require(not any(item.id == identifier for items in history.values() for item in items),
                 'EVENT_CONFLICT', identifier)
        if 'corrects' in message:
            _require(latest is not None and latest.id == message['corrects'],
                     'GEOMETRY_CORRECTION_MISMATCH', 'The correction must point to the latest reference of the same scenario.')
        data = message['data']
        observed, deadline = (_time(data[key], '$.data.' + key) for key in ('observed_at', 'valid_until'))
        created = _time(message['created_at'], '$.created_at')
        _require(observed <= created <= now < deadline, 'GEOMETRY_OUTSIDE_VALIDITY', identifier)
        if latest and 'corrects' not in message:
            _require(latest.observed_at <= observed, 'GEOMETRY_OBSERVATION_SUPERSEDED', identifier)
        self._geometry_scope(*scope, now)
        return GeometryPreview(raw, message, 'READY', latest.id if latest else None)

    def apply_geometry(self, preview, *, authorized):
        _require(authorized is True, 'AUTHORIZATION_REQUIRED', 'Confirme o record da geometria.')
        with self._transaction():
            now = _utc(self.clock())
            checked = self._preview_geometry(preview.raw, now)
            _require(checked == preview, 'OBSOLETE_PREVIEW', 'Generate a new geometry preview.')
            if checked.status == 'ALREADY_APPLIED':
                return checked.status
            msg, data = checked.message, checked.message['data']
            self._save_geometry(msg['id'], data['asset'], msg['plan_id'], msg['base_revision'],
                                data['scenario_id'], data['initial_reference'], data['target_price'],
                                source=data['source'], observed_at=_time(data['observed_at'], '$.data.observed_at'),
                                valid_until=_time(data['valid_until'], '$.data.valid_until'), now=now)
            self._db.execute('INSERT INTO integration_geometry_wire VALUES (?,?,?,?)',
                             (self.account, self.session, msg['id'], preview.raw))
            return 'APPLIED'

    def export_geometry(self, identifier, *, asset=None, plan_id=None):
        with self._reading():
            now = _utc(self.clock())
            packet = self.export_state(identifier, asset=asset, plan_id=plan_id, detailed=True)
            data = packet['data']
            histories = self.geometry_history()
            contexts = {row['plan_id']: row['current'] for row in data['context']}
            plans = {row['plan_id']: row for row in data['plans']}
            scopes = {key: records for key, records in histories.items()
                      if key[1] in plans and (asset is None or key[0] == asset)}
            for key, head in plans.items():
                for case in contexts[key]['scenarios']:
                    scopes.setdefault((head['asset'], key, head['revision'], case['id']), ())
            originals = dict(self._db.execute(
                'SELECT id,raw FROM integration_geometry_wire WHERE account=? AND session=?',
                (self.account, self.session)))
            out = []
            for (asset, plan, revision, scenario), records in scopes.items():
                head = plans[plan]
                case = next((row for row in contexts[plan]['scenarios'] if row['id'] == scenario), {})
                side = case.get('side') if revision == head['revision'] else None
                latest = records[-1] if records else None
                state = None
                if head['state'] == 'invalidated' or case.get('state') == 'invalidated':
                    state = 'INVALIDATED'
                elif revision != head['revision']:
                    state = 'HISTORICAL_REVISION'
                elif head['state'] == 'expired' or case.get('state') == 'expired' or (latest and not latest.valid_at(now)):
                    state = 'EXPIRED'
                observations = [row for row in data['observations'] if row['asset'] == asset]
                if any(row['field'] == 'price' and self.price_disputed(row) for row in observations):
                    state = state or 'UNKNOWN'
                    observations = []
                motion = geometry(side, latest.reference if latest and not state else None,
                                  latest.target if latest and not state else None, observations, now)
                out.append({
                    'asset': asset, 'plan_id': plan, 'revision': revision, 'scenario_id': scenario,
                    'side': side, 'state': state or motion['state'],
                    'history': [{
                        'id': row.id, 'source': row.source,
                        'initial_reference': _geometry_text(row.reference), 'target_price': _geometry_text(row.target),
                        'observed_at': row.observed_at.isoformat(), 'valid_until': row.valid_until.isoformat(),
                        'applied_at': row.recorded_at.isoformat(),
                        'original_message': decode_geometry(originals[row.id]) if row.id in originals else None,
                    } for row in records],
                    'last_valid_price': _geometry_text(motion['price']), 'observation': motion['observation'],
                    'geometry': {key: _geometry_text(motion[value]) for key, value in (
                        ('total', 'total'), ('traveled', 'traveled'), ('remaining', 'remaining'),
                        ('consumed_percent', 'percent'))},
                })
            packet['schema'] = GEOMETRY_VERSION
            data['geometries'] = out
            validate_geometry_state(packet)
            return packet

    def geometry_history(self):
        with self._reading():
            rows = self._db.execute('''SELECT asset,plan,revision,scenario,id,reference,target,source,
                                      observed,recorded,expires FROM integration_geometry
                                      WHERE account=? AND session=? ORDER BY seq''',
                                    (self.account, self.session))
            history = {}
            for asset, plan, revision, scenario, identifier, reference, target, source, observed, recorded, expires in rows:
                item = GeometryReference(identifier, None if reference is None else Decimal(reference),
                                         None if target is None else Decimal(target), source,
                                         datetime.fromisoformat(observed), datetime.fromisoformat(recorded),
                                         datetime.fromisoformat(expires))
                history.setdefault((asset, plan, revision, scenario), []).append(item)
            return history

    def _position_quota(self, projection, zone):
        opened = {}
        violations = set()
        for event, asset, _, at in projection.openings:
            key = (asset, at.astimezone(zone).date())
            opened[key] = opened.get(key, 0) + 1
            if opened[key] > 2:
                violations.add(event)
        return opened, violations

    def _check_position_quota(self, terms, position_id, *, existing=None):
        view = self._finance.view(self.account)
        config = view.financial.session.config
        projection = self._ops._session.operational_projection()
        opened, _ = self._position_quota(projection, config.account_timezone)
        active = {key: row for key, row in projection.positions.items() if row.open_quantity}
        if position_id is not None:
            position = active.get(position_id)
            _require(position is not None and (position.asset, position.trade) == (terms.asset, terms.operation_id),
                     'ADDITION_WITHOUT_COMPATIBLE_POSITION', position_id)
            return position.side
        linked = dict(self._db.execute(
            '''SELECT commitment,position_id FROM integration_reservation_events e WHERE account=?
               AND seq=(SELECT MAX(seq) FROM integration_reservation_events x
                        WHERE x.account=e.account AND x.commitment=e.commitment)''',
            (self.account,),
        ))
        pending = {('posicao', linked[item.id]) if linked.get(item.id) else ('compromisso', item.id)
                   for item in view.commitments if item.asset == terms.asset and item.pending_quantity > 0
                   and linked.get(item.id) not in active}
        if existing is not None:
            bound = linked.get(existing)
            if bound in active:
                return
            pending.discard(('posicao', bound) if bound else ('compromisso', existing))
        _require(opened.get((terms.asset, config.operational_day), 0) + len(pending) < 2,
                 'DAILY_POSITION_LIMIT', terms.asset)

    def authorize(self, command, intent_id, quote, *, authorized=False, position_id=None):
        return self._authorize(command, intent_id, quote, authorized=authorized, position_id=position_id)

    def authorize_increase(self, command, order_id, intent_id, quote, *, authorized=False):
        return self._authorize(command, intent_id, quote, authorized=authorized, order_id=order_id)

    def _authorize(self, command, intent_id, quote, *, authorized, order_id=None, position_id=None):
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
            requested = intent['data']
            _require((quote.plan, quote.revision, quote.scenario, quote.selected) ==
                     (intent.get('plan_id'), intent.get('base_revision'), requested.get('scenario_id'),
                      requested['quantity']), 'INTENT_MISMATCH', intent_id)
            current = self.quote(quote.plan, quote.revision, quote.scenario, selected=quote.selected,
                                 goal=quote.goal, operation=quote.operation)
            previous = self._db.execute(
                'SELECT 1 FROM integration_authorizations WHERE account=? AND intent=?',
                (self.account, intent_id),
            ).fetchone()
            _require(previous is None, 'INTENT_ALREADY_RESERVED', intent_id)
            _require(current.pricing_version == quote.pricing_version, 'SUPERSEDED_EVIDENCE', intent_id)
            _require(current.financial_version == quote.financial_version, 'OBSOLETE_SNAPSHOT', intent_id)
            _require(current == quote, 'QUOTE_MISMATCH', intent_id)
            _require(current.allocation is not None, 'INADMISSIBLE_PARTICIPATION', intent_id)
            price = self._pricing_version(current.pricing_version)
            limit = Decimal(requested['limit_price'])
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
                self._db.execute(
                    'INSERT INTO integration_reservations VALUES (?,?,?,NULL,?,?,?,?)',
                    (self.account, intent_id, terms.id, position_id, current.pricing_version, _dump(terms), version),
                )
                self._append_reservation(intent_id, terms.id, None, position_id, current.pricing_version,
                                         None, terms, version, 'human', 'reserve')
            else:
                binding = self._reservation(order_id)
                _require(binding is not None and binding[1] == current.pricing_version,
                         'AMENDMENT_WITHOUT_COMMON_BASIS', order_id)
                item = next(row for row in self._finance.view(self.account).commitments if row.id == binding[0])
                _require((item.asset, item.operation_id) == (terms.asset, terms.operation_id)
                         and item.pending_quantity > 0 and not item.cancellation_requested,
                         'INCOMPATIBLE_AMENDMENT', order_id)
                self._check_position_quota(terms, None, existing=item.id)
                with localcontext(CONTEXT):
                    allocation = Allocation(*(a + b for a, b in zip(astuple(item.pending), astuple(terms.allocation))))
                basis += item.pending_quantity
                terms = replace(terms, id=item.id, quantity=item.selected_quantity + terms.quantity,
                                allocation=allocation)
                version = self._finance.amend(command, self.account, terms, external,
                                               expected_version=current.financial_version)
                previous = self._db.execute(
                    'SELECT terms FROM integration_reservation_events WHERE account=? AND commitment=? ORDER BY seq DESC LIMIT 1',
                    (self.account, terms.id),
                ).fetchone()
                self._append_reservation(intent_id, terms.id, order_id, position_id, current.pricing_version,
                                         None if previous is None else previous[0], terms, version, 'human', 'amend')
            self._db.execute('INSERT INTO integration_terms VALUES (?,?,?,?,?,?,?)',
                             (self.account, terms.id, version, _utc(self.clock()).isoformat(),
                              current.pricing_version, basis, _dump(terms)))
            self._db.execute('INSERT INTO integration_authorizations VALUES (?,?)', (self.account, intent_id))
            self._save_command(command, payload, version)
            return version

    def _previous_command(self, command, payload):
        row = self._db.execute('SELECT body,version FROM integration_commands WHERE account=? AND command=?',
                               (self.account, command)).fetchone()
        if row is not None:
            _require(row[0] == payload, 'EVENT_CONFLICT', command)
            return row[1]
        return None

    def _save_command(self, command, payload, version):
        self._db.execute('INSERT INTO integration_commands VALUES (?,?,?,?)',
                         (self.account, command, payload, version))

    def _reservation(self, order_id):
        return self._db.execute(
            '''SELECT commitment,price_seq,terms FROM integration_reservation_events e WHERE account=? AND order_id=?
               AND seq=(SELECT MAX(seq) FROM integration_reservation_events x
                        WHERE x.account=e.account AND x.commitment=e.commitment)''',
            (self.account, order_id),
        ).fetchone()

    def _import_snapshot(self):
        return (
            self._ops._last_batch,
            self._db.execute('SELECT MAX(version) FROM events WHERE account=?', (self.account,)).fetchone()[0],
            self._db.execute('SELECT MAX(seq) FROM integration_prices WHERE account=?', (self.account,)).fetchone()[0],
        )

    def preview(self, originals):
        with self._reading():
            originals = tuple(originals)
            return ImportPreview(originals, self._import_snapshot(),
                                 self._ops.preview(originals, now=self.clock().isoformat()))

    def assets(self):
        with self._reading():
            return self._ops.rows(now=self.clock().isoformat())

    def external_change_version(self):
        """Version observed by this connection for commits from other connections."""
        return self._db.execute('PRAGMA data_version').fetchone()[0]

    def supervision_read(self):
        return self._reading()

    def movement_for(self, event_id):
        with self._reading():
            row = self._db.execute(
                'SELECT movement FROM integration_fact_events WHERE account=? AND id=? ORDER BY seq DESC LIMIT 1',
                (self.account, event_id),
            ).fetchone()
            journal = self._finance.view(self.account).journal.records
            movement = next((record for record in reversed(journal) if isinstance(record, Movement)
                             and row and record.economic_id == row[0]), None)
            _require(movement is not None, 'UNKNOWN_MOVEMENT', event_id)
            return movement

    def apply(self, originals, *, authorized, confirmed_ids=(), reviewed=None):
        with self._transaction():
            now = self.clock()
            originals = tuple(originals)
            preview = self._ops.preview(originals, now=now.isoformat())
            if reviewed is not None:
                _require(reviewed.originals == originals and reviewed.snapshot == self._import_snapshot()
                         and reviewed.review == preview, 'OBSOLETE_PREVIEW', 'Generate a new preview.')
            result = self._ops.apply(preview, authorized=authorized, now=now.isoformat(),
                                     confirmed_ids=confirmed_ids)
            if result.applied:
                for item in result.items:
                    if item.status != 'APPLIED':
                        continue
                    if item.message['type'] in {'ORDER', 'FILL', 'CLOSE_PNL'}:
                        self._db.execute('SAVEPOINT bridge_fact')
                        try:
                            self._bridge(item.message, now)
                        except TreasuryError as error:
                            self._db.execute('ROLLBACK TO bridge_fact')
                            if error.code in {'INCONSISTENT_HISTORY', 'INCONSISTENT_PROJECTION'}:
                                raise
                            self._record_link(item.message, item.message.get('position_id'), None, None,
                                              None, error.code)
                        self._db.execute('RELEASE bridge_fact')
                    elif item.message['type'] == 'CALCULATION_REQUEST':
                        self._store_calculation(item.message, now)
        return result

    def _store_calculation(self, request, now):
        data = request['data']
        plan = request['plan_id']
        context = self._ops.export_state('context-calculo', now=now.isoformat(), plan_id=plan)['data']
        current = context['context'][0]['current']
        scenario = next(item for item in current['scenarios'] if item['id'] == data['scenario_id'])
        profile = None
        extra = []
        result = None
        wire_inputs = dict(data)
        try:
            selected = data.get('selected')
            goal = data.get('objective')
            preview = self.quote(plan, request['base_revision'], scenario['id'],
                                 selected=selected, goal=Decimal(goal) if goal is not None else None)
            extra = list(preview.reasons)
            if preview.calculation is not None:
                p = self._pricing_version(preview.pricing_version)
                financial = self._finance.view(self.account).financial
                _, tariff = self.tariff_cost(financial.session.config, p.asset, p.direction)
                profile = LocalProfile(f'snapshot-{preview.financial_version}', p.instrument, tariff or p.costs,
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
                        result['configurations'].append(p.evidence.id)
                    _amounts(result, outcome.calculation)
                else:
                    result = calculate(profile, scenario, wire_inputs)
                result['configurations'].extend(item for item in (
                    profile.id, f'precos-{preview.pricing_version}') if item not in result['configurations'])
        except (TreasuryError, CalculationError) as error:
            extra.append(error.code)
        if result is None:
            result = calculate(None, scenario, wire_inputs)
        result['reasons'] = list(dict.fromkeys((*result['reasons'], *extra)))
        if extra and data['calculation_mode'] in {'risk', 'capital'}:
            result['status'] = 'ADMISSIBILITY_UNDETERMINED'
        self._db.execute('INSERT INTO integration_calculations VALUES (?,?,?)',
                         (self.account, request['id'], json.dumps(result, ensure_ascii=False)))

    def export_calculation(self, request_id, identifier):
        with self._reading():
            row = self._db.execute('SELECT body FROM integration_calculations WHERE account=? AND request=?',
                                   (self.account, request_id)).fetchone()
            _require(row is not None, 'UNKNOWN_REFERENCE', request_id)
            reference = self._messages()[request_id]
            return self._ops._session._export(
                'CALCULATION_RESULT', identifier, self.clock().isoformat(), json.loads(row[0]) | {'request_id': request_id},
                plan_id=reference['plan_id'], base_revision=reference['base_revision'],
            )

    def _record_link(self, event, position, commitment, movement, financial_fact, reason):
        self._db.execute('INSERT INTO integration_facts VALUES (?,?,?,?,?,?,?,NULL)',
                         (self.account, event['id'], position, commitment, movement, financial_fact, reason))
        self._append_fact_event(event['id'], position, commitment, movement, financial_fact, reason, None, None, 'human')

    def _append_reservation(self, intent, commitment, order_id, position_id, price_seq,
                            previous_terms, terms, version, actor, reason):
        self._db.execute(
            'INSERT INTO integration_reservation_events(account,intent,commitment,order_id,position_id,price_seq,'
            'previous_terms,terms,financial_version,actor,reason,applied_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
            (self.account, intent, commitment, order_id, position_id, price_seq, previous_terms, _dump(terms),
             version, actor, reason, _utc(self.clock()).isoformat()),
        )

    def _reservation_event(self, commitment):
        return self._db.execute(
            'SELECT intent,commitment,order_id,position_id,price_seq,terms,financial_version '
            'FROM integration_reservation_events WHERE account=? AND commitment=? ORDER BY seq DESC LIMIT 1',
            (self.account, commitment),
        ).fetchone()

    def _append_fact_event(self, identifier, position, commitment, movement, financial_fact, reason,
                           previous_resolved_by, resolved_by, actor):
        self._db.execute(
            'INSERT INTO integration_fact_events(account,id,position_id,commitment,movement,financial_fact,'
            'reason,previous_resolved_by,resolved_by,actor,applied_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
            (self.account, identifier, position, commitment, movement, financial_fact, reason,
             previous_resolved_by, resolved_by, actor, _utc(self.clock()).isoformat()),
        )

    def _fact_event(self, identifier):
        return self._db.execute(
            'SELECT id,position_id,commitment,movement,financial_fact,reason,resolved_by '
            'FROM integration_fact_events WHERE account=? AND id=? ORDER BY seq DESC LIMIT 1',
            (self.account, identifier),
        ).fetchone()

    def _bridge(self, event, now):
        kind, data = event['type'], event['data']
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
                      and item['data']['action'] == 'register' and 'corrects' not in item
                      and item['order_id'] == event.get('order_id')), None) if 'order_id' in event else None
        binding = self._reservation(event.get('order_id'))
        if kind == 'ORDER':
            if binding and data['action'] in ('request_cancel', 'cancel'):
                supersedes = None
                if 'corrects' in event:
                    original = self._db.execute(
                        'SELECT commitment,financial_fact FROM integration_fact_events WHERE account=? AND id=? ORDER BY seq DESC LIMIT 1',
                        (self.account, event['corrects']),
                    ).fetchone()
                    _require(original is not None and original[0] == binding[0] and original[1] is not None,
                             'ORDER_PENDING_RECONCILIATION', event['id'])
                    supersedes = original[1]
                fact_kind = FactKind.CANCEL if data['action'] == 'cancel' else FactKind.REQUEST_CANCEL
                fact = Fact('op-' + event['id'], binding[0], fact_kind, _time(data['timestamp'], '$.timestamp'),
                            supersedes=supersedes, discovered_at=now)
                self._finance.record_fact(self.account, fact)
                self._record_link(event, None, binding[0], None, fact.id, None)
            elif binding and binding[1] is not None and data['action'] == 'amend' and 'corrects' not in event and order:
                terms = _read_wire(json.loads(binding[2]))
                price = self._pricing_version(binding[1])
                limit = Decimal(data.get('limit_price', order['data']['limit_price']))
                valid = (data.get('quantity', terms.quantity) == terms.quantity
                         and (limit <= price.adverse.entry if price.direction == 1 else limit >= price.adverse.entry))
                self._record_link(event, None, binding[0], None, None, None if valid else 'ORDER_PENDING_RECONCILIATION')
            else:
                self._record_link(event, None, binding[0] if binding else None, None, None,
                                  'ORDER_PENDING_RECONCILIATION')
            return
        self._execution(event, order, binding, messages, now)

    def _correct_reduction(self, event, now):
        data = event['data']
        row = self._db.execute(
            'SELECT position_id,movement FROM integration_fact_events WHERE account=? AND id=? ORDER BY seq DESC LIMIT 1',
            (self.account, event['corrects']),
        ).fetchone()
        _require(row is not None and row[1] is not None, 'FACT_PENDING_RECONCILIATION', event['id'])
        position, movement_id = row
        journal = self._finance.view(self.account).journal.records
        movement = next((item for item in reversed(journal) if isinstance(item, Movement)
                         and item.economic_id == movement_id), None)
        prior = self._messages()[event['corrects']]['data']
        _require(movement is not None and movement.kind is MovementKind.REDUCTION
                 and movement.quantity == data['quantity']
                 and _utc(_time(data['timestamp'], '$.timestamp')) == _utc(_time(prior['timestamp'], '$.timestamp')),
                 'CORRECTED_FILL_PENDING_RECONCILIATION', event['id'])
        raw_price = data['price']
        corrected = replace(movement, id='op-' + event['id'], supersedes=movement.id,
                            stamp=replace(movement.stamp, discovered_at=now, reconciled_at=None, applied_at=now),
                            price=Decimal(raw_price) if raw_price is not None else None, costs_complete=False)
        self._finance.reconcile('diario-' + event['id'], self.account, corrected)
        self._record_link(event, position, None, movement_id, None, 'RECONCILIATION_PENDING')

    def _correct_report(self, event, now):
        data = event['data']
        original = self._db.execute(
            'SELECT position_id,movement FROM integration_fact_events WHERE account=? AND id=? ORDER BY seq DESC LIMIT 1',
            (self.account, event['corrects']),
        ).fetchone()
        _require(original is not None and original[1] is not None, 'FACT_PENDING_RECONCILIATION', event['id'])
        position, movement_id = original
        journal = self._finance.view(self.account).journal.records
        report = next((row for row in reversed(journal) if isinstance(row, Report)
                       and row.reduction_id == movement_id), None)
        _require(report is not None and data['quantity'] == report.quantity,
                 'QUANTITY_CORRECTION_PENDING_RECONCILIATION', event['id'])
        prior = self._messages()[event['corrects']]['data']
        _require(data.get('fill_id') == prior.get('fill_id') and data['timestamp'] == prior['timestamp'],
                 'CORRECTION_LINK_MISMATCH', event['id'])
        record = replace(report, id='relato-' + event['id'], supersedes=report.id,
                         stamp=replace(report.stamp, discovered_at=now, reconciled_at=None, applied_at=now),
                         amount=Decimal(data['pnl']), base=ResultBase(data['base']), source=event['origin'])
        self._finance.reconcile('diario-' + event['id'], self.account, record)
        self._record_link(event, position, None, movement_id, None, 'RECONCILIATION_PENDING')

    def _order(self, event):
        data = event['data']
        row = self._db.execute(
            '''SELECT commitment,order_id,terms,position_id FROM integration_reservation_events e
               WHERE account=? AND intent=? AND seq=(SELECT MAX(seq) FROM integration_reservation_events x
               WHERE x.account=e.account AND x.commitment=e.commitment)''',
            (self.account, data.get('intent_id')),
        ).fetchone()
        commitment = None
        reason = None
        if data['position_effect'] != 'reduce':
            if row is None or row[1] is not None or 'corrects' in event:
                reason = 'ORDER_WITHOUT_LINKED_RESERVATION'
            else:
                terms = _read_wire(json.loads(row[2]))
                intended = self._messages()[data['intent_id']]['data']
                if ((row[3] is not None and (data['position_id'] != row[3] or data['position_effect'] != 'increase')) or
                        (data['asset'], data['operation_id'], data['quantity'], data['side'], Decimal(data['limit_price'])) !=
                        (terms.asset, terms.operation_id, terms.quantity, intended['side'],
                         Decimal(intended['limit_price']))):
                    reason = 'ORDER_RESERVATION_MISMATCH'
                else:
                    commitment = row[0]
                    previous = self._reservation_event(commitment)
                    self._append_reservation(
                        previous[0], commitment, event['order_id'], data['position_id'], previous[4],
                        previous[5], _read_wire(json.loads(previous[5])), previous[6], 'human', 'bind_order',
                    )
        self._record_link(event, data['position_id'], commitment, None, None, reason)

    def _execution(self, event, order, binding, messages, now):
        kind, data = event['type'], event['data']
        position = order['data']['position_id'] if order else event.get('position_id')
        known_order = order or next((item for item in messages.values()
                                    if item['type'] == 'ORDER' and item['data']['action'] == 'register'
                                    and item['data']['position_id'] == position
                                    and item['data']['position_effect'] != 'reduce'), None)
        if known_order is None or 'corrects' in event:
            self._record_link(event, position, None, None, None, 'FACT_PENDING_RECONCILIATION')
            return
        opening = kind == 'FILL' and order['data']['position_effect'] != 'reduce'
        scope = known_order['data']
        operation = scope['operation_id']
        side = 1 if scope['side'] == 'buy' else -1
        if not opening and order:
            side = -side
        key = PositionKey(self.account, position, operation, side)
        at = _time(data['timestamp'], '$.timestamp')
        canonical = self._finance.view(self.account).financial.session.config.account_timezone
        stamp = Stamp(at, at.astimezone(canonical).date(), now, None, now)
        record_id = 'op-' + event['id']
        financial_fact = None
        if opening:
            actual = None
            transferred = None
            if data['price'] is not None:
                price = Decimal(data['price'])
                actual = _safe_allocation(None, None, price * data['quantity'])
            if binding and binding[1] is not None and data['price'] is not None:
                proof = self._db.execute(
                    'SELECT price_seq,basis,terms FROM integration_terms WHERE account=? AND commitment=?'
                    ' AND authorized_at<=? ORDER BY version DESC LIMIT 1',
                    (self.account, binding[0], _utc(at).isoformat()),
                ).fetchone()
                if proof:
                    p = self._pricing_version(proof[0])
                    terms = _read_wire(json.loads(proof[2]))
                    verified = price <= p.adverse.entry if side == 1 else price >= p.adverse.entry
                    if verified and data['quantity'] <= proof[1]:
                        transferred = _portion(terms.allocation, data['quantity'], proof[1])
                        if transferred is not None:
                            actual = _safe_allocation(transferred.risk, transferred.margin, price * data['quantity'])
            fact = Fact(record_id, binding[0] if binding else record_id, FactKind.FILL, at, data['quantity'],
                        transferred, actual, competence=stamp.competence, discovered_at=now)
            if binding:
                self._finance.record_fact(self.account, fact)
            else:
                self._finance.record_external(self.account, fact.commitment_id, scope['asset'], operation, fact)
                external_terms = Terms(record_id, scope['asset'], operation,
                                       data['quantity'], Allocation(ZERO, ZERO, ZERO))
                self._db.execute(
                    'INSERT INTO integration_reservations VALUES (?,?,?,?,?,?,?,?)',
                    (self.account, record_id, record_id, order['order_id'], position,
                     None, _dump(external_terms), self._finance.view(self.account).version),
                )
                self._append_reservation(record_id, record_id, order['order_id'], position, None, None,
                                         external_terms, self._finance.view(self.account).version,
                                         'human', 'external')
            financial_fact = fact.id
        movement = record_id
        records = []
        if kind == 'CLOSE_PNL' and 'fill_id' in data:
            source = next((item for item in messages.values() if item['type'] == 'FILL'
                           and item['data']['fill_id'] == data['fill_id'] and 'corrects' not in item), None)
            movement = 'op-' + source['id'] if source else None
            if movement:
                prior = next((item for item in self._finance.view(self.account).journal.records
                              if isinstance(item, Movement) and item.economic_id == movement), None)
                if prior:
                    key = prior.key
                    stamp = replace(stamp, competence=prior.stamp.competence)
        else:
            raw_price = data.get('price')
            records.append(Movement(record_id, movement, key, stamp,
                                    MovementKind.ENTRY if opening else MovementKind.REDUCTION,
                                    data['quantity'], Decimal(raw_price) if raw_price is not None else None, False))
        if kind == 'CLOSE_PNL':
            journal = self._finance.view(self.account).journal.records
            if movement is not None and any(isinstance(row, Report) and row.reduction_id == movement for row in journal):
                self._record_link(event, position, None, movement, None, 'DUPLICATE_REPORT_PENDING_RECONCILIATION')
                return
            records.append(Report('relato-' + event['id'], movement, key, stamp, data['quantity'],
                                  Decimal(data['pnl']), ResultBase(data['base']), event['origin']))
        self._finance.reconcile('diario-' + event['id'], self.account, *records)
        self._record_link(event, position, binding[0] if binding else (financial_fact if opening else None),
                          movement, financial_fact, 'RECONCILIATION_PENDING')

    def settle(self, command, event_id, *, costs_complete, confirmed, charges=(), report_id=None,
               eligible=None, allocations=None):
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
            row = self._db.execute(
                'SELECT position_id,movement FROM integration_fact_events WHERE account=? AND id=? ORDER BY seq DESC LIMIT 1',
                (self.account, event_id),
            ).fetchone()
            _require(row is not None and row[1] is not None, 'FACT_WITHOUT_RECONCILABLE_LINK', event_id)
            position, movement_id = row
            journal = current.journal.records
            movement = next((record for record in reversed(journal)
                             if isinstance(record, Movement) and record.economic_id == movement_id), None)
            _require(movement is not None, 'UNKNOWN_MOVEMENT', event_id)
            now = self.clock()

            def approved(stamp):
                return replace(stamp, reconciled_at=now, applied_at=now)

            corrected = replace(movement, id='movimento-' + command, supersedes=movement.id,
                                stamp=approved(movement.stamp), costs_complete=costs_complete, eligible=eligible)
            records = [corrected]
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
                records.append(replace(reported, id='relato-' + command,
                                       stamp=approved(reported.stamp), supersedes=reported.id))
            version = self._finance.reconcile('conciliacao-' + command, self.account, *records)
            after = self._finance.view(self.account)
            ready = corrected.id not in after.reconciliation.pending
            if movement.kind is MovementKind.REDUCTION:
                result = next(item for item in after.reconciliation.outcomes if item.economic_id == movement_id)
                ready = result.reconciled_net is not None and self._release(
                    movement_id, position, result.applied_quantity, allocations, now, command,
                )
                version = self._finance.view(self.account).version
            if ready:
                pending_facts = self._db.execute(
                    """SELECT id, resolved_by FROM integration_fact_events e
                       WHERE account=? AND movement=? AND reason='RECONCILIATION_PENDING'
                       AND seq=(SELECT MAX(seq) FROM integration_fact_events x WHERE x.account=e.account AND x.id=e.id)""",
                    (self.account, movement_id),
                ).fetchall()
                for fact_id, previous in pending_facts:
                    self._append_fact_event(fact_id, None, None, movement_id, None, 'RECONCILIATION_PENDING',
                                            previous, command, 'reconciliation')
            else:
                current = self._fact_event(event_id)
                self._append_fact_event(event_id, current[1], current[2], current[3], current[4], current[5],
                                        current[6], None, 'reconciliation')
            self._save_command(command, payload, version)
            return version

    def _release(self, movement, position, quantity, allocations, now, command):
        rows = self._db.execute('SELECT quantity FROM integration_releases WHERE account=? AND movement=?',
                                (self.account, movement)).fetchall()
        if rows:
            return sum(row[0] for row in rows) == quantity
        identifiers = {row[0] for row in self._db.execute(
            '''SELECT commitment FROM integration_reservation_events e WHERE account=? AND position_id=? AND seq=(SELECT MAX(seq) FROM integration_reservation_events x WHERE x.account=e.account AND x.commitment=e.commitment)''',
            (self.account, position),
        )}
        items = {item.id: item for item in self._finance.view(self.account).commitments
                 if item.id in identifiers and item.open_quantity > 0}
        if allocations is None:
            if len(items) == 1:
                allocations = ((next(iter(items)), quantity),)
            elif sum(item.open_quantity for item in items.values()) == quantity:
                allocations = tuple((item.id, item.open_quantity) for item in items.values())
            else:
                return False
        _require(len({key for key, _ in allocations}) == len(allocations)
                 and sum(qty for _, qty in allocations) == quantity
                 and all(key in items and type(qty) is int and 0 < qty <= items[key].open_quantity
                         for key, qty in allocations), 'INVALID_REDUCTION_ALLOCATION', movement)
        releases = [(identifier, qty, _portion(items[identifier].opened, qty, items[identifier].open_quantity))
                    for identifier, qty in allocations]
        if any(qty != items[identifier].open_quantity and (
            part is None or any(value is None for value in (part.risk, part.margin, part.exposure))
        ) for identifier, qty, part in releases):
            return False
        for index, (identifier, qty, part) in enumerate(releases):
            fact = Fact(f'liberacao-{command}-{index}', identifier, FactKind.EXIT, now, quantity=qty, actual=part)
            self._finance.record_fact(self.account, fact)
            self._db.execute('INSERT INTO integration_releases VALUES (?,?,?,?,?)',
                             (self.account, movement, identifier, qty, fact.id))
        return True

    def summary(self):
        with self._reading():
            return self._summary()

    def calculation_request_ids(self):
        with self._reading():
            return tuple(row[0] for row in self._db.execute(
                'SELECT request FROM integration_calculations WHERE account=? ORDER BY rowid DESC', (self.account,)
            ))

    def export_state(self, identifier, **filters):
        with self._reading():
            packet = self._ops.export_state(identifier, now=self.clock().isoformat(), **filters)
            projection = self._ops._session.operational_projection()
            if not packet['data']['operational']['events'] or not projection.openings:
                return packet
            try:
                financial = self._finance.view(self.account).financial
            except TreasuryError as error:
                if error.code == 'UNKNOWN_SESSION':
                    return packet
                raise
            _, violations = self._position_quota(projection, financial.session.config.account_timezone)
            for item in packet['data']['operational']['events']:
                if item['message']['id'] in violations:
                    item['pending'].append('DAILY_POSITION_LIMIT')
            return packet

    def _summary(self):
        view = self._finance.view(self.account)
        now = self.clock()
        operational = self.export_state('consulta-local', detailed=True)['data']
        month = view.financial.session.config.operational_day.replace(day=1)
        provision = view.provision(month) if any(policy.month == month for policy in view.policies) else None
        today = view.financial.session.config.operational_day
        recognized = [row for row in view.reconciliation.outcomes
                      if row.competence == today and row.reconciled_net is not None]
        material = self._pending()
        with localcontext(CONTEXT):
            gross = (None if material or any(row.gross is None for row in recognized)
                     else sum((row.gross for row in recognized), ZERO))
            net = None if material else sum((row.reconciled_net for row in recognized), ZERO)
        target = next((day for day in provision.days if day.competence == today), None) if provision and not material else None
        expired = []
        for asset, direction in self._db.execute(
            'SELECT DISTINCT asset,direction FROM integration_prices WHERE account=?', (self.account,),
        ):
            if self._pricing(asset, direction)[1].evidence.status_at(now) is not Verification.VALID:
                expired.append(asset)
        return Summary(view, tuple(operational['plans']), operational['operational'], material,
                       provision, tuple(sorted(set(expired))), gross, net, target)


def _portion(allocation, quantity, total):
    with localcontext(CONTEXT):
        return _safe_allocation(*(None if value is None else value * quantity / total
                                  for value in (allocation.risk, allocation.margin, allocation.exposure)))


def _safe_allocation(*amounts):
    try:
        return Allocation(*amounts)
    except TreasuryError as error:
        if error.code != 'OUTSIDE_CALCULABLE_DOMAIN':
            raise
        return None
