"""Documented cash equities day-trade estimates. No authorization or fiscal posting."""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_CEILING, ROUND_DOWN, ROUND_HALF_UP, localcontext

from . import CONTEXT, Costs, _decimal
from .treasury import Evidence

D = Decimal
CENT = D('.01')
MICRO = D('.000001')
PRODUCTS = ('acao', 'etf')


@dataclass(frozen=True)
class Profile:
    id: str
    b3_since: date
    genial_since: date
    rlp_reported: date


PROFILE = Profile('genial-b3-1.0.0', date(2026, 9, 1), date(2026, 6, 1), date(2026, 12, 10))
PROFILE_LABEL = 'Genial/B3 1.0.0 — condições da conta pendentes'
DOCUMENTED = 'ESTIMATIVA_DOCUMENTAL'
ACCOUNT = 'HOMOLOGADO_CONTA'
UNKNOWN = 'INDETERMINADO'
REFERENCE_PRODUCTS = dict.fromkeys(
    ('VALE3', 'PETR4', 'MGLU3', 'RENT3', 'B3SA3', 'HAPV3', 'MOVI3', 'ABEV3', 'WEGE3',
     'CYRE3', 'ITUB4', 'BBDC4', 'BBAS3', 'PRIO3', 'AXIA3', 'SBSP3', 'EMBJ3', 'LREN3'),
    'acao',
) | dict.fromkeys(('BOVA11', 'SMAL11'), 'etf') | {'BPAC11': 'unit'}


@dataclass(frozen=True)
class AccountTariff:
    evidence: Evidence
    asset: str
    direction: int
    product: str
    month: date
    adtv: Decimal | None
    brokerage_cycle: Decimal | None
    brokerage_taxes_cycle: Decimal | None
    exceptional_cycle: Decimal | None

    def __post_init__(self):
        if (type(self.evidence) is not Evidence or not self.asset.strip()
                or type(self.direction) is not int or self.direction not in (-1, 1)
                or self.product not in PRODUCTS or type(self.month) is not date or self.month.day != 1):
            raise ValueError('Informe a fonte, ativo, lado, produto e competência da tarifa.')
        if self.asset.startswith(('WIN', 'WDO')) or REFERENCE_PRODUCTS.get(self.asset, self.product) != self.product:
            raise ValueError('Produto incompatível com a tarifação à vista do perfil.')
        for name in ('adtv', 'brokerage_cycle', 'brokerage_taxes_cycle', 'exceptional_cycle'):
            value = getattr(self, name)
            if value is not None:
                _decimal(value, name)

    def costing(self):
        if None in (self.adtv, self.brokerage_cycle, self.brokerage_taxes_cycle, self.exceptional_cycle):
            return None
        with localcontext(CONTEXT):
            fixed = self.brokerage_cycle + self.brokerage_taxes_cycle + self.exceptional_cycle
        return projected_cost(f'{PROFILE.id}:{ACCOUNT}:{self.evidence.id}', self.adtv, fixed)


def projected_cost(identifier, adtv, fixed=Decimal(0)):
    """Conservative continuous projection for the inverse calculator's lot/tick search."""
    with localcontext(CONTEXT):
        rate = sum(rates(adtv), Decimal(0)).quantize(Decimal('.00000001'), rounding=ROUND_CEILING)
        return Costs(identifier, fixed, rate)

# B3 V5.0, §1.2.4: inclusive upper limit, component percentages and adjustments in BRL.
TIERS = (
    ('200000', '.00500', '0', '.01800', '0'),
    ('3000000', '.00478', '.44', '.01722', '1.56'),
    ('4500000', '.00435', '13.34', '.01565', '48.66'),
    ('10000000', '.00413', '23.24', '.01487', '83.76'),
    ('30000000', '.00409', '27.24', '.01471', '99.76'),
    ('140000000', '.00376', '126.24', '.01354', '450.76'),
    ('200000000', '.00326', '826.24', '.01174', '2970.76'),
    ('300000000', '.00322', '906.24', '.01158', '3290.76'),
    ('400000000', '.00293', '1776.24', '.01057', '6320.76'),
    ('750000000', '.00283', '2176.24', '.01017', '7920.76'),
    ('Infinity', '.00250', '4651.24', '.00900', '16695.76'),
)


def nonnegative(value):
    number = D(value) if isinstance(value, str) else value
    _decimal(number, 'valor tarifário')
    if number < 0:
        raise ValueError('Informe um valor maior ou igual a zero.')
    return number


def monthly_adtv(eligible_volume, trading_days):
    """Volume eligible across brokers and accounts in the B3 reference window."""
    if type(trading_days) is not int or trading_days <= 0:
        raise ValueError('Informe a quantidade de pregões da janela B3.')
    with localcontext(CONTEXT):
        return nonnegative(eligible_volume) / trading_days


