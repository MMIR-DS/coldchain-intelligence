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

-- Effective read models select the latest append-only correction without rewriting base rows.
CREATE VIEW IF NOT EXISTS v_excursion_lot_exposures_effective AS
SELECT e.exposure_id, e.excursion_id, e.lot_id, e.zone_id,
       COALESCE(r.quantity_exposed, e.quantity_exposed) AS quantity_exposed,
       COALESCE(r.unit, e.unit) AS unit,
       COALESCE(r.exposure_start, e.exposure_start) AS exposure_start,
       COALESCE(r.exposure_end, e.exposure_end) AS exposure_end,
       COALESCE(r.quantity_time_hours, e.quantity_time_hours) AS quantity_time_hours,
       COALESCE(r.calc_version, e.calc_version) AS calc_version,
       CASE WHEN r.revision IS NOT NULL THEN r.known_at ELSE e.known_at END AS known_at,
       COALESCE(r.revision, 1) AS revision
FROM excursion_lot_exposures e
LEFT JOIN excursion_lot_exposure_revisions r
  ON r.exposure_id=e.exposure_id
 AND r.revision=(SELECT MAX(r2.revision)
                 FROM excursion_lot_exposure_revisions r2
                 WHERE r2.exposure_id=e.exposure_id);

CREATE VIEW IF NOT EXISTS v_business_impact_records_effective AS
SELECT i.impact_id, i.excursion_id, i.lot_id, i.disposition_id,
       i.impact_type,
       COALESCE(r.amount_minor, i.amount_minor) AS amount_minor,
       COALESCE(r.currency, i.currency) AS currency,
       i.evidence_class, i.model_version,
       COALESCE(r.assumptions_json, i.assumptions_json) AS assumptions_json,
       COALESCE(r.cost_ref, i.cost_ref) AS cost_ref,
       i.exposure_ref,
       COALESCE(r.recorded_at, i.calculated_at) AS calculated_at,
       COALESCE(r.revision, 1) AS revision
FROM business_impact_records i
LEFT JOIN business_impact_revisions r
  ON r.impact_id=i.impact_id
 AND r.revision=(SELECT MAX(r2.revision)
                 FROM business_impact_revisions r2
                 WHERE r2.impact_id=i.impact_id);
