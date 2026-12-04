<!-- S = 7115 -->
# S = 7115 — Cold-Chain Cart Telemetry Ingestion & Fleet API (Option A)

![Seed](https://img.shields.io/badge/Seed-S%20%3D%207115-0284c7)
![Wire Budget](https://img.shields.io/badge/Wire%20Budget-B%20%3D%20277%20B-2563eb)
![Outage Survival](https://img.shields.io/badge/Outage%20Target-D%20%3D%205%20h-f59e0b)
![Tests](https://img.shields.io/badge/Pytest-32%20%2F%2032%20Passed-10b981)
![Reconciliation](https://img.shields.io/badge/Reconciled-173%2C517%20%2F%20173%2C517-10b981)

End-to-end **Option A** implementation for a battery-powered refrigerated delivery cart holding **2–8 °C** across Indian city streets: crash-safe offline flash buffering (`D = 5 h`), idempotent batched HTTP ingestion, customer-facing delivery temperature records, a live interactive fleet operations console, a real **2,000-cart / 3.6M-record** load test, and an AWS Mumbai + Hyderabad DR cost model in INR.

---

## Headline Verified Results

| Area | Measured Result | Evidence |
|---|---|---|
| **Dataset Reconciliation** | **`173,517 / 173,517`** rows (`0` lost, `0` transport dupes, `0` conflicts) across `40` carts with `5 h` outage + `5%` lost acks | [`results/reconcile.json`](results/reconcile.json) |
| **Fault-Injection Tests** | **`32 / 32 passed`** (abrupt kill, torn writes, CRC corruption, crash mid-compaction, crash-before-ack, excursion rules) | [`results/pytest_output.txt`](results/pytest_output.txt) |
| **2,000-Cart Steady State** | **`200.0 rec/s`** (`33.34 req/s`), `p50 = 11.49 ms`, `p95 = 14.46 ms`, `0` errors | [`results/load_test.json`](results/load_test.json) |
| **2,000-Cart Reconnect Storm** | **`3,600,000` records** (`5 h` backlog) drained in **`122.48 s`** (`29,391.5 rec/s`), `0` errors | [`results/load_test.json`](results/load_test.json) |
| **Idempotent Replay** | `600,000` re-sent records → **`0` new rows**, `600,000` duplicates detected | [`results/load_test.json`](results/load_test.json) |
| **Cloud Cost (excl. SIM, 2k)** | **`₹10.57/cart/mo`** pre-GST (**`₹12.47/cart/mo`** incl. 18% GST) vs. `₹60` target | [`results/cost_model.json`](results/cost_model.json) |

---

## System Architecture

```mermaid
flowchart LR
    A["Cart Sensors<br/>0.1 Hz (10 s)"] --> B["RingLog Flash Buffer<br/>CRC32 + Atomic Watermark<br/>Survives D = 5 h"]
    B -->|"HTTPS Batch POST<br/>6 rec/min steady · 300/batch storm"| C["FastAPI Ingest<br/>Schema v1 + Pydantic"]
    C -->|"unnest() + ON CONFLICT DO NOTHING<br/>PK: (cart_id, boot_id, seq)"| D[("PostgreSQL 16<br/>Hot 30d + Conflicts")]
    D --> E["Fleet API & Live UI<br/>GET / · /temperature-record · /docs"]
    D -->|"Nightly Zstd Parquet (4x)"| F["S3 Mumbai (ap-south-1)<br/>+ Hyderabad DR (ap-south-2)<br/>1-Year Retention"]
```

---

## Quickstart & One-Command Reproduction

Requires **Python 3.11+** and **PostgreSQL 16** (via Docker Compose or `DATABASE_URL`).

```bash
docker compose up -d db
pip install -r requirements.txt
python scripts/demo.py data/7115_data.csv
```

> On Linux/macOS/WSL, `scripts/demo.sh data/7115_data.csv` runs the equivalent bash pipeline.

This single command runs:
1. Dataset audit (`scripts/explore.py`) → finds `173,517` rows, `717` exact adjacent duplicates, Cart 35's `+2,220 s` clock jump, and Cart 1's `43.84 °C` thermal fault.
2. Full test suite (`pytest tests`) → `32 / 32` passing.
3. FastAPI server + 40-cart simulation with a `5 h` cellular outage & `5%` ack loss (`sim/run_sim.py`).
4. End-to-end DB vs. CSV reconciliation (`scripts/reconcile.py`) + outage plot (`scripts/plot_outage.py`) + OpenAPI export (`openapi.json`).

---

## Live Interactive Fleet Operations Console (UI)

Launch the web console locally for live demos (40 carts × 12 h replay backed by real `RingLog` files and Postgres):

```bash
docker compose up -d db
python -m uvicorn app.main:app --port 8000
```

Open **`http://127.0.0.1:8000/`** (and Swagger API docs at **`http://127.0.0.1:8000/docs`**):
- **Forward Time Slider (`0 → 12 h`) + Play/Pause (`10×–900×`)**: Scrub or stream all 40 carts through time.
- **Cut Network / Restore Network Toggle**: Freeze server ingestion while gateways buffer offline to `RingLog`, then drain the entire `5 h` backlog (`72,313` records in `~3.85 s`) in one burst.
- **Per-Cart Time-Series Inspector**: Click any cart to plot `cabin_temp` (with `2–8 °C` band & excursion shading), `soc_pct`, `door`, and `compressor` vs. time, plus live `/temperature-record` compliance stats.
- **Live Protocol & Conflict Tester**: Trigger exact-batch replay, payload conflict (`ingest_conflicts`), and `schema_version=99` (`HTTP 400`) directly against Postgres.

---

## Visual Proof (Outage Buffer & 2,000-Cart Load Test)

| 5-Hour Offline Buffer & Drain (`Cart 1`) | 2,000-Cart Throughput & Latency (`3.6M` Storm) |
|---|---|
| ![Outage Buffer](results/outage_buffer.png) | ![Load Test](results/load_test.png) |

Run the load test and INR cost model yourself:
```bash
python scripts/run_load_test.py    # Steady (200 rec/s) + 3.6M-record 5h storm + replay check
python scripts/cost_model.py       # AWS ap-south-1 + ap-south-2 DR pricing at 100 & 2,000 carts
```

---

## Fleet API Summary

| Method & Path | Description |
|---|---|
| `POST /v1/ingest/batch` | Atomic batch ingest keyed on `(cart_id, boot_id, seq)` with `phash` conflict detection |
| `GET /v1/carts` | Latest status across all carts |
| `GET /v1/carts/{cart_id}/status` | Latest monotonic `(boot_id, seq)` state for one cart |
| `GET /v1/carts/{cart_id}/telemetry` | Time-windowed telemetry (`from_ts_s`, `to_ts_s`, `limit <= 20000`) |
| `GET /v1/carts/{cart_id}/temperature-record` | Customer delivery SLA (`2–8 °C`, `min_excursion_s=600`, `gaps_over_limit`) |
| `GET /healthz` | Database liveness probe |

---

## Repository Layout

| Path | Role |
|---|---|
| [`schema.sql`](schema.sql) | Postgres schema (`telemetry`, `cart_status`, `ingest_conflicts`) |
| [`app/main.py`](app/main.py) | FastAPI ingest, fleet API, and live simulation endpoints |
| [`app/live_sim.py`](app/live_sim.py) | 40-cart 12 h live gateway replay engine |
| [`app/dashboard.html`](app/dashboard.html) | Interactive operations console UI (`GET /`) |
| [`app/excursion.py`](app/excursion.py) | Pure excursion & gap-detection logic (`2–8 °C`, `600 s`) |
| [`sim/buffer.py`](sim/buffer.py) | Crash-safe `RingLog` (CRC32 framing, atomic watermark, compaction, shedding) |
| [`sim/device.py`](sim/device.py), [`sim/run_sim.py`](sim/run_sim.py) | Gateway simulator with outage & lost-ack injection |
| [`scripts/demo.py`](scripts/demo.py), [`scripts/demo.sh`](scripts/demo.sh) | One-command end-to-end reproduction |
| [`scripts/explore.py`](scripts/explore.py), [`scripts/reconcile.py`](scripts/reconcile.py) | Dataset audit & DB reconciliation verification |
| [`scripts/load_test.py`](scripts/load_test.py), [`scripts/run_load_test.py`](scripts/run_load_test.py) | 2,000-cart load test & plot generator |
| [`scripts/cost_model.py`](scripts/cost_model.py), [`scripts/build_report.py`](scripts/build_report.py) | AWS Mumbai INR cost model & 12-page report generator |
| [`tests/`](tests/) | 32 automated `pytest` tests (`test_buffer`, `test_e2e`, `test_excursion`, `test_ingest`) |
| [`7115_README.md`](7115_README.md) | Submission README prefixed with seed `7115` |
