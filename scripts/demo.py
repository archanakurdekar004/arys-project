"""S = 7115. Cross-platform one-command reproduction: explore -> tests -> API -> simulate outage -> reconcile -> plot -> API samples.
Usage: python scripts/demo.py data/7115_data.csv
"""
import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import asyncpg
import httpx

ROOT = Path(__file__).resolve().parent.parent
CSV = sys.argv[1] if len(sys.argv) > 1 else "data/7115_data.csv"
DSN = os.getenv("DATABASE_URL", "postgresql://cart:cart@localhost:5432/cart")
os.environ["DATABASE_URL"] = DSN


def run_step(cmd, **kw):
    print(f"== {' '.join(cmd)}", flush=True)
    return subprocess.run(cmd, cwd=ROOT, check=True, **kw)


async def truncate_db():
    c = await asyncpg.connect(DSN)
    try:
        await c.execute("TRUNCATE telemetry, cart_status, ingest_conflicts")
    finally:
        await c.close()


def measure_record_sizes(csv_path: Path):
    import pandas as pd
    df = pd.read_csv(csv_path).head(600)
    recs = [
        {
            "seq": i,
            "ts_s": int(r.ts_s),
            "cabin_temp": float(r.cabin_temp),
            "door": int(r.door),
            "compressor": int(r.compressor),
            "soc_pct": float(r.soc_pct),
        }
        for i, r in enumerate(df.itertuples())
    ]
    rec_json_bytes = sum(len(json.dumps(r, separators=(",", ":")).encode()) for r in recs) / len(recs)
    batch_6 = {
        "schema_version": 1,
        "cart_id": "1",
        "boot_id": 1,
        "time_valid": True,
        "records": recs[:6],
    }
    batch_300 = {**batch_6, "records": recs[:300]}
    b6_per_rec = len(json.dumps(batch_6, separators=(",", ":")).encode()) / 6
    b300_per_rec = len(json.dumps(batch_300, separators=(",", ":")).encode()) / 300
    # RingLog on-disk record includes boot_id + seq + 8-byte header (<len u32><crc32 u32>)
    disk_bytes = [
        8 + len(json.dumps({"boot_id": 1, **r}, separators=(",", ":")).encode())
        for r in recs
    ]
    out = {
        "sample_records": len(recs),
        "wire_record_json_bytes_avg": round(rec_json_bytes, 2),
        "wire_batch6_bytes_per_rec": round(b6_per_rec, 2),
        "wire_batch300_bytes_per_rec": round(b300_per_rec, 2),
        "ringlog_record_bytes_avg": round(sum(disk_bytes) / len(disk_bytes), 2),
        "brief_B_bytes": 277,
        "brief_buffer_5h_bytes": 1800 * (277 + 12),
        "measured_buffer_5h_bytes_est": round(1800 * (sum(disk_bytes) / len(disk_bytes))),
    }
    (ROOT / "results" / "size_check.json").write_text(json.dumps(out, indent=1))
    print("SIZE CHECK:", out, flush=True)


def main():
    (ROOT / "results").mkdir(exist_ok=True)
    csv_abs = Path(CSV) if Path(CSV).is_absolute() else ROOT / CSV
    if not csv_abs.exists():
        sys.exit(f"Dataset not found: {csv_abs}")

    # 1. Explore dataset
    exp = run_step([sys.executable, "scripts/explore.py", str(csv_abs)], capture_output=True, text=True)
    (ROOT / "results" / "explore.txt").write_text(exp.stdout)
    print("\n".join(exp.stdout.splitlines()[:6]), flush=True)

    # 2. Pytest
    pt = subprocess.run(
        [sys.executable, "-m", "pytest", "tests", "-v", "-p", "no:warnings"],
        cwd=ROOT, capture_output=True, text=True,
    )
    (ROOT / "results" / "pytest_output.txt").write_text(pt.stdout + pt.stderr)
    print(pt.stdout.splitlines()[-1] if pt.stdout else pt.stderr, flush=True)
    if pt.returncode != 0:
        print(pt.stdout)
        print(pt.stderr)
        sys.exit(pt.returncode)

    # 3. Start API
    print("== Starting FastAPI uvicorn on port 8000", flush=True)
    api = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", "8000", "--log-level", "warning"],
        cwd=ROOT,
    )
    try:
        for _ in range(40):
            try:
                r = httpx.get("http://127.0.0.1:8000/healthz", timeout=1.5)
                if r.status_code == 200:
                    break
            except Exception:
                time.sleep(0.5)
        else:
            sys.exit("API failed to become healthy")

        asyncio.run(truncate_db())

        # 4. Run simulator (D = 5 h outage, 5% ack loss)
        run_step([
            sys.executable, "-m", "sim.run_sim",
            "--csv", str(csv_abs),
            "--url", "http://127.0.0.1:8000",
            "--outage-hours", "5",
            "--outage-start-h", "3",
            "--ack-loss", "0.05",
        ])

        # 5. Reconcile
        rec = run_step([sys.executable, "scripts/reconcile.py", str(csv_abs)], capture_output=True, text=True)
        (ROOT / "results" / "reconcile_stdout.json").write_text(rec.stdout)
        print(rec.stdout, flush=True)

        # 6. Plot outage buffer
        run_step([sys.executable, "scripts/plot_outage.py"])

        # 7. Save OpenAPI + real API samples (cart 1 thermal excursion, cart 35 clock jump)
        openapi = httpx.get("http://127.0.0.1:8000/openapi.json", timeout=5).text
        (ROOT / "openapi.json").write_text(openapi)

        samples = {
            "healthz": httpx.get("http://127.0.0.1:8000/healthz", timeout=5).json(),
            "carts_count": len(httpx.get("http://127.0.0.1:8000/v1/carts", timeout=5).json()),
            "cart_1_status": httpx.get("http://127.0.0.1:8000/v1/carts/1/status", timeout=5).json(),
            "cart_1_temperature_record": httpx.get(
                "http://127.0.0.1:8000/v1/carts/1/temperature-record",
                params={"from_ts_s": 0, "to_ts_s": 50000}, timeout=10,
            ).json(),
            "cart_35_status": httpx.get("http://127.0.0.1:8000/v1/carts/35/status", timeout=5).json(),
            "cart_35_temperature_record": httpx.get(
                "http://127.0.0.1:8000/v1/carts/35/temperature-record",
                params={"from_ts_s": 0, "to_ts_s": 50000}, timeout=10,
            ).json(),
            "cart_2_temperature_record": httpx.get(
                "http://127.0.0.1:8000/v1/carts/2/temperature-record",
                params={"from_ts_s": 0, "to_ts_s": 50000}, timeout=10,
            ).json(),
        }
        (ROOT / "results" / "api_samples.json").write_text(json.dumps(samples, indent=1, default=str))
        print("Cart 1 excursion:", samples["cart_1_temperature_record"]["excursion"],
              samples["cart_1_temperature_record"]["excursions"], flush=True)
        print("Cart 35 gaps_over_limit:", samples["cart_35_temperature_record"]["coverage"], flush=True)

        # 8. Record byte sizes
        measure_record_sizes(csv_abs)
    finally:
        api.terminate()
        api.wait(timeout=5)
    print("== DONE: see results/", flush=True)


if __name__ == "__main__":
    main()
