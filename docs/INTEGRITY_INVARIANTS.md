# Integrity Invariants

## Currency
- Exclusive currency: **USD**
- Reject non-USD on INSERT and UPDATE for: `business_impact_records`, `energy_records`, `product_cost_history`, `sites`
- No FX conversion

## Units & quantity
- `inventory_movements.quantity > 0` (INSERT + UPDATE)
- `inventory_movements.unit` must match `products.base_unit` (INSERT + UPDATE)
- Mixed units in reconstruction → `INVALID` / not financially usable

## Evidence
- OBSERVED / ESTIMATED / COUNTERFACTUAL preserved
- Actual loss requires verification

## Alarm–Excursion
- Alarm transition is committed **before** excursion bridge
- Bridge failure after commit is logged in `business_automation_failures`
- Clear one alarm does not close excursion while other temp alarms remain active
- `reconcile_orphan_excursions` closes open excursions with no active links

## Exposure metrics
- **Gross**: sum of event-level EXPOSURE_VALUE (may overlap)
- **Unique physical quantity**: max on-hand across active zones over interval union
- **Quantity-time**: ∫ qty dt (e.g. kg·h)
- Incomplete reconstruction → status `INCOMPLETE`, not silent zero COMPUTED
