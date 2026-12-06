-- Stage 2: identity collision observability, excursion merge lineage, and
-- append-only correction ledgers for exposure and impact snapshots.
ALTER TABLE ingestion_metrics
    ADD COLUMN identity_collisions INTEGER NOT NULL DEFAULT 0;

ALTER TABLE excursion_events
    ADD COLUMN merged_into TEXT;

CREATE TABLE IF NOT EXISTS excursion_lot_exposure_revisions (
    revision_id         TEXT PRIMARY KEY,
    exposure_id        TEXT NOT NULL REFERENCES excursion_lot_exposures(exposure_id),
    revision            INTEGER NOT NULL,
    quantity_exposed    REAL NOT NULL,
    unit                TEXT NOT NULL,
    exposure_start      TEXT NOT NULL,
    exposure_end        TEXT NOT NULL,
    quantity_time_hours REAL NOT NULL,
    calc_version        TEXT NOT NULL,
    known_at            TEXT,
    correction_reason   TEXT NOT NULL,
    recorded_at         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE(exposure_id, revision)
);

CREATE TABLE IF NOT EXISTS business_impact_revisions (
    revision_id         TEXT PRIMARY KEY,
    impact_id           TEXT NOT NULL REFERENCES business_impact_records(impact_id),
    revision            INTEGER NOT NULL,
    amount_minor        INTEGER NOT NULL,
    currency            TEXT NOT NULL DEFAULT 'USD',
    assumptions_json    TEXT,
    cost_ref            TEXT,
    correction_reason   TEXT NOT NULL,
    recorded_at         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE(impact_id, revision)
);

CREATE TRIGGER IF NOT EXISTS trg_exposure_revisions_update_block
BEFORE UPDATE ON excursion_lot_exposure_revisions
FOR EACH ROW BEGIN
  SELECT RAISE(ABORT, 'exposure revision ledger is append-only');
END;
CREATE TRIGGER IF NOT EXISTS trg_exposure_revisions_delete_block
BEFORE DELETE ON excursion_lot_exposure_revisions
FOR EACH ROW BEGIN
  SELECT RAISE(ABORT, 'exposure revision ledger is append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_impact_revisions_update_block
BEFORE UPDATE ON business_impact_revisions
FOR EACH ROW BEGIN
  SELECT RAISE(ABORT, 'impact revision ledger is append-only');
END;
CREATE TRIGGER IF NOT EXISTS trg_impact_revisions_delete_block
BEFORE DELETE ON business_impact_revisions
FOR EACH ROW BEGIN
  SELECT RAISE(ABORT, 'impact revision ledger is append-only');
END;

INSERT OR IGNORE INTO schema_migrations (version, description)
VALUES ('013_stage_2_business_correctness',
        'Stage 2: excursion merge lineage, collision metric, append-only correction ledgers');
