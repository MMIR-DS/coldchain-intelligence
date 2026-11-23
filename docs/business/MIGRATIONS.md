# Schema migration strategy

## Approach
- Smallest reliable runner: `database/migrate.py`
- Versions stored in `schema_migrations`
- Migration SQL files in `database/migrations/*.sql` (append-only; do not edit applied files)
- Business objects primarily defined in `schema_business.sql` with `CREATE IF NOT EXISTS`

## Rules
1. Never destroy existing data in migrations
2. Never rewrite an already-shipped migration file
3. Seed/demo data stays in `_seed_business_demo`, not in migrations
4. Rollback is **not** automated — document manual recovery if needed

## Apply
```python
from database.migrate import migrate_sqlite
migrate_sqlite("data/coldchain.db")
```

`Database()` initialization also runs the runner after core schema.
