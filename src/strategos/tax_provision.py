"""Managerial tax projection by economic month, independent of risk and margin."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext
from fractions import Fraction
from itertools import groupby

from . import CONTEXT
from .reconciliation import Reconciliation, _cents, round_cents
from .treasury import ZERO, _label, _money, _require, _sum_known, _unique


@dataclass(frozen=True)
class TaxEvidence:
    id: str
    source: str
    amount: Decimal

    def __post_init__(self):
        _label(self.id, 'id')
        _label(self.source, 'source')
        _cents(self.amount, 'amount')


@dataclass(frozen=True)
class TaxPolicy:
    id: str
    version: str
    account: str
    month: date
    rate: Decimal | None
    documented_losses: tuple[TaxEvidence, ...] | None
    confirmed_irrf: tuple[TaxEvidence, ...] | None
    coverage_complete: bool
    tax_reported: TaxEvidence | None = None

    def __post_init__(self):
        for name in ('id', 'version', 'account'):
            _label(getattr(self, name), name)
        _require(type(self.month) is date and self.month.day == 1, 'COMPETENCIA_INVALIDA', 'month')
        _money(self.rate, 'rate', optional=True)
        _require(self.rate is None or self.rate <= 1, 'ENTRADA_INVALIDA', 'rate')
        _require(type(self.coverage_complete) is bool, 'ENTRADA_INVALIDA', 'coverage_complete')
        for group in (self.documented_losses, self.confirmed_irrf):
            if group is not None:
                _require(type(group) is tuple and all(isinstance(item, TaxEvidence) for item in group),
                         'ENTRADA_INVALIDA', 'tax evidence')
                _unique(group, 'id')
        _require(self.tax_reported is None or isinstance(self.tax_reported, TaxEvidence),
                 'ENTRADA_INVALIDA', 'tax_reported')


@dataclass(frozen=True)
class DailyTarget:
    competence: date
    net: Decimal | None
    eligible_net: Decimal | None
    estimated_tax: Decimal | None
    positive_charge: Decimal | None
    release: Decimal | None
    for_target: Decimal | None


@dataclass(frozen=True)
class MonthlyProvision:
    policy: TaxPolicy
    days: tuple[DailyTarget, ...]
    net: Decimal | None
    eligible_net: Decimal | None
    prior_losses: Decimal | None
    taxable_base: Decimal | None
    estimated_tax: Decimal | None
    irrf: Decimal | None
    additional_provision: Decimal | None
    month_after_provision: Decimal | None
    tax_reported: TaxEvidence | None
    reasons: tuple[str, ...]


def _estimate(base, rate):
    if base is None or rate is None:
        return None
    return round_cents(Fraction(base) * Fraction(rate))


def estimate_projected(net, policy):
    _money(net, 'net', optional=True, signed=True)
    if net is None:
        return None
    return _estimate(max(ZERO, net), policy.rate)


def _taxable(total, prior):
    return None if total is None or prior is None else max(ZERO, total - prior)


def _source_sum(group):
    return None if group is None else sum((item.amount for item in group), ZERO)


def project_month(snapshot: Reconciliation, policy: TaxPolicy) -> MonthlyProvision:
    _require(snapshot.account == policy.account, 'CONTA_DIVERGENTE', policy.account)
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
        (not policy.coverage_complete, 'COBERTURA_MENSAL_INCOMPLETA'),
        (bool(unallocated), 'VINCULO_ECONOMICO_PENDENTE'),
        (any(item.reconciled_net is None for item in rows), 'RESULTADO_NAO_CONCILIADO'),
        (any(item.eligible is None for item in rows), 'ELEGIBILIDADE_DESCONHECIDA'),
        (prior is None, 'COMPENSACOES_DESCONHECIDAS'),
        (policy.rate is None, 'ALIQUOTA_DESCONHECIDA'),
        (irrf is None, 'IRRF_DESCONHECIDO'),
    ):
        if missing:
            reasons.append(code)
    return MonthlyProvision(policy, tuple(days), total, eligible, prior, taxable, estimated, irrf,
                            additional, after, policy.tax_reported, tuple(reasons))
