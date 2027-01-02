"""Shared settings and constants. Processing modules import these values."""

from datetime import timedelta
from decimal import Context, Decimal, ROUND_HALF_UP
from pathlib import Path

SCHEMA_VERSION = 'strategos.core/1.0'
CONTEXT = Context(prec=80, rounding=ROUND_HALF_UP, Emin=-999, Emax=999)

ZERO = Decimal(0)
INTERNAL_EXPOSURE_MULTIPLIER = 4

CALCULATION_ID_MAX = 200
CALCULATION_QUANTITY_MAX = 10**12
DECIMAL_DIGIT_LIMIT = 18
DECIMAL_EXPONENT_MIN = -8
DECIMAL_EXPONENT_MAX = 12
DECIMAL_ADJUSTED_MAX = 17

WIRE_VERSION = 'strategos/1'
RADAR_VERSION = 'strategos/1.1'
OPERATIONS_VERSION = 'strategos/1.2'
GEOMETRY_VERSION = 'strategos/1.3'
IDEMPOTENCY_WINDOW = timedelta(minutes=5)

FINANCIAL_APP_ID = 0x53544631
FINANCIAL_SCHEMA_VERSION = 2
SQLITE_BUSY_TIMEOUT_SECONDS = 15

RADAR_APP_ID = 0x53545247
RADAR_SCHEMA_VERSION = 2
DEFAULT_DATABASE = Path('data/strategos.db')
UNIVERSE = tuple(
    'VALE3 B3SA3 HAPV3 MOVI3 BOVA11 SMAL11 ABEV3 WEGE3 CYRE3 ITUB4 BBDC4 '
    'BBAS3 PRIO3 AXIA3 SBSP3 EMBJ3 RENT3 BPAC11 MGLU3 LREN3 PETR4'.split()
)

INTEGRATED_SCHEMA_VERSION = 7
TRAIL_FORMAT = 'strategos/trail-query/1'

TARIFF_CENT = Decimal('.01')
TARIFF_MICRO = Decimal('.000001')
TARIFF_PRODUCTS = ('share', 'etf')
REFERENCE_PRODUCTS = dict.fromkeys(
    ('VALE3', 'PETR4', 'MGLU3', 'RENT3', 'B3SA3', 'HAPV3', 'MOVI3', 'ABEV3', 'WEGE3',
     'CYRE3', 'ITUB4', 'BBDC4', 'BBAS3', 'PRIO3', 'AXIA3', 'SBSP3', 'EMBJ3', 'LREN3'),
    'share',
) | dict.fromkeys(('BOVA11', 'SMAL11'), 'etf') | {'BPAC11': 'unit'}
