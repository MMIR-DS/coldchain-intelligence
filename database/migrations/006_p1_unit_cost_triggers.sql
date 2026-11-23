
-- P1: unit must match product base_unit; cost history USD; amount_minor >= 0 for losses

CREATE TRIGGER IF NOT EXISTS trg_movement_unit_matches_product
BEFORE INSERT ON inventory_movements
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

CREATE TRIGGER IF NOT EXISTS trg_cost_history_usd
BEFORE INSERT ON product_cost_history
FOR EACH ROW
WHEN NEW.currency IS NOT NULL AND NEW.currency != 'USD'
BEGIN
  SELECT RAISE(ABORT, 'product_cost_history.currency must be USD');
END;

CREATE TRIGGER IF NOT EXISTS trg_impact_amount_nonneg
BEFORE INSERT ON business_impact_records
FOR EACH ROW
WHEN NEW.amount_minor < 0
BEGIN
  SELECT RAISE(ABORT, 'business_impact_records.amount_minor must be >= 0');
END;

INSERT OR IGNORE INTO schema_migrations (version, description)
VALUES ('006_p1_unit_cost_triggers', 'unit match, cost USD, amount_minor >= 0');
