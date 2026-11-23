CREATE TABLE IF NOT EXISTS loss_verifications (
    verification_id   TEXT PRIMARY KEY,
    disposition_id    TEXT NOT NULL,
    verified_at       TEXT NOT NULL,
    verified_by       TEXT NOT NULL,
    method            TEXT NOT NULL DEFAULT 'manual',
    document_ref      TEXT,
    notes             TEXT,
    UNIQUE(disposition_id)
);
INSERT OR IGNORE INTO schema_migrations (version, description)
VALUES ('003_loss_verifications', 'Verified actual-loss evidence table');
