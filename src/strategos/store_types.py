"""Financial-store data classes."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum

from .reconciliation import Journal as Journal
from .reconciliation_types import Reconciliation as Reconciliation
from .settings import ZERO as ZERO
from .tax_provision import project_month as project_month
from .tax_types import MonthlyProvision as MonthlyProvision, TaxPolicy as TaxPolicy
from .treasury_types import (
    Allocation as Allocation,
    Evidence as Evidence,
    MarginObservation as MarginObservation,
    TreasurySnapshot as TreasurySnapshot,
    _instant as _instant,
    _label as _label,
    _require as _require,
    _utc as _utc,
)

_ATTRS = ('risk', 'margin', 'exposure')

def _quantity(value: object, minimum: int = 1) -> None:
    _require(type(value) is int and minimum <= value <= 10**12, 'INVALID_QUANTITY', str(value))

def _known(allocation: Allocation) -> bool:
    return all(getattr(allocation, name) is not None for name in _ATTRS)

@dataclass(frozen=True)
class BlockedAuthorization:
    version: int
    risk_data: object
    reason: str

@dataclass(frozen=True)
class Terms:
    id: str
    asset: str
    operation_id: str
    quantity: int
    allocation: Allocation

    def __post_init__(self) -> None:
        for name in ('id', 'asset', 'operation_id'):
            _label(getattr(self, name), name)
        _quantity(self.quantity)
        _require(isinstance(self.allocation, Allocation) and _known(self.allocation),
                 'ADMISSIBILITY_UNDETERMINED', 'Commitment allocation missing.')

@dataclass(frozen=True)
class ExternalLimit:
    """A quantity ceiling attested by the trusted local caller for this scope."""

    account: str
    asset: str
    maximum_quantity: int
    evidence: Evidence

    def __post_init__(self) -> None:
        _label(self.account, 'account')
        _label(self.asset, 'asset')
        _quantity(self.maximum_quantity, minimum=0)
        _require(isinstance(self.evidence, Evidence), 'INVALID_INPUT', 'evidence')

class FactKind(Enum):
    REQUEST_CANCEL = 'CANCEL_REQUEST'
    CANCEL = 'CANCEL_CONFIRMED'
    FILL = 'FILL'
    EXIT = 'EXIT'

@dataclass(frozen=True)
class Fact:
    id: str
    commitment_id: str
    kind: FactKind
    occurred_at: datetime
    quantity: int = 0
    transferred: Allocation | None = None
    actual: Allocation | None = None
    supersedes: str | None = None
    competence: date | None = None
    discovered_at: datetime | None = None

    def __post_init__(self) -> None:
        _label(self.id, 'id')
        _label(self.commitment_id, 'commitment_id')
        _instant(self.occurred_at, 'occurred_at')
        _require(self.competence is None or type(self.competence) is date, 'INVALID_INPUT', 'competence')
        if self.discovered_at is not None:
            _instant(self.discovered_at, 'discovered_at')
            _require(_utc(self.discovered_at) >= _utc(self.occurred_at), 'INVALID_TIMESTAMP', self.id)
        _require(isinstance(self.kind, FactKind), 'INVALID_INPUT', 'kind')
        if self.supersedes is not None:
            _label(self.supersedes, 'supersedes')
        if self.kind in (FactKind.FILL, FactKind.EXIT):
            _quantity(self.quantity)
        else:
            _require(type(self.quantity) is int and self.quantity == 0 and self.actual is None,
                     'INVALID_INPUT', 'Cancellation does not contain executed quantity.')
        for value in (self.actual, self.transferred):
            _require(value is None or isinstance(value, Allocation), 'INVALID_INPUT', 'allocation')
        _require(self.kind is FactKind.FILL or self.transferred is None,
                 'INVALID_INPUT', 'Transfer is exclusive to FILL.')

@dataclass(frozen=True)
class CommitmentView:
    id: str
    asset: str
    operation_id: str
    original_quantity: int
    selected_quantity: int
    pending_quantity: int
    open_quantity: int
    pending: Allocation
    opened: Allocation
    cancellation_requested: bool
    cancelled: bool
    violations: tuple[str, ...]

@dataclass(frozen=True)
class FinancialView:
    account: str
    version: int
    financial: TreasurySnapshot
    commitments: tuple[CommitmentView, ...]
    journal: Journal
    policies: tuple[TaxPolicy, ...]
    margin_reference: MarginObservation
    reconciliation: Reconciliation

    def provision(self, month: date) -> MonthlyProvision:
        selected = next((policy for policy in self.policies if policy.month == month), None)
        _require(selected is not None, 'MISSING_TAX_POLICY', str(month))
        assert selected is not None
        return project_month(self.reconciliation, selected)

