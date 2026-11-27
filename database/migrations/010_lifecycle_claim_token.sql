-- Explicit lease ownership, separate from diagnostic error text.
ALTER TABLE alarm_lifecycle_outbox ADD COLUMN claim_token TEXT;

INSERT OR IGNORE INTO schema_migrations (version, description)
VALUES ('010_lifecycle_claim_token', 'Explicit alarm lifecycle lease ownership');
