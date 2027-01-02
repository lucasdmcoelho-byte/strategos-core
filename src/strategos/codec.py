"""Canonical wire encoding for journal records. No SQL and no authorization."""

from dataclasses import fields, is_dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
from fractions import Fraction
import json
from collections.abc import Callable
from typing import TypeAlias, cast
from zoneinfo import ZoneInfo

from .reconciliation_types import Charge as Charge, CostComponent as CostComponent, Movement as Movement, MovementKind as MovementKind, PositionKey as PositionKey, Report as Report, Reversal as Reversal, ResultBase as ResultBase, Stamp as Stamp
from .store_types import ExternalLimit as ExternalLimit, Fact as Fact, FactKind as FactKind, Terms as Terms
from .tax_types import TaxEvidence as TaxEvidence, TaxPolicy as TaxPolicy
from .treasury_types import (
    Allocation as Allocation,
    Coverage as Coverage,
    Evidence as Evidence,
    MarginBasis as MarginBasis,
    MarginObservation as MarginObservation,
    MoneyObservation as MoneyObservation,
    SessionConfig as SessionConfig,
    Verification as Verification,
)

WireScalar: TypeAlias = None | bool | int | float | str
WireValue: TypeAlias = WireScalar | list['WireValue'] | dict[str, 'WireValue']

_RECORDS = {cls.__name__: cls for cls in (
    Allocation, Coverage, Evidence, MarginObservation, MoneyObservation, SessionConfig, Terms,
    ExternalLimit, Fact, Stamp, PositionKey, Reversal, Movement, CostComponent, Charge, Report, TaxEvidence, TaxPolicy,
)}
_ENUMS = {cls.__name__: cls for cls in (MarginBasis, Verification, FactKind, MovementKind, ResultBase)}


def _wire(value: object) -> WireValue:
    if isinstance(value, tuple):
        return [_wire(item) for item in value]
    if is_dataclass(value) and not isinstance(value, type):
        return {'type': type(value).__name__, 'value': {field.name: _wire(getattr(value, field.name))
                                                        for field in fields(value)}}
    if isinstance(value, ZoneInfo):
        return {'type': 'ZoneInfo', 'value': value.key}
    if isinstance(value, timezone):
        offset = value.utcoffset(None)
        if offset is None:
            raise ValueError('timezone offset')
        micros = ((offset.days * 86400 + offset.seconds) * 10**6 + offset.microseconds)
        return {'type': 'timezone', 'value': micros}
    if isinstance(value, Enum):
        return {'type': type(value).__name__, 'value': value.value}
    if isinstance(value, (datetime, date)):
        return {'type': type(value).__name__, 'value': value.isoformat()}
    if isinstance(value, Decimal):
        return {'type': 'Decimal', 'value': str(value)}
    if isinstance(value, Fraction):
        return {'type': 'Fraction', 'value': [value.numerator, value.denominator]}
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    raise TypeError(f'unsupported wire value: {type(value).__name__}')


def _construct(tag: str, values: dict[str, object]) -> object:
    constructor = cast(Callable[..., object], _RECORDS[tag])
    return constructor(**values)


def _read_wire(value: WireValue) -> object:
    if isinstance(value, list):
        return tuple(_read_wire(item) for item in value)
    if not isinstance(value, dict):
        return value
    tag = value['type']
    content = value['value']
    if not isinstance(tag, str):
        raise TypeError('wire tag')
    if tag in _RECORDS:
        if not isinstance(content, dict):
            raise TypeError(tag)
        restored = {key: _read_wire(item) for key, item in content.items()}
        return _construct(tag, restored)
    if tag == 'timezone':
        if not isinstance(content, int):
            raise TypeError('timezone')
        return timezone(timedelta(microseconds=content))
    if tag == 'Fraction':
        if not isinstance(content, list) or len(content) != 2:
            raise TypeError('Fraction')
        numerator, denominator = content
        if not isinstance(numerator, int) or not isinstance(denominator, int):
            raise TypeError('Fraction')
        return Fraction(numerator, denominator)
    if tag in _ENUMS:
        return _ENUMS[tag](content)
    if tag == 'ZoneInfo':
        if not isinstance(content, str):
            raise TypeError(tag)
        return ZoneInfo(content)
    if tag == 'datetime':
        if not isinstance(content, str):
            raise TypeError(tag)
        return datetime.fromisoformat(content)
    if tag == 'date':
        if not isinstance(content, str):
            raise TypeError(tag)
        return date.fromisoformat(content)
    if tag == 'Decimal':
        if not isinstance(content, str):
            raise TypeError(tag)
        return Decimal(content)
    raise KeyError(tag)


def _dump(value: object) -> str:
    return json.dumps(_wire(value), ensure_ascii=True, separators=(',', ':'), sort_keys=True)
