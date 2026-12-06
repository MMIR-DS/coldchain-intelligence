# Identity retention and deduplication contract

## Current behavior

The message identity ledger is intentionally separate from retention-managed raw and validated sensor readings. Retention does not delete message_identity.

- A replay whose logical identity and canonical payload match the ledger is treated as a duplicate, even after raw telemetry has been pruned.
- A replay with the same logical identity but a different canonical payload is quarantined as an identity collision when a stored fingerprint is available.
- Gateway receipt timestamps are excluded from the canonical comparison so a replay through a different gateway receipt time is not misclassified as a collision.
- Both SQLite and PostgreSQL use the same logical-identity and payload-comparison semantics.

## Upgrade boundary

The SQLite migration backfills message_identity from raw readings that still exist when migration 015 runs. For a pre-existing SQLite database, identities whose raw rows were already deleted before this migration cannot be reconstructed; the durable deduplication guarantee begins at migration time for new or backfilled identities.

PostgreSQL already had a durable message_identity table. The schema update adds payload fingerprints and backfills them from raw readings still retained at upgrade time. A legacy PostgreSQL identity with no recoverable raw payload remains a duplicate-only record: it can be recognized as a duplicate, but a historical payload collision cannot be reconstructed.

## Retention policy

Raw and validated readings may be pruned according to configured retention windows. The message_identity ledger is audit-critical deduplication state and must not be added to automatic retention policies. If identity ledger growth becomes material, introduce an explicit, reviewed deduplication horizon and coordinated backend behavior rather than silently deleting rows.
