# Correctness Sprint Plan

**Date:** 2026-11-09  
**Baseline:** 96 passed, 1 skipped

| ID | Verified | Root cause | Fix |
|----|----------|------------|-----|
| C1 USD | CONFIRMED | EUR still accepted via env/config | Fixed policy USD only; reject EUR |
| C2 Unique exposure | CONFIRMED | Sweep sums overlapping event peaks → 300kg for 150kg lot | Recompute unique from inventory reconstruct over union of intervals; respect as_of |
| C3 Alarm lifecycle | CONFIRMED | `on_alarm_cleared` closes all open zone excursions | Link alarm_key↔excursion; close only when no active links remain |
| C4 Units | CONFIRMED | `'kg'` hardcoded in exposure INSERT and disposition default | Use product.base_unit throughout |

No non-USD financial rows expected in demo seed (all USD).
