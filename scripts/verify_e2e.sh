#!/usr/bin/env bash
# End-to-end verification against Docker Compose stack
# Prerequisites: Docker Desktop running, ports 1883/5432 free
set -euo pipefail
cd "$(dirname "$0")/.."

if ! command -v docker >/dev/null 2>&1; then
  echo "FATAL: docker not found. Install Docker Desktop or use local mode:"
  echo "  bash scripts/verify_local.sh"
  exit 1
fi

if [[ ! -f .env ]]; then
  cp .env.example .env
  echo "Created .env from .env.example — edit passwords if needed."
fi

echo "=== 1) Start infrastructure ==="
docker compose up -d mosquitto timescaledb mailpit
echo "Waiting for health..."
sleep 15
docker compose ps

echo ""
echo "=== 2) Run simulator in integration mode ==="
docker compose run --rm simulator

echo ""
echo "=== 3) Prove rows in TimescaleDB ==="
docker compose exec -T timescaledb psql -U coldchain -d coldchain -c \
  "SELECT COUNT(*) AS raw_count FROM sensor_readings_raw;"
docker compose exec -T timescaledb psql -U coldchain -d coldchain -c \
  "SELECT logical_identity, device_id, event_timestamp FROM sensor_readings_raw ORDER BY event_timestamp DESC LIMIT 5;"
docker compose exec -T timescaledb psql -U coldchain -d coldchain -c \
  "SELECT alarm_key, state, condition FROM alarm_state WHERE state <> 'inactive' LIMIT 10;"

echo ""
echo "=== 4) Optional broker bounce ==="
docker compose stop mosquitto || true
sleep 3
docker compose start mosquitto
sleep 5
echo "Mosquitto restarted."

echo ""
echo "E2E infrastructure checks finished."
echo "Grafana http://localhost:3000  n8n http://localhost:5678  Mailpit http://localhost:8025"
