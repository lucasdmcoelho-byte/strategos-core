# Design decisions

Notes on why the STRATEGOS core is built the way it is. They are based on the project's own decision log (`docs/DECISOES.md`) and progress log (`PROGRESSO.md`), written between 09/12/2026 and 22/12/2026. Source version: STRATEGOS M003 RC10.

## Decimal, not float

Money is stored and computed as `decimal.Decimal`. Binary floats cannot represent values like 0.10 exactly, and small errors accumulate across costs, allocations and reconciliations.

- Inputs must be `Decimal` and finite. Floats, `NaN` and infinities are rejected with `INVALID_INPUT`.
- Calculations run in a local `Decimal` context with 80 digits of precision, so results do not depend on the global context of the caller.
- Recorded amounts are in cents. Rounding is HALF_UP, applied to the accumulated value, and the fragments of one charge are summed before rounding.
- Display rounding (`display`) happens only at the end, never inside the calculation.

## Strict input validation

Immutable objects validate themselves when they are created. Prices must be positive, finite, on the tick grid and below a configured ceiling. Quantities must be strict integers (not booleans, not floats) and multiples of the lot. The code separates **required**, **admissible** and **selected** quantity, so a goal never silently overrides a risk or margin limit.

Unknown is not zero. When a cost, margin or result is unknown, the result is marked undetermined or pending instead of being filled with a guess.

## Why SQLite

The project chose SQLite with the standard-library `sqlite3` module (decision A002, 10/12/2026). It is local, needs no server, and gives atomic transactions and a single file that is easy to back up. The requirements were to preserve original messages, history, decimal values, references, idempotency and atomic transactions, and to support backup, restore and schema versioning.

- The calculator itself does not depend on the database. Persistence is a separate layer.
- Writes use `BEGIN IMMEDIATE`, which takes the write lock at the start of the transaction. Version, limits and validity are re-checked inside the same transaction as the reservation, so two concurrent requests cannot both use the last available capacity.
- Each account keeps a version number. A command carrying an old version or an old quote is rejected (`OBSOLETE_SNAPSHOT`, stale token).
- The database records an application id and a schema version. Opening or restoring a file with the wrong identity or version fails instead of migrating silently.
- Backups use the SQLite backup API and are checked with `PRAGMA quick_check` and `foreign_key_check`. A failed copy is deleted.
- Journal checkpoints are verified on replay, so tampering with stored history is detected.

## Idempotency and message validation

Messages between an assistant and STRATEGOS are structured JSON with a schema, an id, a session and timestamps.

- **Preview before apply.** A message is validated and previewed first. Applying requires explicit human authorization.
- **Idempotency.** Resending a message that was already applied returns `ALREADY_APPLIED` and changes nothing. Queries are recorded for idempotency without changing state. An exact duplicate packet in the same session inside a five-minute window is also a single record. The hash includes the message id, because two intents with the same sizing fields are distinct decisions.
- **Stale data.** A revision based on an older plan revision is rejected (`STALE_REVISION`). Late, expired or future-dated observations are flagged.
- **Conflicts.** Reusing an id with different content is `EVENT_CONFLICT`. A batch containing a conflict is not applied at all.

## English wire format

Community feedback asked for English identifiers so a traceback is readable to anyone reviewing a Python risk engine. Code, error codes, and the canonical JSON schema are English.

The previous Portuguese keys (`plano_id`, `tipo`, `dados`, `PLANO`, `compra`, `BRL/acao`, and the rest of that vocabulary) remain accepted. `wire.normalize` translates them to English before schema validation and emits a `DeprecationWarning`. New messages should use the English keys. Exports are English.

This is the least breaking path: old fixtures and callers keep working, and the stored canonical form is English.

## Append-only audit and replay

Money calculation stays in pure functions. Persistence appends an event with the actor, the previous state, and the new state. Reservation amendments and reconciliation links are new events; commitment rows are not updated in place. `FinancialStore.replay()` rebuilds the account from the log and compares the result with the checkpoint.

Expired or missing risk evidence is `expired` or `missing`, not a silent assumption. A reservation that cannot proceed for that reason is recorded as a blocked event with the reason, and no live commitment is created.

- **Originals are kept.** Corrections are new records that point to the original. The original message is never overwritten.

## What this version did not change

The core still does not connect to a broker, send orders, or produce signals. Human authorization is still required before a preview is applied.

## What went wrong and was fixed

- **Contradictory reported net results (10/12/2026, stage 06.3).** A reported net result that was incompatible with the gross result and the known costs could be accepted. After the fix, such a report waits for reconciliation and does not affect the consolidated result.
- **Snapshots without valid historical continuity (10/12/2026, stage 06.3).** Adjustments could be applied without checking that the snapshots formed a continuous history. The fix requires verifiable continuity between histories before an adjustment is accepted.
- **Partial failure between journals (stage 06.4).** A failure injected between the operational write and the financial write had to leave neither half applied. Both writes now happen in one transaction, and recovery after a crash is idempotent.
- **Corrected exit price releasing a commitment twice.** A correction of an exit price recalculates the loss without releasing the commitment a second time.
- **Expiration fixture.** The first integrated run found a test fixture whose validity was equal to the observed instant. It was corrected before the coverage subtests.

## What this core does not claim

The tests are engineering tests. They show that the code follows its specification. They are not evidence of trading performance, and this repository makes no profitability claim.
