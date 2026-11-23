# Correctness Sprint Report

**Date:** 2026-11-09

## 1. Verified root causes → fixes

| Issue | Fix | Status |
|-------|-----|--------|
| EUR accepted | USD-only policy; reject other currencies | IMPLEMENTED AND TESTED |
| Unique exposure double-count | `physical_inventory_union` via reconstruct on interval union; as_of clip | IMPLEMENTED AND TESTED |
| Clear one alarm closes zone | `excursion_alarm_links`; close only when no active links | IMPLEMENTED AND TESTED |
| Hardcoded kg | product.base_unit on exposure + disposition | IMPLEMENTED AND TESTED |

## 2. Unique exposure definition

- **Gross:** sum of per-event EXPOSURE_VALUE (may overlap).
- **Unique physical quantity:** max on-hand inventory during the *union* of exposure intervals (not sum of event peaks).
- **Unique value:** unique physical quantity × unit cost (USD minor units).
- **Quantity-time:** ∫ qty dt over union (unit·h).

## 3. Tests executed

```
python -m pytest tests/ -q
→ 102 passed, 1 skipped
```

## 4. Remaining limitations

- Unique exposure assumes single-zone reconstruction when zone inferred from intervals.
- Bridge still runs before alarm commit_transition; failure now propagates (no silent pass).
- PostgreSQL path still not live-tested.
