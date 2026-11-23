# KPI Dictionary – Cold Storage Supervisor Persona

All timestamps UTC. Windows default to last 24 h unless noted.

## Data reliability KPIs (distinct concepts)

| KPI | Formula | Unit | Window | Operational Purpose |
|-----|---------|------|--------|---------------------|
| **Data completeness** | `observed_samples / (window_s / sampling_interval_s) × 100` | % | configurable | Pipeline volume health. Uses the **configured** sampling interval (not hard-coded 5 s). |
| **Device availability (uptime)** | `(window − downtime) / window × 100` where downtime = gaps between consecutive samples (or window edges) that exceed `stale_threshold_s` | % | configurable | Device/network reporting health. Independent of expected sample count. |

**Why they differ:** A sensor reporting every 8 s when configured for 5 s will show reduced completeness but high availability (if 8 s < stale threshold). A total disconnection shows both metrics falling, but availability captures the silent period explicitly.

## Temperature / excursion KPIs

| KPI | Formula | Unit | Window | Operational Purpose |
|-----|---------|------|--------|---------------------|
| Temperature excursion duration | max over devices of Σ Δt where T ∉ [L,U] | minutes | 24 h | How long product was outside safe band (worst sensor) |
| Excursion count | sum of per-device contiguous out-of-limit periods | count | 24 h | Frequency of thermal events (per-device first to avoid interleaving) |
| Peak temperature deviation | max(T−U, L−T, 0) across devices | °C | 24 h | Worst-case severity |
| Degree-minutes above upper limit | Σ per-device ∫ max(T−U,0) dt | °C·min | 24 h | Thermal load / risk exposure |
| Time within acceptable limits | weighted average of in-limit samples | % | 24 h | Compliance for the shift |

## Alarm performance KPIs

| KPI | Formula | Unit | Window | Operational Purpose |
|-----|---------|------|--------|---------------------|
| Alarm detection latency | alarm_activation_time − ground_truth_start | seconds | scenario | How fast the alarm engine reacts |
| False discovery rate (false-alarm ratio) | FP / (TP+FP) | ratio | scenario | Share of raised alarms that are false (not classical FPR) |
| Precision | TP / (TP+FP) | ratio | scenario | Alarm quality |
| Recall | TP / (TP+FN) | ratio | scenario | Missed events |

## Ground-truth evaluation

Simulator records every injected fault with expected alarm condition.
KPI engine matches activated alarms to ground-truth windows (device + condition + time overlap ±120 s).

## Configuration inputs

- `sampling_interval_s` – from `AppConfig` / env `SAMPLING_INTERVAL` (default 5.0)
- `stale_threshold_s` – from alarm thresholds (default 300, demo often uses 15–30)
- Both are injectable into `KPIEngine` for tests and demos.
