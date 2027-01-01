# STRATEGOS Core

**Deterministic, auditable financial math for decision support.**

> AI can organize intent, but financial math must be deterministic and auditable.

STRATEGOS is a local Python application for financial decision support, written by Lucas Coelho. An assistant (a person, or an AI) can propose plans, scenarios and observations as structured messages. STRATEGOS validates those messages, does the money math with exact decimal arithmetic, keeps a versioned history in SQLite, and refuses anything stale, contradictory or unauthorized. The human stays in charge of every decision.

This repository is the **deterministic core** of STRATEGOS, extracted for review. It has no graphical interface, no broker connection and no trading strategy.

[Leia em português](README.pt-BR.md)

## Demo

[![Prévia animada da demo do STRATEGOS — clique para assistir ao vídeo completo](docs/demo.gif)](https://github.com/lucasdmcoelho-byte/strategos-core/raw/main/docs/demo.mp4)

A demonstração mostra o STRATEGOS conferindo limites de risco, validando planos e registrando decisões; os dados são sintéticos e o sistema não envia ordens.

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
    C --> D[Deterministic math core<br/>Decimal, finite checks<br/>__init__.py]
    C --> E[Treasury<br/>exposure, margin, commitments<br/>treasury*.py]
    E --> F[Planning<br/>Matriz de Possibilidades<br/>Meta Restante<br/>Distribuição]
    C --> G[(SQLite<br/>BEGIN IMMEDIATE<br/>versioning, backups)]
    E --> G
    H[Reconciliation<br/>costs, results, tax provision] --> G
    D --> I[Person decides<br/>and executes]
    F --> I
```

## Features

- **Exact decimal math.** All money values are `decimal.Decimal`. Floats, `NaN` and infinities are rejected at the boundary. Prices must sit on the instrument's tick grid and quantities on its lot grid.
- **Five calculation modes.** By quantity, by objective (quantity needed to reach a net goal), by displacement, by risk, and by capital (required vs. admissible vs. selected quantity).
- **Structured-message validation.** Messages follow a JSON schema. The same message sent twice is recognized as already applied (idempotent). A revision based on an outdated version is rejected (`STALE_REVISION`). The same id with different content is a conflict (`CONFLITO_DE_EVENTO`). A batch that fails is rolled back whole.
- **Treasury.** Exposure, margin, commitments and consumed losses, with evidence that carries source, time and validity. Missing or expired evidence blocks new commitments instead of assuming a value.
- **Planning.** *Matriz de Possibilidades* (ideal, conservative and adverse projections per scenario), *Meta Restante* (remaining daily goal) and *Distribuição de Objetivos* (equal split of the goal across eligible assets, remainder in cents).
- **Reconciliation.** Recorded movements, charges and reported results, with proportional cost allocation and cent rounding. A reported net result that contradicts known gross and costs stays pending instead of being accepted.
- **SQLite persistence.** Writes run inside `BEGIN IMMEDIATE` transactions with version checks, so concurrent writers cannot both take the last available slot. History is replayed from the journal, checkpoints detect tampering, and backups are verified with `quick_check` and `foreign_key_check`.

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

## Tests

```bash
PYTHONPATH=src:tests python -m unittest discover -s tests -v
```

The suite is the original test suite of these modules, with synthetic fixtures. GitHub Actions runs it on Python 3.11, 3.12 and 3.13.

## Project layout

```
src/strategos/
  __init__.py              deterministic math core
  calculation_transfer.py  calculation requests and local profiles
  communication.py         structured-message validation and session state
  *.schema.json            message schemas
  operations.py, radar.py  operations journal on SQLite
  treasury.py              treasury domain: exposure, margin, commitments
  treasury_store.py        SQLite financial journal, versioning, backup/restore
  treasury_integration.py  treasury + operations, planning views
  reconciliation.py        movements, charges, reported results
  tax_provision.py         managerial tax provision
  tariff_profile.py        documented fee estimates
  battle_trail.py, geometry_protocol.py, participation.py, desktop_adapter.py, prova_interativa.py
                           supporting modules kept because the core depends on them
tests/                     original unit tests and synthetic message fixtures
examples/demo.py           runnable demo
DECISIONS.md               design decisions and fixes
```

## Project status

- **Engineering-tested.** The modules here pass their unit tests, including rollback, restart, concurrency and backup checks.
- **Not a trading system.** It does not connect to a broker, send orders or generate buy/sell signals.
- **No profitability claims.** Nothing in this repository demonstrates or claims a financial edge. Passing tests show that the code behaves as specified, not that any strategy makes money.
- **Not approved for real capital.** The original project records real-capital use as not homologated.
- **Extracted edition.** Interface, broker integrations and strategy research were left out on purpose. Some identifiers and messages are in Portuguese, as in the original code.

See [DECISIONS.md](DECISIONS.md) for the reasoning behind the main choices.

## License

MIT. See [LICENSE](LICENSE).

## Author

Lucas Coelho — Belém, Brazil
