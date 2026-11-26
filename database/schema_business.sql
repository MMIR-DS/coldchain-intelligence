-- Business / inventory / impact layer (SQLite). Applied after core schema.

INSERT OR IGNORE INTO schema_version (version, description)
VALUES ('1.1.0-business', 'Inventory, excursions, dispositions, business impact');

CREATE TABLE IF NOT EXISTS sites (
    site_id     TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    currency    TEXT NOT NULL DEFAULT 'USD',
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS products (
    product_id      TEXT PRIMARY KEY,
    sku             TEXT NOT NULL UNIQUE,
    name            TEXT NOT NULL,
    base_unit       TEXT NOT NULL DEFAULT 'kg',
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

-- Historical product costs in minor currency units (cents)
CREATE TABLE IF NOT EXISTS product_cost_history (
    cost_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id      TEXT NOT NULL REFERENCES products(product_id),
    unit_cost_minor INTEGER NOT NULL,  -- e.g. cents per base_unit
    currency        TEXT NOT NULL DEFAULT 'USD',
    valid_from      TEXT NOT NULL,
    valid_to        TEXT,              -- NULL = open-ended
    UNIQUE(product_id, valid_from)
);

CREATE TABLE IF NOT EXISTS product_temperature_rules (
    rule_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id      TEXT NOT NULL REFERENCES products(product_id),
    min_temp_c      REAL NOT NULL,
    max_temp_c      REAL NOT NULL,
    valid_from      TEXT NOT NULL,
    valid_to        TEXT,
    version         INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS product_lots (
    lot_id          TEXT PRIMARY KEY,
    product_id      TEXT NOT NULL REFERENCES products(product_id),
    site_id         TEXT REFERENCES sites(site_id),
    opened_at       TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'open', -- open, closed, disposed
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS inventory_movements (
    movement_id     TEXT PRIMARY KEY,
    lot_id          TEXT NOT NULL REFERENCES product_lots(lot_id),
    movement_type   TEXT NOT NULL,
    -- OPENING, RECEIPT, TRANSFER, DISPATCH, WRITE_OFF, ADJUSTMENT_IN, ADJUSTMENT_OUT
    quantity        REAL NOT NULL,          -- signed in base unit; engine normalizes direction
    unit            TEXT NOT NULL DEFAULT 'kg',
    from_zone_id    TEXT REFERENCES zones(zone_id),
    to_zone_id      TEXT REFERENCES zones(zone_id),
    occurred_at     TEXT NOT NULL,          -- event time
    recorded_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    external_ref    TEXT,                  -- idempotency key from WMS/ERP
    is_reversal_of  TEXT REFERENCES inventory_movements(movement_id),
    notes           TEXT,
    UNIQUE(external_ref)
);

CREATE INDEX IF NOT EXISTS idx_movements_lot_time
    ON inventory_movements(lot_id, occurred_at);

CREATE TABLE IF NOT EXISTS excursion_events (
    excursion_id    TEXT PRIMARY KEY,
    zone_id         TEXT NOT NULL REFERENCES zones(zone_id),
    started_at      TEXT NOT NULL,          -- event time
    ended_at        TEXT,                  -- NULL = ongoing
    severity        TEXT NOT NULL DEFAULT 'high',
    source_alarm_key TEXT,
    status          TEXT NOT NULL DEFAULT 'open', -- open, closed
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS excursion_lot_exposures (
    exposure_id         TEXT PRIMARY KEY,
    excursion_id        TEXT NOT NULL REFERENCES excursion_events(excursion_id),
    lot_id              TEXT NOT NULL REFERENCES product_lots(lot_id),
    zone_id             TEXT NOT NULL,
    quantity_exposed    REAL NOT NULL,
    unit                TEXT NOT NULL DEFAULT 'kg',
    exposure_start      TEXT NOT NULL,
    exposure_end        TEXT NOT NULL,
    quantity_time_hours REAL NOT NULL DEFAULT 0,  -- qty * hours
    calc_version        TEXT NOT NULL DEFAULT '1.0',
    known_at            TEXT,
    UNIQUE(excursion_id, lot_id, exposure_start)
);

CREATE TABLE IF NOT EXISTS product_dispositions (
    disposition_id  TEXT PRIMARY KEY,
    lot_id          TEXT NOT NULL REFERENCES product_lots(lot_id),
    excursion_id    TEXT REFERENCES excursion_events(excursion_id),
    quantity        REAL NOT NULL,
    unit            TEXT NOT NULL DEFAULT 'kg',
    decision_type   TEXT NOT NULL, -- quarantine, release, dispose, transfer, inspect
    decided_at      TEXT NOT NULL,
    evidence_class  TEXT NOT NULL DEFAULT 'OBSERVED', -- OBSERVED, ESTIMATED
    notes           TEXT,
    actor           TEXT,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS business_impact_records (
    impact_id           TEXT PRIMARY KEY,
    excursion_id        TEXT REFERENCES excursion_events(excursion_id),
    lot_id              TEXT REFERENCES product_lots(lot_id),
    disposition_id      TEXT REFERENCES product_dispositions(disposition_id),
    impact_type         TEXT NOT NULL, -- EXPOSURE_VALUE, EXPECTED_LOSS, ACTUAL_LOSS, AVOIDED_LOSS
    amount_minor        INTEGER NOT NULL, -- minor currency units
    currency            TEXT NOT NULL DEFAULT 'USD',
    evidence_class      TEXT NOT NULL, -- OBSERVED, ESTIMATED, COUNTERFACTUAL
    model_version       TEXT NOT NULL DEFAULT '1.0',
    assumptions_json    TEXT,
    cost_ref            TEXT,
    exposure_ref        TEXT,
    calculated_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
-- Per-event exposure/expected: one row per excursion×lot×type
CREATE UNIQUE INDEX IF NOT EXISTS uq_impact_event
    ON business_impact_records(excursion_id, lot_id, impact_type, model_version)
    WHERE impact_type IN ('EXPOSURE_VALUE', 'EXPECTED_LOSS') AND excursion_id IS NOT NULL;
-- Actual loss: one row per disposition (never collapse multiple disposals)
CREATE UNIQUE INDEX IF NOT EXISTS uq_impact_disposition
    ON business_impact_records(disposition_id, impact_type, model_version)
    WHERE disposition_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS financial_assumptions (
    assumption_id   TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    version         TEXT NOT NULL,
    params_json     TEXT NOT NULL, -- e.g. {"expected_loss_fraction": 0.15}
    valid_from      TEXT NOT NULL,
    valid_to        TEXT,
    UNIQUE(name, version)
);

CREATE TABLE IF NOT EXISTS energy_records (
    energy_id       TEXT PRIMARY KEY,
    site_id         TEXT REFERENCES sites(site_id),
    asset_id        TEXT,
    period_start    TEXT NOT NULL,
    period_end      TEXT NOT NULL,
    kwh             REAL NOT NULL,
    cost_minor      INTEGER,
    currency        TEXT DEFAULT 'USD',
    source          TEXT NOT NULL DEFAULT 'synthetic', -- synthetic | meter
    notes           TEXT
);

CREATE TABLE IF NOT EXISTS response_actions (
    action_id       TEXT PRIMARY KEY,
    excursion_id    TEXT REFERENCES excursion_events(excursion_id),
    action_type     TEXT NOT NULL, -- acknowledge, correct, maintain, inspect
    occurred_at     TEXT NOT NULL,
    actor           TEXT,
    notes           TEXT
);


CREATE TABLE IF NOT EXISTS loss_verifications (
    verification_id   TEXT PRIMARY KEY,
    disposition_id    TEXT NOT NULL REFERENCES product_dispositions(disposition_id),
    verified_at       TEXT NOT NULL,
    verified_by       TEXT NOT NULL,
    method            TEXT NOT NULL DEFAULT 'manual', -- manual, inspection, finance
    document_ref      TEXT,
    notes             TEXT,
    UNIQUE(disposition_id)
);
