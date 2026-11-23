# Energy & Business KPI integrity (Phase 4)

## Energy rules
- Sources: `meter` | `synthetic` only
- Never infer kWh from temperature or alarms
- Summaries report **meter** and **synthetic** separately
- Combined total is labeled and must not be reported as measured
- Intensity requires caller-supplied product quantity denominator
- Currency must match project `BASE_CURRENCY`

## KPI catalog
See `BusinessKPIService.catalog()` for numerator/denominator/limitations.

## Incomplete data
KPI responses use `status: INCOMPLETE` or `data_complete: false` when inputs or costs are missing.
