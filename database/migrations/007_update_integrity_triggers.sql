-- UPDATE protections mirroring INSERT invariants (audit P0)

CREATE TRIGGER IF NOT EXISTS trg_movements_qty_positive_upd
BEFORE UPDATE OF quantity ON inventory_movements
FOR EACH ROW
WHEN NEW.quantity <= 0
BEGIN
  SELECT RAISE(ABORT, 'inventory_movements.quantity must be > 0');
END;

CREATE TRIGGER IF NOT EXISTS trg_movement_unit_matches_product_upd
BEFORE UPDATE OF unit, lot_id ON inventory_movements
FOR EACH ROW
WHEN NEW.unit IS NOT NULL
  AND EXISTS (
    SELECT 1 FROM product_lots l
    JOIN products p ON p.product_id = l.product_id
    WHERE l.lot_id = NEW.lot_id
      AND lower(COALESCE(p.base_unit, 'kg')) != lower(NEW.unit)
  )
BEGIN
  SELECT RAISE(ABORT, 'inventory_movements.unit must match products.base_unit');
END;

CREATE TRIGGER IF NOT EXISTS trg_cost_history_usd_upd
BEFORE UPDATE OF currency ON product_cost_history
FOR EACH ROW
WHEN NEW.currency IS NOT NULL AND NEW.currency != 'USD'
BEGIN
  SELECT RAISE(ABORT, 'product_cost_history.currency must be USD');
END;

CREATE TRIGGER IF NOT EXISTS trg_energy_currency_usd_upd
BEFORE UPDATE OF currency ON energy_records
FOR EACH ROW
WHEN NEW.currency IS NOT NULL AND NEW.currency != 'USD'
BEGIN
  SELECT RAISE(ABORT, 'energy_records.currency must be USD');
END;

CREATE TRIGGER IF NOT EXISTS trg_energy_kwh_nonneg_upd
BEFORE UPDATE OF kwh ON energy_records
FOR EACH ROW
WHEN NEW.kwh < 0
BEGIN
  SELECT RAISE(ABORT, 'energy_records.kwh must be >= 0');
END;

CREATE TRIGGER IF NOT EXISTS trg_impact_currency_usd_upd
BEFORE UPDATE OF currency ON business_impact_records
FOR EACH ROW
WHEN NEW.currency IS NOT NULL AND NEW.currency != 'USD'
BEGIN
  SELECT RAISE(ABORT, 'business_impact_records.currency must be USD');
END;

CREATE TRIGGER IF NOT EXISTS trg_impact_amount_nonneg_upd
BEFORE UPDATE OF amount_minor ON business_impact_records
FOR EACH ROW
WHEN NEW.amount_minor < 0
BEGIN
  SELECT RAISE(ABORT, 'business_impact_records.amount_minor must be >= 0');
END;

CREATE TRIGGER IF NOT EXISTS trg_disposition_qty_positive_upd
BEFORE UPDATE OF quantity ON product_dispositions
FOR EACH ROW
WHEN NEW.quantity <= 0
BEGIN
  SELECT RAISE(ABORT, 'product_dispositions.quantity must be > 0');
END;

-- sites.currency if table exists (SQLite ignores missing table only if we use separate statements carefully)
CREATE TRIGGER IF NOT EXISTS trg_sites_currency_usd_ins
BEFORE INSERT ON sites
FOR EACH ROW
WHEN NEW.currency IS NOT NULL AND NEW.currency != 'USD'
BEGIN
  SELECT RAISE(ABORT, 'sites.currency must be USD');
END;

CREATE TRIGGER IF NOT EXISTS trg_sites_currency_usd_upd
BEFORE UPDATE OF currency ON sites
FOR EACH ROW
WHEN NEW.currency IS NOT NULL AND NEW.currency != 'USD'
BEGIN
  SELECT RAISE(ABORT, 'sites.currency must be USD');
END;

INSERT OR IGNORE INTO schema_migrations (version, description)
VALUES ('007_update_integrity_triggers', 'UPDATE triggers for qty/unit/currency invariants');
