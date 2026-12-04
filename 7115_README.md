<!-- S = 7115 -->
# S = 7115 — Option A: Cold-Chain Cart Telemetry Ingestion & Fleet API

Derived parameters for **S = 7115**:
- **B = 180 + (7115 mod 121) = 277 bytes/record**
- **D = 2 + (7115 mod 7) = 5 hours** outage survival target

## One-Command Reproduction

Requires Python 3.11+ and PostgreSQL 16 (`docker compose up -d db` or `DATABASE_URL` pointing to your Postgres instance):

```bash
docker compose up -d db
pip install -r requirements.txt
python scripts/demo.py data/7115_data.csv
```

On Linux/macOS/WSL, `scripts/demo.sh data/7115_data.csv` runs the same sequence (`explore.py` -> `pytest` -> `uvicorn` -> `sim.run_sim` with 5 h outage & 5% ack loss -> `reconcile.py` -> `plot_outage.py` -> `openapi.json`).

### Live Interactive Fleet Console (Demo UI)

```bash
docker compose up -d db
python -m uvicorn app.main:app --port 8000
# Open http://127.0.0.1:8000/ for the live 40-cart 12 h replay, forward time slider,
# Cut/Restore Network outage-buffering toggle, per-cart time-series graphs, and protocol tester.
```

### 2,000-Cart Load Test & INR Cost Model

```bash
python scripts/run_load_test.py
python scripts/cost_model.py
```

### Rebuild 12-Page Report

```bash
python scripts/build_report.py
# Convert 7115_report.html -> 7115_report.pdf using Chrome/Edge headless
```

## Headline Verified Results

- **Dataset Reconciliation**: `173,517 / 173,517` rows stored (`0` lost, `0` transport duplicates, `0` conflicts, `PASS: true`) across 40 carts with a `5 h` outage & `5%` lost acks.
- **Automated Tests**: `32 / 32` passing (`pytest tests -v -p no:warnings`).
- **2,000-Cart Load Test**: Steady state `200.0 rec/s`; `3.6M`-record 5 h reconnect storm drained in `122.48 s` (`29,391.5 rec/s`, `0` errors); replay returned `0` new rows.
- **Cloud Cost (excl. SIM, 2,000 carts)**: `₹10.57/cart/mo` pre-GST (`₹12.47/cart/mo` incl. 18% GST) in AWS Mumbai (`ap-south-1`) + Hyderabad DR (`ap-south-2`), vs. `₹60/cart/mo` target.

## Repository Layout

| Path | Role |
|---|---|
| `schema.sql` | Postgres schema: `telemetry` PK `(cart_id, boot_id, seq)`, `cart_status`, `ingest_conflicts` |
| `app/main.py` | FastAPI ingestion (`POST /v1/ingest/batch`) + fleet & delivery API + OpenAPI (`openapi.json`) |
| `app/live_sim.py`, `app/dashboard.html` | Live 40-cart 12 h replay engine & interactive web dashboard (`GET /`) |
| `app/excursion.py` | Pure excursion detector (`2-8 C`, `min_excursion_s=600`, `max_gap_s=60`) |
| `sim/buffer.py` | Crash-safe append-only flash ring log (CRC32 framing, atomic watermark, generation compaction, excursion-preserving shedding) |
| `sim/device.py`, `sim/run_sim.py` | Gateway simulator replaying `7115_data.csv` with `D=5 h` outage and 5% lost acks |
| `scripts/explore.py`, `scripts/reconcile.py` | Dataset exploration & end-to-end DB vs CSV reconciliation check |
| `scripts/plot_outage.py` | Buffer fill & drain plot (`results/outage_buffer.png`) |
| `scripts/demo.py`, `scripts/demo.sh` | Cross-platform one-command reproduction runner |
| `scripts/run_load_test.py`, `scripts/load_test.py` | 2,000-cart steady-state, 3.6M-record reconnect storm, and replay load test |
| `scripts/cost_model.py` | AWS `ap-south-1` (Mumbai) + `ap-south-2` (Hyderabad DR) INR cost model |
| `scripts/build_report.py` | Generates `7115_report.html` (12-page report) from real measured outputs |
| `tests/` | 32 pytest tests (ingest contract, buffer crash/`kill` recovery, E2E outage & reboot) |
