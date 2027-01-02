"""Documented cash equities day-trade estimates. No authorization or fiscal posting."""
from __future__ import annotations

from collections import defaultdict, deque
from datetime import date
from decimal import Decimal, ROUND_CEILING, ROUND_DOWN, ROUND_HALF_UP, localcontext

from .calculation_types import Costs as Costs
from .settings import CONTEXT as CONTEXT, REFERENCE_PRODUCTS as REFERENCE_PRODUCTS, TARIFF_CENT as TARIFF_CENT, TARIFF_MICRO as TARIFF_MICRO, TARIFF_PRODUCTS as TARIFF_PRODUCTS
from .tariff_types import (
    ACCOUNT as ACCOUNT,
    AccountTariff as AccountTariff,
    Allocation as Allocation,
    BrokerEvidence as BrokerEvidence,
    Estimate as Estimate,
    PROFILE as PROFILE,
    Profile as Profile,
    TIERS as TIERS,
    nonnegative as nonnegative,
    projected_cost as projected_cost,
    rates as rates,
)
from .treasury_types import Evidence as Evidence

D = Decimal
CENT = TARIFF_CENT
MICRO = TARIFF_MICRO
PRODUCTS = TARIFF_PRODUCTS


PROFILE_LABEL = 'Genial/B3 1.0.0 — account conditions pending'
DOCUMENTED = 'DOCUMENTED_ESTIMATE'
UNKNOWN = 'UNDETERMINED'




def monthly_adtv(eligible_volume: Decimal | str, trading_days: int) -> Decimal:
    """Volume eligible across brokers and accounts in the B3 reference window."""
    if type(trading_days) is not int or trading_days <= 0:
        raise ValueError('Provide the number of B3 window trading days.')
    with localcontext(CONTEXT):
        return nonnegative(eligible_volume) / trading_days










def estimate(day: date, allocations: tuple[Allocation, ...] | list[Allocation], *, adtv: Decimal | None = None, first_tier: bool = False, broker: BrokerEvidence | None = None, exceptional: Decimal | None = None) -> Estimate:
    """FIFO, chronological allocations in, matched Day Trade portion out.

    A standalone modeled day truncates separate B3 components after consolidating the
    matched groups. For invoice reconciliation provide the complete applicable day.
    """
    if type(day) is not date or day < PROFILE.b3_since:
        raise ValueError('Date outside the initial validity of the B3 V5.0 methodology.')
    if first_tier and adtv is not None:
        raise ValueError('Choose ADTV or a first-tier estimate.')
    with localcontext(CONTEXT):
        return _estimate(day, allocations, adtv, first_tier, broker, exceptional)


def _estimate(day: date, allocations: tuple[Allocation, ...] | list[Allocation], adtv: Decimal | None, first_tier: bool, broker: BrokerEvidence | None, exceptional: Decimal | None) -> Estimate:
    waiting: defaultdict[tuple[str, str], deque[tuple[Allocation, int, Decimal]]] = defaultdict(deque)
    volumes: defaultdict[tuple[str, str, str, str], Decimal] = defaultdict(Decimal)
    products = set()
    gross = D(0)
    for leg in allocations:
        price = nonnegative(leg.price)
        if (not leg.instrument.strip() or leg.product not in PRODUCTS or leg.side not in ('buy', 'sell')
                or leg.phase not in ('regular', 'abertura', 'fechamento') or price == 0
                or type(leg.quantity) is not int or leg.quantity <= 0):
            raise ValueError('Provide a cash equity or ETF allocation with a valid side, quantity, and price.')
        products.add(leg.product)
        queue = waiting[leg.instrument, leg.product]
        remaining = leg.quantity
        while queue and remaining and queue[0][0].side != leg.side:
            prior, quantity, prior_price = queue.popleft()
            matched = min(remaining, quantity)
            for allocation, matched_price in ((prior, prior_price), (leg, price)):
                key = (allocation.instrument, allocation.product, allocation.side, allocation.phase)
                volumes[key] += matched * matched_price
            gross += matched * (price - prior_price) * (1 if prior.side == 'buy' else -1)
            if quantity > matched:
                queue.appendleft((prior, quantity - matched, prior_price))
            remaining -= matched
        if remaining:
            queue.append((leg, remaining, price))
    if not products:
        raise ValueError('Provide the allocations or the two planned legs.')
    unmatched = sum(quantity for queue in waiting.values() for _, quantity, _ in queue)
    negotiation, ccp = None, None
    if adtv is not None or first_tier:
        components = rates(D(0) if first_tier else adtv if adtv is not None else D(0))
        negotiation, ccp = tuple(
            sum(((volume.quantize(MICRO, rounding=ROUND_HALF_UP) * rate)
                 .quantize(MICRO, rounding=ROUND_HALF_UP) for volume in volumes.values()), D(0))
            .quantize(CENT, rounding=ROUND_DOWN)
            for rate in components
        )
    brokerage = None if broker is None else broker.brokerage(day, products)
    broker_taxes = None
    if brokerage == 0 or (brokerage is not None and broker is not None and broker.taxes_due is False):
        broker_taxes = D(0)
    elif brokerage is not None and broker is not None and broker.taxes_due is True:
        broker_taxes = (brokerage * D('.0965')).quantize(CENT, rounding=ROUND_HALF_UP)
    return Estimate(gross, negotiation, ccp, brokerage, broker_taxes,
                    None if exceptional is None else nonnegative(exceptional), first_tier, unmatched)
