-- Optional knowledge cutoff stored with exposure rows
-- SQLite cannot ADD COLUMN IF NOT EXISTS portably; use try in runner / PRAGMA in app.
INSERT OR IGNORE INTO schema_migrations (version, description)
VALUES ('005_p1_exposure_known_at', 'marker: known_at on exposures applied in app init if needed');
