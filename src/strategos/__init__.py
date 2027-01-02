"""Pure, deterministic, synthetic-policy-compatible calculation core."""

from .calculation import (
    by_capital as by_capital,
    by_displacement as by_displacement,
    by_objective as by_objective,
    by_quantity as by_quantity,
    by_risk as by_risk,
    display as display,
    validate_new_entry as validate_new_entry,
)
from .calculation_types import (
    CalculationError as CalculationError,
    CapitalResult as CapitalResult,
    Config as Config,
    Costs as Costs,
    DisplacementResult as DisplacementResult,
    FixedProvision as FixedProvision,
    ObjectiveResult as ObjectiveResult,
    ProjectedProvision as ProjectedProvision,
    Result as Result,
    RiskResult as RiskResult,
    Scenario as Scenario,
    _decimal as _decimal,
    _price as _price,
)
from .settings import CONTEXT as CONTEXT, SCHEMA_VERSION as SCHEMA_VERSION

__all__ = [
    'CONTEXT', 'SCHEMA_VERSION', 'CalculationError', 'CapitalResult', 'Config', 'Costs',
    'DisplacementResult', 'FixedProvision', 'ObjectiveResult', 'ProjectedProvision', 'Result',
    'RiskResult', 'Scenario', 'by_capital', 'by_displacement', 'by_objective', 'by_quantity',
    'by_risk', 'display', 'validate_new_entry',
]
