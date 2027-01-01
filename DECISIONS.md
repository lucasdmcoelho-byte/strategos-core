# Design decisions

Notes on why the STRATEGOS core is built the way it is. They are based on the project's own decision log (`docs/DECISOES.md`) and progress log (`PROGRESSO.md`), written between 09/12/2026 and 22/12/2026. Source version: STRATEGOS M003 RC10.

## Decimal, not float

Money is stored and computed as `decimal.Decimal`. Binary floats cannot represent values like 0.10 exactly, and small errors accumulate across costs, allocations and reconciliations.

- Inputs must be `Decimal` and finite. Floats, `NaN` and infinities are rejected with `ENTRADA_INVALIDA`.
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
- Each account keeps a version number. A command carrying an old version or an old quote is rejected (`SNAPSHOT_OBSOLETO`, stale token).
- The database records an application id and a schema version. Opening or restoring a file with the wrong identity or version fails instead of migrating silently.
- Backups use the SQLite backup API and are checked with `PRAGMA quick_check` and `foreign_key_check`. A failed copy is deleted.
- Journal checkpoints are verified on replay, so tampering with stored history is detected.

## Idempotency and message validation

Messages between an assistant and STRATEGOS are structured JSON with a schema, an id, a session and timestamps.

- **Preview before apply.** A message is validated and previewed first. Applying requires explicit human authorization.
- **Idempotency.** Resending a message that was already applied returns `JA_APLICADO` and changes nothing. Queries are recorded for idempotency without changing state.
- **Stale data.** A revision based on an older plan revision is rejected (`STALE_REVISION`). Late, expired or future-dated observations are flagged.
- **Conflicts.** Reusing an id with different content is `CONFLITO_DE_EVENTO`. A batch containing a conflict is not applied at all.
- **Originals are kept.** Corrections are new records that point to the original. The original message is never overwritten.

## What went wrong and was fixed

- **Contradictory reported net results (10/12/2026, stage 06.3).** A reported net result that was incompatible with the gross result and the known costs could be accepted. After the fix, such a report waits for reconciliation and does not affect the consolidated result. The decision log (A007) records: "Um relato líquido incompatível com bruto e custos conhecidos aguarda conciliação."
- **Snapshots without valid historical continuity (10/12/2026, stage 06.3).** Adjustments could be applied without checking that the snapshots formed a continuous history. The fix requires verifiable continuity between histories before an adjustment is accepted (A007: "ajustes exigem continuidade verificável entre os históricos").
- **Partial failure between journals (stage 06.4).** A failure injected between the operational write and the financial write had to leave neither half applied. Both writes now happen in one transaction, and recovery after a crash is idempotent.
- **Corrected exit price releasing a commitment twice.** A correction of an exit price recalculates the loss without releasing the commitment a second time.
- **Expiration fixture.** The first integrated run found a test fixture whose validity was equal to the observed instant. It was corrected before the coverage subtests.

## What this core does not claim

The tests are engineering tests. They show that the code follows its specification. They are not evidence of trading performance, and this repository makes no profitability claim.
