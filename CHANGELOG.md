# Changelog

## 0.2.2

A Reddit reviewer reported that a blocked reserve or amend could not be retried with the same command id.

- A matching resend of a blocked reserve or amend now returns the same `BlockedAuthorization`.
- The duplicate path no longer answers a blocked command with a bare version number.
- The same command id with a different body still raises `EVENT_CONFLICT`.

## 0.2.1

Readability refactor requested after community review. Behavior, the public JSON schema, and deprecated Portuguese-key compatibility are unchanged.

- Settings, constants, and data classes live in their own modules, separate from processing.
- Public functions and helpers carry precise type hints. `mypy --strict` runs in project config and CI.
- Imports are at module top level.
- SQLite stays explicit. Queries are named, parameterized statements in `data_access.py`.

## 0.2.0

This version follows community feedback on Reddit.

### English codebase

- Renamed Portuguese identifiers, error codes, status values, log text, docstrings, comments, test names, and fixture paths to English.
- `prova_interativa.py` is now `interactive_proof.py`. Message fixtures live under `tests/fixtures/communication/`.
- The JSON message schema now uses English keys and protocol values (`plan_id`, `PLAN`, `buy`, `BRL/share`, and so on).
- Incoming packets that still use the previous Portuguese keys or values are accepted, normalized to English, and marked deprecated. See `DECISIONS.md`.
- Primary documentation is English. `README.pt-BR.md` remains the Portuguese README.

### Production pattern

Adopted, where it fits this local educational core:

- Money math stays in pure `Decimal` functions. Persistence receives the finished result. `FinancialStore.replay()` rebuilds an account from the append-only log and compares it with the stored checkpoint.
- Commitment history is append-only. Financial events record actor, previous state, and new state. Reservation and reconciliation links are written as new events instead of updating a commitment row. Versioned history is a query over that log.
- Duplicate packets are collapsed by session plus message hash inside a five-minute window, in addition to the existing message-id idempotency. The hash includes the message id so two distinct intents with the same sizing fields stay distinct.
- New tests kill a writer mid-transaction and recover, and run two concurrent writers against the same commitment under `BEGIN IMMEDIATE`.
- Expired or missing risk evidence is an explicit state (`valid`, `expired`, `missing`). A blocked reservation is recorded with that reason and does not create a live commitment.

The library still does not connect to a broker, send orders, or produce trading signals.

## 0.1.0

Initial public extraction of the deterministic STRATEGOS core.
