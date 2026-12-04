#!/usr/bin/env bash
# S = 7115. One command: tests -> API -> simulate dataset with outage -> reconcile -> plot.
# Usage: scripts/demo.sh data/<your_real_csv>.csv
set -euo pipefail
CSV="${1:-data/synthetic_7115.csv}"
export DATABASE_URL="${DATABASE_URL:-postgresql://cart:cart@localhost:5432/cart}"
mkdir -p results
echo "== dataset: $CSV"; python scripts/explore.py "$CSV" > results/explore.txt; head -3 results/explore.txt
echo "== tests";   python -m pytest tests -v -p no:warnings 2>&1 | tail -45 | tee results/pytest_output.txt | tail -2
echo "== API";     python -m uvicorn app.main:app --port 8000 --log-level warning & API=$!
trap 'kill $API 2>/dev/null' EXIT
for i in $(seq 30); do curl -sf localhost:8000/healthz >/dev/null && break; sleep 1; done
# tables are created by the API at startup; start each demo from empty
python - <<'PY'
import asyncio, asyncpg, os
async def m():
    c = await asyncpg.connect(os.environ["DATABASE_URL"])
    await c.execute("TRUNCATE telemetry, cart_status, ingest_conflicts"); await c.close()
asyncio.run(m())
PY
echo "== simulate (D=5 h outage, 5% lost acks)"
python -m sim.run_sim --csv "$CSV" --url http://localhost:8000 --outage-hours 5 --outage-start-h 3 --ack-loss 0.05 | tail -1
echo "== reconcile"; python scripts/reconcile.py "$CSV" | tee results/reconcile_stdout.json | grep -E 'rows_|lost|duplicates|PASS'
python scripts/plot_outage.py
curl -s localhost:8000/openapi.json > openapi.json
echo "== done: see results/"
