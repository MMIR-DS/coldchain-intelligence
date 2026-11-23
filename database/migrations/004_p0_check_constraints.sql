-- P0-3: minimal business CHECKs (SQLite). Applied idempotently via IF NOT EXISTS tables
-- already exist; new CHECKs require table rebuild on SQLite — enforce via triggers instead.

CREATE TRIGGER IF NOT EXISTS trg_movements_qty_positive
BEFORE INSERT ON inventory_movements
FOR EACH ROW
WHEN NEW.quantity <= 0
BEGIN
  SELECT RAISE(ABORT, 'inventory_movements.quantity must be > 0');
END;

CREATE TRIGGER IF NOT EXISTS trg_impact_currency_usd
BEFORE INSERT ON business_impact_records
FOR EACH ROW
WHEN NEW.currency IS NOT NULL AND NEW.currency != 'USD'
BEGIN
  SELECT RAISE(ABORT, 'business_impact_records.currency must be USD');
END;

CREATE TRIGGER IF NOT EXISTS trg_energy_kwh_nonneg
BEFORE INSERT ON energy_records
FOR EACH ROW
WHEN NEW.kwh < 0
BEGIN
  SELECT RAISE(ABORT, 'energy_records.kwh must be >= 0');
END;

CREATE TRIGGER IF NOT EXISTS trg_energy_currency_usd
BEFORE INSERT ON energy_records
FOR EACH ROW
WHEN NEW.currency IS NOT NULL AND NEW.currency != 'USD'
BEGIN
  SELECT RAISE(ABORT, 'energy_records.currency must be USD');
END;

CREATE TRIGGER IF NOT EXISTS trg_disposition_qty_positive
BEFORE INSERT ON product_dispositions
FOR EACH ROW
WHEN NEW.quantity <= 0
BEGIN
  SELECT RAISE(ABORT, 'product_dispositions.quantity must be > 0');
END;

INSERT OR IGNORE INTO schema_migrations (version, description)
VALUES ('004_p0_check_constraints', 'P0 triggers for qty/currency invariants');
