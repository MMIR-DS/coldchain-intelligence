# Remaining work (honest)

## Done in this codebase (local SQLite)

- Inventory reconstruction + tests
- Excursion ↔ multi-lot exposure
- Exposure / expected / actual loss with evidence classes
- Disposition (quarantine ≠ loss)
- Response actions + MTTA helper
- Energy records with synthetic/meter flag
- Business KPI summary + ROI placeholder (no invented inputs)
- `scripts/run_business_demo.py`

## Still external / not run here

- Live Docker, Mosquitto, Timescale, Grafana BI panels, n8n
- ERP/WMS adapters
- Postgres application of `schema_business.sql` in live CI
- MQTT post-PUBACK durable consumer inbox
- Regulatory e-signature / QMS integration
