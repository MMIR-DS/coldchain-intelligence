#!/usr/bin/env bash
# Local verification — no Docker required
set -euo pipefail
cd "$(dirname "$0")/.."

echo "=== 1) Unit + reliability tests ==="
python -m pytest tests/ -q

echo ""
echo "=== 2) Local demo ==="
python scripts/run_demo.py --duration 90 --interval 2 --seed 42 --delay-on 10

echo ""
echo "=== 3) Report presence ==="
REPORT="${COLDCHAIN_DATA:-/tmp/coldchain_data}/demo_report.json"
if [[ ! -f "$REPORT" ]]; then
  echo "ERROR: demo report not found at $REPORT"
  exit 1
fi
python -c "
import json
r=json.load(open('$REPORT'))
assert r.get('identity_in_db') is True, 'identity not in DB'
assert r.get('pipeline',{}).get('raw',0) > 0
print('OK identity_in_db=True raw=', r['pipeline']['raw'])
print('backend=', r.get('backend'), 'transport=', r.get('transport'))
ap=r.get('kpis',{}).get('alarm_performance')
print('alarm_performance=', ap)
"

echo ""
echo "Local verification finished successfully."
