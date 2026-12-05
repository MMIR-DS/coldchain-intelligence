-- Enforce the documented append-only business impact ledger on upgraded SQLite DBs.
CREATE TRIGGER IF NOT EXISTS trg_impacts_update_block
BEFORE UPDATE ON business_impact_records
FOR EACH ROW BEGIN
  SELECT RAISE(ABORT, 'business_impact_records is append-only');
END;

INSERT OR IGNORE INTO schema_migrations (version, description)
VALUES ('012_audit_integrity_fixes', 'Audit integrity fixes: immutable business impact updates');
