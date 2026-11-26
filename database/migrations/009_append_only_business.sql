-- Business history is append-only. Corrections must be represented as new rows,
-- reversals, or verification records rather than silent mutations.

CREATE TRIGGER IF NOT EXISTS trg_inventory_movements_delete_block
BEFORE DELETE ON inventory_movements
FOR EACH ROW BEGIN
  SELECT RAISE(ABORT, 'inventory_movements is append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_inventory_movements_update_block
BEFORE UPDATE ON inventory_movements
FOR EACH ROW BEGIN
  SELECT RAISE(ABORT, 'inventory_movements is append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_dispositions_update_delete_block
BEFORE UPDATE ON product_dispositions
FOR EACH ROW BEGIN
  SELECT RAISE(ABORT, 'product_dispositions is append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_dispositions_delete_block
BEFORE DELETE ON product_dispositions
FOR EACH ROW BEGIN
  SELECT RAISE(ABORT, 'product_dispositions is append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_impacts_delete_block
BEFORE DELETE ON business_impact_records
FOR EACH ROW BEGIN
  SELECT RAISE(ABORT, 'business_impact_records is append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_actual_loss_requires_verification
BEFORE INSERT ON business_impact_records
FOR EACH ROW
WHEN NEW.impact_type='ACTUAL_LOSS'
  AND (
    NEW.disposition_id IS NULL
    OR NEW.evidence_class='ESTIMATED'
    OR NOT EXISTS (
      SELECT 1 FROM loss_verifications v
      WHERE v.disposition_id=NEW.disposition_id
    )
  )
BEGIN
  SELECT RAISE(ABORT, 'ACTUAL_LOSS requires an evidence verification');
END;

CREATE TRIGGER IF NOT EXISTS trg_cost_history_update_block
BEFORE UPDATE ON product_cost_history
FOR EACH ROW BEGIN
  SELECT RAISE(ABORT, 'product_cost_history is append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_cost_history_delete_block
BEFORE DELETE ON product_cost_history
FOR EACH ROW BEGIN
  SELECT RAISE(ABORT, 'product_cost_history is append-only');
END;

INSERT OR IGNORE INTO schema_migrations (version, description)
VALUES ('009_append_only_business', 'Append-only business ledger protections');
