"""Managerial tax projection by economic month, independent of risk and margin."""
from __future__ import annotations

from datetime import date
from decimal import Decimal, localcontext
from fractions import Fraction
from itertools import groupby

from .reconciliation_types import Reconciliation as Reconciliation, _cents as _cents, round_cents as round_cents
from .settings import CONTEXT as CONTEXT, ZERO as ZERO
from .tax_types import DailyTarget as DailyTarget, MonthlyProvision as MonthlyProvision, TaxEvidence as TaxEvidence, TaxPolicy as TaxPolicy
from .treasury_types import _label as _label, _money as _money, _require as _require, _sum_known as _sum_known, _unique as _unique


def _estimate(base: Decimal | None, rate: Decimal | None) -> Decimal | None:
    if base is None or rate is None:
        return None
    return round_cents(Fraction(base) * Fraction(rate))


def estimate_projected(net: Decimal | None, policy: TaxPolicy) -> Decimal | None:
    _money(net, 'net', optional=True, signed=True)
    if net is None:
        return None
    return _estimate(max(ZERO, net), policy.rate)


def _taxable(total: Decimal | None, prior: Decimal | None) -> Decimal | None:
    return None if total is None or prior is None else max(ZERO, total - prior)


def _source_sum(group: tuple[TaxEvidence, ...] | None) -> Decimal | None:
    return None if group is None else sum((item.amount for item in group), ZERO)


def project_month(snapshot: Reconciliation, policy: TaxPolicy) -> MonthlyProvision:
    _require(snapshot.account == policy.account, 'ACCOUNT_MISMATCH', policy.account)
    month = policy.month
    rows = [item for item in snapshot.outcomes
            if item.competence.replace(day=1) == month and item.applied_quantity > 0]
    rows.sort(key=lambda item: item.competence)
    grouped = {day: tuple(items) for day, items in groupby(rows, key=lambda item: item.competence)}
    unallocated = {day for day in snapshot.unallocated_competences if day.replace(day=1) == month}
    reasons = []
    with localcontext(CONTEXT):
        prior = _source_sum(policy.documented_losses)
        irrf = _source_sum(policy.confirmed_irrf)
        total = ZERO if policy.coverage_complete else None
        eligible = ZERO if policy.coverage_complete else None
        previous_tax = _estimate(_taxable(eligible, prior), policy.rate)
        days = []
        for competence in sorted(grouped.keys() | unallocated):
            items = grouped.get(competence, ())
            if competence in unallocated:
                daily_net = eligible_day = None
            else:
                daily_net = _sum_known(item.reconciled_net for item in items)
                eligible_day = _sum_known(item.reconciled_net if item.eligible is True else
                                          (ZERO if item.eligible is False else None) for item in items)
            total = _sum_known((total, daily_net))
            eligible = _sum_known((eligible, eligible_day))
            tax = _estimate(_taxable(eligible, prior), policy.rate)
            delta = None if tax is None or previous_tax is None else tax - previous_tax
            charge = None if delta is None else max(ZERO, delta)
            release = None if delta is None else max(ZERO, -delta)
            target = None if daily_net is None or charge is None else daily_net - charge
            days.append(DailyTarget(competence, daily_net, eligible_day, tax, charge, release, target))
            previous_tax = tax
        taxable = _taxable(eligible, prior)
        estimated = _estimate(taxable, policy.rate)
        additional = None if estimated is None or irrf is None else max(ZERO, estimated - irrf)
        after = None if total is None or estimated is None else total - estimated

    for missing, code in (
        (not policy.coverage_complete, 'INCOMPLETE_MONTHLY_COVERAGE'),
        (bool(unallocated), 'ECONOMIC_LINK_PENDING'),
        (any(item.reconciled_net is None for item in rows), 'UNRECONCILED_RESULT'),
        (any(item.eligible is None for item in rows), 'UNKNOWN_ELIGIBILITY'),
        (prior is None, 'UNKNOWN_OFFSETS'),
        (policy.rate is None, 'UNKNOWN_RATE'),
        (irrf is None, 'UNKNOWN_WITHHOLDING'),
    ):
        if missing:
            reasons.append(code)
    return MonthlyProvision(policy, tuple(days), total, eligible, prior, taxable, estimated, irrf,
                            additional, after, policy.tax_reported, tuple(reasons))