def rates(adtv):
    with localcontext(CONTEXT):
        amount = nonnegative(adtv)
        for upper, negotiation, n_adj, ccp, c_adj in TIERS:
            if amount <= D(upper):
                if not amount:
                    return D(negotiation) / 100, D(ccp) / 100
                return (D(negotiation) / 100 + D(n_adj) / amount,
                        D(ccp) / 100 + D(c_adj) / amount)


@dataclass(frozen=True)
class BrokerEvidence:
    source: str
    start: date
    end: date
    product: str
    channel: str
    rlp_active: bool
    eligible: bool
    # Exact amount for the scope being estimated when the billed unit is documented.
    priced_brokerage: Decimal | None = None
    taxes_due: bool | None = None

    def brokerage(self, day, products):
        if (not self.source.strip() or not self.start <= day <= self.end
                or products != {self.product}):
            return None
        if self.priced_brokerage is not None:
            return nonnegative(self.priced_brokerage)
        if self.channel in ('DMA', 'Home Broker') and self.rlp_active is True and self.eligible is True:
            return D(0)
        return None


@dataclass(frozen=True)
class Allocation:
    # One investor, account, participant and trading day per estimate.
    # Supply allocatable equivalent instruments as the same ISIN (or synthetic identifier).
    instrument: str
    product: str
    side: str
    quantity: int
    price: Decimal
    phase: str = 'regular'


@dataclass(frozen=True)
class Estimate:
    gross: Decimal
    negotiation: Decimal | None
    ccp: Decimal | None
    brokerage: Decimal | None
    broker_taxes: Decimal | None
    exceptional: Decimal | None
    first_tier: bool
    unmatched: int

    @property
    def total(self):
        components = (self.negotiation, self.ccp, self.brokerage, self.broker_taxes, self.exceptional)
        if self.unmatched or None in components:
            return None
        return sum(components, D(0))

    @property
    def after_costs(self):
        total = self.total
        return None if total is None else self.gross - total


def estimate(day, allocations, *, adtv=None, first_tier=False, broker=None, exceptional=None):
    """FIFO, chronological allocations in, matched Day Trade portion out.

    A standalone modeled day truncates separate B3 components after consolidating the
    matched groups. For invoice reconciliation provide the complete applicable day.
    """
    if type(day) is not date or day < PROFILE.b3_since:
        raise ValueError('Data fora da vigência inicial da metodologia B3 V5.0.')
    if first_tier and adtv is not None:
        raise ValueError('Escolha ADTV ou estimativa pela primeira faixa.')
    with localcontext(CONTEXT):
        return _estimate(day, allocations, adtv, first_tier, broker, exceptional)


def _estimate(day, allocations, adtv, first_tier, broker, exceptional):
    from collections import defaultdict, deque

    waiting = defaultdict(deque)
    volumes = defaultdict(Decimal)
    products = set()
    gross = D(0)
    for leg in allocations:
        price = nonnegative(leg.price)
        if (not leg.instrument.strip() or leg.product not in PRODUCTS or leg.side not in ('compra', 'venda')
                or leg.phase not in ('regular', 'abertura', 'fechamento') or price == 0
                or type(leg.quantity) is not int or leg.quantity <= 0):
            raise ValueError('Informe uma alocação à vista de ações ou ETF, com lado, quantidade e preço válidos.')
        products.add(leg.product)
        queue = waiting[leg.instrument, leg.product]
        remaining = leg.quantity
        while queue and remaining and queue[0][0].side != leg.side:
            prior, quantity, prior_price = queue.popleft()
            matched = min(remaining, quantity)
            for allocation, matched_price in ((prior, prior_price), (leg, price)):
                key = (allocation.instrument, allocation.product, allocation.side, allocation.phase)
                volumes[key] += matched * matched_price
            gross += matched * (price - prior_price) * (1 if prior.side == 'compra' else -1)
            if quantity > matched:
                queue.appendleft((prior, quantity - matched, prior_price))
            remaining -= matched
        if remaining:
            queue.append((leg, remaining, price))
    if not products:
        raise ValueError('Informe as alocações ou as duas pernas planejadas.')
    unmatched = sum(quantity for queue in waiting.values() for _, quantity, _ in queue)
    negotiation, ccp = None, None
    if adtv is not None or first_tier:
        components = rates(D(0) if first_tier else adtv)
        negotiation, ccp = tuple(
            sum(((volume.quantize(MICRO, rounding=ROUND_HALF_UP) * rate)
                 .quantize(MICRO, rounding=ROUND_HALF_UP) for volume in volumes.values()), D(0))
            .quantize(CENT, rounding=ROUND_DOWN)
            for rate in components
        )
    brokerage = None if broker is None else broker.brokerage(day, products)
    broker_taxes = None
    if brokerage == 0 or (brokerage is not None and broker.taxes_due is False):
        broker_taxes = D(0)
    elif brokerage is not None and broker.taxes_due is True:
        broker_taxes = (brokerage * D('.0965')).quantize(CENT, rounding=ROUND_HALF_UP)
    return Estimate(gross, negotiation, ccp, brokerage, broker_taxes,
                    None if exceptional is None else nonnegative(exceptional), first_tier, unmatched)
