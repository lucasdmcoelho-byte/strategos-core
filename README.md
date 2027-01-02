# STRATEGOS Core

**Deterministic, auditable financial math for decision support.**

> AI can organize intent, but financial math must be deterministic and auditable.

STRATEGOS is a local Python application for financial decision support, written by Lucas Coelho. An assistant (a person, or an AI) can propose plans, scenarios and observations as structured messages. STRATEGOS validates those messages, does the money math with exact decimal arithmetic, keeps a versioned history in SQLite, and refuses anything stale, contradictory or unauthorized. The human stays in charge of every decision.

This repository is the **deterministic core** of STRATEGOS, extracted for review, with an optional local web interface. It has no broker connection and no trading strategy.

[Leia em português](README.pt-BR.md)

## Demo

[![Animated preview of the STRATEGOS demo — click to watch the full video](docs/demo.gif)](https://github.com/lucasdmcoelho-byte/strategos-core/raw/main/docs/demo.mp4)

The demo shows STRATEGOS checking risk limits, validating plans, and recording decisions. The data is synthetic, and the system does not send orders.

## Why it exists

Language models are good at reading context and organizing intent. They are not a reliable place to compute money. Floating-point rounding, silently accepted bad input, duplicated messages and lost history are exactly the failures you cannot afford in a financial record.

STRATEGOS draws a hard line:

- **Intent** can come from anywhere, including an AI.
- **Numbers** are computed by ordinary, deterministic code that anyone can read, test and audit.
- **Decisions** are made and authorized by a person.

## Architecture

```mermaid
flowchart LR
    A[Person or AI assistant<br/>proposes intent] -->|structured JSON message| B[Message validation<br/>communication.py]
    B -->|preview, then human authorization| C[Operations journal<br/>operations.py / radar.py]
    C --> D[Deterministic math core<br/>Decimal, finite checks<br/>calculation.py]
    C --> E[Treasury<br/>exposure, margin, commitments<br/>treasury.py]
    E --> F[Planning<br/>possibility matrix<br/>remaining goal<br/>distribution]
    C --> G[(SQLite<br/>named statements<br/>data_access.py)]
    E --> G
    H[Reconciliation<br/>costs, results, tax provision] --> G
    D --> I[Person decides<br/>and executes]
    F --> I
```

## Features

- **Exact decimal math.** All money values are `decimal.Decimal`. Floats, `NaN` and infinities are rejected at the boundary. Prices must sit on the instrument's tick grid and quantities on its lot grid.
- **Five calculation modes.** By quantity, by objective (quantity needed to reach a net goal), by displacement, by risk, and by capital (required vs. admissible vs. selected quantity).
- **Structured-message validation.** Messages follow a JSON schema with English keys. Portuguese keys from the previous edition are still accepted and deprecated. The same message sent twice is recognized as already applied (idempotent). A revision based on an outdated version is rejected (`STALE_REVISION`). The same id with different content is a conflict (`EVENT_CONFLICT`). A batch that fails is rolled back whole.
- **Treasury.** Exposure, margin, commitments and consumed losses, with evidence that carries source, time and validity. Missing or expired evidence blocks new commitments instead of assuming a value.
- **Planning.** Possibility matrix (ideal, conservative and adverse projections per scenario), remaining daily goal, and an equal split of the goal across eligible assets, with the remainder in cents.
- **Reconciliation.** Recorded movements, charges and reported results, with proportional cost allocation and cent rounding. A reported net result that contradicts known gross and costs stays pending instead of being accepted.
- **Corrections to closed postings.** A closed journal entry cannot be replaced in place: append a linked `Reversal`, reverse dependent postings first, then append the corrected entry separately. Existing journal history remains replayable.
- **SQLite persistence.** Writes run inside `BEGIN IMMEDIATE` transactions with a 15-second busy timeout and version checks, so concurrent writers cannot both take the last available slot. Financial events and checkpoints reject `UPDATE` and `DELETE` at the database layer. History is replayed from the journal, checkpoints detect tampering, and backups are verified with `quick_check` and `foreign_key_check`.

## Quick start

Requires Python 3.11 or newer. No third-party dependencies.

```bash
git clone https://github.com/lucasdmcoelho-byte/strategos-core.git
cd strategos-core
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e .

PYTHONPATH=src python examples/demo.py
```

The demo uses synthetic data only. It shows the math core rejecting bad input, the message protocol handling duplicates, stale revisions and conflicts, and the planning views backed by SQLite.

## Local web interface

After installing the package, start the browser interface on loopback:

```bash
python -m strategos.ui
```

Open `http://127.0.0.1:8765` in your browser. The interface exposes the five deterministic calculation modes and runs without additional dependencies. It binds only to the local machine, does not save form inputs, and cannot connect to brokers or send orders. Stop it with `Ctrl+C`.

## Tests

```bash
PYTHONPATH=src:tests python -m unittest discover -s tests -v
```

The suite is the original test suite of these modules, with synthetic fixtures. GitHub Actions runs `mypy --strict` and the tests on Python 3.11, 3.12 and 3.13.

```bash
pip install -e ".[dev]"
python -m mypy --strict src/strategos
```

The CI quality job also checks the CRAP score (maximum 50 for functions changed in production modules) and runs Mutmut on the treasury timeline calculation (minimum mutation score 75%). The mutation check is intentionally scoped; StrykerJS does not support Python.

## Project layout

```
src/strategos/
  settings.py              app ids, versions, limits, and other constants
  data_access.py           named, parameterized SQLite statements
  codec.py                 journal wire encoding
  json_types.py            checked accessors for decoded JSON
  calculation_types.py     calculation records and input validators
  calculation.py           deterministic math (quantity, objective, risk, capital)
  __init__.py              public calculation API
  ui.py, ui.html           optional local web interface and calculation endpoint
  calculation_transfer_types.py, calculation_transfer.py
                           local profiles and calculation requests
  communication_types.py, communication.py
                           message records, validation, and session state
  *.schema.json            message schemas
  radar.py, operations.py  planning and operations journals on SQLite
  treasury_types.py, treasury.py
                           treasury records and exposure/margin projections
  store_types.py, treasury_store.py
                           financial journal records, versioning, backup/restore
  reconciliation_types.py, reconciliation.py
                           movements, charges, reported results
  tax_types.py, tax_provision.py
                           managerial tax provision
  tariff_types.py, tariff_profile.py
                           documented fee estimates
  integration_types.py, treasury_integration.py
                           treasury + operations bridge and planning views
  battle_trail.py, geometry_protocol.py, participation.py, desktop_adapter.py, interactive_proof.py
                           supporting modules kept because the core depends on them
  wire.py                  English wire format and deprecated Portuguese-key compatibility
tests/                     unit tests and synthetic message fixtures
examples/demo.py           runnable demo
DECISIONS.md               design decisions and fixes
CHANGELOG.md               version history
```

## Project status

- **Engineering-tested.** The modules here pass their unit tests, including rollback, restart, concurrency and backup checks.
- **Not a trading system.** It does not connect to a broker, send orders or generate buy/sell signals.
- **No profitability claims.** Nothing in this repository demonstrates or claims a financial edge. Passing tests show that the code behaves as specified, not that any strategy makes money.
- **Not approved for real capital.** The original project records real-capital use as not homologated.
- **Extracted edition.** Interface, broker integrations and strategy research were left out on purpose. Code, error codes, and the canonical message schema are in English.

See [DECISIONS.md](DECISIONS.md) for the reasoning behind the main choices.

## License

MIT. See [LICENSE](LICENSE).

## Author

Lucas Coelho — Belém, Brazil
