# Business Intelligence Layer

## Data flow (example)

```
Sensor reading → Alarm / Excursion event
                      ↓
Inventory reconstruction (lot × zone × as_of / known_at)
                      ↓
Excursion lot exposure (segmented by movements)
                      ↓
Business impact (EXPOSURE_VALUE OBSERVED, EXPECTED_LOSS ESTIMATED,
                 ACTUAL_LOSS only with dispose disposition)
```

## Modules

| Module | Role |
|--------|------|
| `business/inventory_engine.py` | Historical stock by lot/zone |
| `business/excursion_correlation.py` | Exposure during excursion intervals |
| `business/impact_engine.py` | Financial impact with evidence class |
| `database/schema_business.sql` | BI tables |

## Not claimed

- Live ERP/WMS integration
- ROI without investment baseline
- Energy from temperature inference
- Production regulatory release decisions
