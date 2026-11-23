# Outbox Recovery Hardening Plan (Sprint A.1)

| Finding | Root cause | Fix |
|---------|------------|-----|
| A Stuck PROCESSING | Select excludes PROCESSING; no lease expiry | Select expired PROCESSING; claim_token fencing |
| B Wrong recovery ts | `last_event_ts or activated_at` | Prefer activated_at, then original outbox occurred_at; never invent |
| C Silent payload conflict | INSERT OR IGNORE | Compare immutable payload; CONFLICT status |
| D Open excursion 0 links | `n_links > 0` required | Classify RECOVERABLE / STALE / PENDING / AMBIGUOUS |
