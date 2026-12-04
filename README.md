<!-- S = 7115 -->
# S = 7115 — Option A: telemetry ingestion + fleet API

Derived parameters: **B = 180 + (7115 mod 121) = 277 B**, **D = 2 + (7115 mod 7) = 5 h**.

## Reproduce (one command)
```bash
docker compose up -d db            # Postgres 16 (or set DATABASE_URL)
pip install -r requirements.txt
python scripts/demo.py data/7115_data.csv    # cross-platform: explore -> tests -> API -> 5h outage -> reconcile -> plot
```
On Linux/macOS/WSL you can also run `scripts/demo.sh data/7115_data.csv`.

### Live Interactive Fleet Console (Demo UI)
```bash
uvicorn app.main:app --port 8000    # Open http://127.0.0.1:8000/
```

### 2,000-Cart Load Test & INR Cost Model
```bash
python scripts/run_load_test.py    # 2,000 carts steady (200 rec/s) + 3.6M-record 5h storm + replay check
python scripts/cost_model.py       # AWS Mumbai (ap-south-1) + Hyderabad DR (ap-south-2) INR model
```

## Layout
| Path | Role |
|---|---|
| `schema.sql` | `telemetry` (PK = cart_id, boot_id, seq), `cart_status`, `ingest_conflicts` |
| `app/main.py` | FastAPI: `POST /v1/ingest/batch`, `GET /v1/carts`, `/carts/{id}/status`, `/telemetry`, `/temperature-record` |
| `app/excursion.py` | pure excursion logic for the customer's delivery record |
| `sim/buffer.py` | crash-safe gateway buffer (CRC framing, atomic watermark, generation files, overflow shedding) |
| `sim/device.py`, `sim/run_sim.py` | simulated gateway: 5 h outage, 5% lost acks, replays CSV into real HTTP API |
| `scripts/explore.py` | dataset exploration (duplicates, ordering, gaps, dtypes, excursions) |
| `scripts/reconcile.py` | headline proof: every logged row is in the DB exactly once |
| `scripts/load_test.py`, `scripts/run_load_test.py` | real 2,000-cart load test + latency/throughput plot |
| `scripts/cost_model.py` | INR cost model at 100 and 2,000 carts |
| `scripts/build_report.py` | builds `7115_report.html` from real measured outputs in `results/` |
| `tests/` | 32 tests: ingest contract, buffer crash cases (incl. process kill), end-to-end outage/reboot |
| `7115_report.pdf` | final submission report (5 pages) |
| `7115_README.md` | submission README starting with `7115_` |
