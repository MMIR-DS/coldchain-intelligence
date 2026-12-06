-- Business layer for PostgreSQL / Timescale (parity with schema_business.sql)
-- Applied after schema_postgres.sql. No FX tables.

CREATE TABLE IF NOT EXISTS schema_migrations (
    version     TEXT PRIMARY KEY,
    applied_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    description TEXT
);

INSERT INTO schema_migrations (version, description) VALUES
    ('pg-business-1.0', 'Business inventory/impact tables')
ON CONFLICT (version) DO NOTHING;

CREATE TABLE IF NOT EXISTS sites (
    site_id     TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    currency    TEXT NOT NULL DEFAULT 'USD',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS products (
    product_id      TEXT PRIMARY KEY,
    sku             TEXT NOT NULL UNIQUE,
    name            TEXT NOT NULL,
    base_unit       TEXT NOT NULL DEFAULT 'kg',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS product_cost_history (
    cost_id         BIGSERIAL PRIMARY KEY,
    product_id      TEXT NOT NULL REFERENCES products(product_id),
    unit_cost_minor INTEGER NOT NULL,
    currency        TEXT NOT NULL DEFAULT 'USD',
    valid_from      TIMESTAMPTZ NOT NULL,
    valid_to        TIMESTAMPTZ,
    UNIQUE(product_id, valid_from)
);

CREATE TABLE IF NOT EXISTS product_temperature_rules (
    rule_id         BIGSERIAL PRIMARY KEY,
    product_id      TEXT NOT NULL REFERENCES products(product_id),
    min_temp_c      DOUBLE PRECISION NOT NULL,
    max_temp_c      DOUBLE PRECISION NOT NULL,
    valid_from      TIMESTAMPTZ NOT NULL,
    valid_to        TIMESTAMPTZ,
    version         INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS product_lots (
    lot_id          TEXT PRIMARY KEY,
    product_id      TEXT NOT NULL REFERENCES products(product_id),
    site_id         TEXT REFERENCES sites(site_id),
    opened_at       TIMESTAMPTZ NOT NULL,
    status          TEXT NOT NULL DEFAULT 'open',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS inventory_movements (
    movement_id     TEXT PRIMARY KEY,
    lot_id          TEXT NOT NULL REFERENCES product_lots(lot_id),
    movement_type   TEXT NOT NULL,
    quantity        DOUBLE PRECISION NOT NULL CHECK (quantity > 0),
    unit            TEXT NOT NULL DEFAULT 'kg',
    from_zone_id    TEXT,
    to_zone_id      TEXT,
    occurred_at     TIMESTAMPTZ NOT NULL,
    recorded_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    external_ref    TEXT UNIQUE,
    is_reversal_of  TEXT REFERENCES inventory_movements(movement_id),
    notes           TEXT
);
CREATE INDEX IF NOT EXISTS idx_movements_lot_time ON inventory_movements(lot_id, occurred_at);

CREATE TABLE IF NOT EXISTS excursion_events (
    excursion_id    TEXT PRIMARY KEY,
    zone_id         TEXT NOT NULL,
    started_at      TIMESTAMPTZ NOT NULL,
    ended_at        TIMESTAMPTZ,
    severity        TEXT NOT NULL DEFAULT 'high',
    source_alarm_key TEXT,
    status          TEXT NOT NULL DEFAULT 'open',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE excursion_events ADD COLUMN IF NOT EXISTS merged_into TEXT;

CREATE TABLE IF NOT EXISTS excursion_lot_exposures (
    exposure_id         TEXT PRIMARY KEY,
    excursion_id        TEXT NOT NULL REFERENCES excursion_events(excursion_id),
    lot_id              TEXT NOT NULL REFERENCES product_lots(lot_id),
    zone_id             TEXT NOT NULL,
    quantity_exposed    DOUBLE PRECISION NOT NULL,
    unit                TEXT NOT NULL DEFAULT 'kg',
    exposure_start      TIMESTAMPTZ NOT NULL,
    exposure_end        TIMESTAMPTZ NOT NULL,
    quantity_time_hours DOUBLE PRECISION NOT NULL DEFAULT 0,
    calc_version        TEXT NOT NULL DEFAULT '1.0',
    known_at TIMESTAMPTZ,
    UNIQUE(excursion_id, lot_id, exposure_start)
);

CREATE TABLE IF NOT EXISTS product_dispositions (
    disposition_id  TEXT PRIMARY KEY,
    lot_id          TEXT NOT NULL REFERENCES product_lots(lot_id),
    excursion_id    TEXT REFERENCES excursion_events(excursion_id),
    quantity        DOUBLE PRECISION NOT NULL,
    unit            TEXT NOT NULL DEFAULT 'kg',
    decision_type   TEXT NOT NULL,
    decided_at      TIMESTAMPTZ NOT NULL,
    evidence_class  TEXT NOT NULL DEFAULT 'OBSERVED',
    notes           TEXT,
    actor           TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS business_impact_records (
    impact_id           TEXT PRIMARY KEY,
    excursion_id        TEXT REFERENCES excursion_events(excursion_id),
    lot_id              TEXT REFERENCES product_lots(lot_id),
    disposition_id      TEXT REFERENCES product_dispositions(disposition_id),
    impact_type         TEXT NOT NULL,
    amount_minor        INTEGER NOT NULL,
    currency            TEXT NOT NULL DEFAULT 'USD',
    evidence_class      TEXT NOT NULL,
    model_version       TEXT NOT NULL DEFAULT '1.0',
    assumptions_json    TEXT,
    cost_ref            TEXT,
    exposure_ref        TEXT,
    calculated_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS financial_assumptions (
    assumption_id   TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    version         TEXT NOT NULL,
    params_json     TEXT NOT NULL,
    valid_from      TIMESTAMPTZ NOT NULL,
    valid_to        TIMESTAMPTZ,
    UNIQUE(name, version)
);

CREATE TABLE IF NOT EXISTS energy_records (
    energy_id       TEXT PRIMARY KEY,
    site_id         TEXT REFERENCES sites(site_id),
    asset_id        TEXT,
    period_start    TIMESTAMPTZ NOT NULL,
    period_end      TIMESTAMPTZ NOT NULL,
    kwh             DOUBLE PRECISION NOT NULL CHECK (kwh >= 0),
    cost_minor      INTEGER,
    currency        TEXT DEFAULT 'USD',
    source          TEXT NOT NULL DEFAULT 'synthetic',
    notes           TEXT
);

CREATE TABLE IF NOT EXISTS response_actions (
    action_id       TEXT PRIMARY KEY,
    excursion_id    TEXT REFERENCES excursion_events(excursion_id),
    action_type     TEXT NOT NULL,
    occurred_at     TIMESTAMPTZ NOT NULL,
    actor           TEXT,
    notes           TEXT
);

CREATE TABLE IF NOT EXISTS loss_verifications (
    verification_id   TEXT PRIMARY KEY,
    disposition_id    TEXT NOT NULL REFERENCES product_dispositions(disposition_id),
    verified_at       TIMESTAMPTZ NOT NULL,
    verified_by       TEXT NOT NULL,
    method            TEXT NOT NULL DEFAULT 'manual',
    document_ref      TEXT,
    notes             TEXT,
    UNIQUE(disposition_id)
);


-- P1 financial protections (parity with SQLite triggers)
ALTER TABLE business_impact_records DROP CONSTRAINT IF EXISTS chk_impact_currency_usd;
ALTER TABLE business_impact_records ADD CONSTRAINT chk_impact_currency_usd
    CHECK (currency IS NULL OR currency = 'USD');
ALTER TABLE business_impact_records DROP CONSTRAINT IF EXISTS chk_impact_amount_nonneg;
ALTER TABLE business_impact_records ADD CONSTRAINT chk_impact_amount_nonneg
    CHECK (amount_minor >= 0);

ALTER TABLE energy_records DROP CONSTRAINT IF EXISTS chk_energy_currency_usd;
ALTER TABLE energy_records ADD CONSTRAINT chk_energy_currency_usd
    CHECK (currency IS NULL OR currency = 'USD');
ALTER TABLE energy_records DROP CONSTRAINT IF EXISTS chk_energy_kwh_nonneg;
ALTER TABLE energy_records ADD CONSTRAINT chk_energy_kwh_nonneg
    CHECK (kwh >= 0);

ALTER TABLE product_dispositions DROP CONSTRAINT IF EXISTS chk_disp_qty_positive;
ALTER TABLE product_dispositions ADD CONSTRAINT chk_disp_qty_positive
    CHECK (quantity > 0);

ALTER TABLE product_cost_history DROP CONSTRAINT IF EXISTS chk_cost_currency_usd;
ALTER TABLE product_cost_history ADD CONSTRAINT chk_cost_currency_usd
    CHECK (currency IS NULL OR currency = 'USD');

CREATE UNIQUE INDEX IF NOT EXISTS uq_impact_event
    ON business_impact_records (excursion_id, lot_id, impact_type)
    WHERE excursion_id IS NOT NULL AND lot_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_impact_disposition
    ON business_impact_records (disposition_id, impact_type)
    WHERE disposition_id IS NOT NULL;

-- PostgreSQL append-only protections.
CREATE OR REPLACE FUNCTION reject_business_mutation()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'business ledger row is append-only';
END;
$$;

DROP TRIGGER IF EXISTS trg_inventory_movements_immutable ON inventory_movements;
CREATE TRIGGER trg_inventory_movements_immutable
BEFORE UPDATE OR DELETE ON inventory_movements
FOR EACH ROW EXECUTE FUNCTION reject_business_mutation();

DROP TRIGGER IF EXISTS trg_dispositions_immutable ON product_dispositions;
CREATE TRIGGER trg_dispositions_immutable
BEFORE UPDATE OR DELETE ON product_dispositions
FOR EACH ROW EXECUTE FUNCTION reject_business_mutation();

DROP TRIGGER IF EXISTS trg_impacts_immutable ON business_impact_records;
CREATE TRIGGER trg_impacts_immutable
BEFORE UPDATE OR DELETE ON business_impact_records
FOR EACH ROW EXECUTE FUNCTION reject_business_mutation();

CREATE OR REPLACE FUNCTION validate_actual_loss()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.impact_type='ACTUAL_LOSS' AND (
        NEW.disposition_id IS NULL
        OR NEW.evidence_class='ESTIMATED'
        OR NOT EXISTS (
            SELECT 1 FROM loss_verifications v
            WHERE v.disposition_id=NEW.disposition_id
        )
    ) THEN
        RAISE EXCEPTION 'ACTUAL_LOSS requires an evidence verification';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_actual_loss_verification ON business_impact_records;
CREATE TRIGGER trg_actual_loss_verification
BEFORE INSERT ON business_impact_records
FOR EACH ROW EXECUTE FUNCTION validate_actual_loss();

DROP TRIGGER IF EXISTS trg_cost_history_immutable ON product_cost_history;
CREATE TRIGGER trg_cost_history_immutable
BEFORE UPDATE OR DELETE ON product_cost_history
FOR EACH ROW EXECUTE FUNCTION reject_business_mutation();

-- Append-only correction versions. Original rows remain immutable and authoritative
-- until a reviewer explicitly selects a later revision.
CREATE TABLE IF NOT EXISTS excursion_lot_exposure_revisions (
    revision_id         TEXT PRIMARY KEY,
    exposure_id         TEXT NOT NULL REFERENCES excursion_lot_exposures(exposure_id),
    revision            INTEGER NOT NULL,
    quantity_exposed    DOUBLE PRECISION NOT NULL,
    unit                TEXT NOT NULL,
    exposure_start      TIMESTAMPTZ NOT NULL,
    exposure_end        TIMESTAMPTZ NOT NULL,
    quantity_time_hours DOUBLE PRECISION NOT NULL,
    calc_version        TEXT NOT NULL,
    known_at            TIMESTAMPTZ,
    correction_reason   TEXT NOT NULL,
    recorded_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE(exposure_id, revision)
);

CREATE TABLE IF NOT EXISTS business_impact_revisions (
    revision_id         TEXT PRIMARY KEY,
    impact_id           TEXT NOT NULL REFERENCES business_impact_records(impact_id),
    revision            INTEGER NOT NULL,
    amount_minor        BIGINT NOT NULL,
    currency            TEXT NOT NULL DEFAULT 'USD' CHECK (currency='USD'),
    assumptions_json    TEXT,
    cost_ref            TEXT,
    correction_reason   TEXT NOT NULL,
    recorded_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE(impact_id, revision)
);

DROP TRIGGER IF EXISTS trg_exposure_revisions_immutable ON excursion_lot_exposure_revisions;
CREATE TRIGGER trg_exposure_revisions_immutable
BEFORE UPDATE OR DELETE ON excursion_lot_exposure_revisions
FOR EACH ROW EXECUTE FUNCTION reject_business_mutation();

DROP TRIGGER IF EXISTS trg_impact_revisions_immutable ON business_impact_revisions;
CREATE TRIGGER trg_impact_revisions_immutable
BEFORE UPDATE OR DELETE ON business_impact_revisions
FOR EACH ROW EXECUTE FUNCTION reject_business_mutation();

-- Effective read models select the latest append-only correction without rewriting base rows.
CREATE OR REPLACE VIEW v_excursion_lot_exposures_effective AS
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

CREATE OR REPLACE VIEW v_business_impact_records_effective AS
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
