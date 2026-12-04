"""S = 7115. Real 2,000-cart load test against FastAPI + Postgres:
  1. Steady state: 2,000 virtual carts at 0.1 Hz (6 records/min/cart = 200 records/s, 33.33 req/s)
  2. Reconnect storm: 2,000 carts each draining D=5 h backlog (1,800 records/cart = 3,600,000 records total)
  3. Replay: re-sending already-ingested batches -> 0 accepted, 100% duplicates, 0 conflicts

Usage:
  python scripts/load_test.py --url http://127.0.0.1:8000
"""
import argparse
import asyncio
import ctypes
import json
import math
import os
import platform
import time
import winreg
from pathlib import Path

import asyncpg
import httpx
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

DSN = os.getenv("DATABASE_URL", "postgresql://cart:cart@localhost:5432/cart")
ROOT = Path(__file__).resolve().parent.parent


def get_hardware_info():
    cpu = platform.processor() or "unknown"
    ram_gb = None
    try:
        k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
        cpu, _ = winreg.QueryValueEx(k, "ProcessorNameString")
        cpu = cpu.strip()
        class MEM(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]
        m = MEM()
        m.dwLength = ctypes.sizeof(MEM)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        ram_gb = round(m.ullTotalPhys / (1024 ** 3), 1)
    except Exception:
        pass
    return {
        "os": platform.platform(),
        "python": platform.python_version(),
        "cpu": cpu,
        "logical_cpus": os.cpu_count(),
        "ram_gb": ram_gb,
    }


def make_records(start_seq: int, count: int, start_ts: float):
    return [
        {
            "seq": start_seq + i,
            "ts_s": start_ts + i * 10.0,
            "cabin_temp": 5.0 + 0.5 * math.sin((start_seq + i) * 0.1),
            "door": 1 if (start_seq + i) % 250 == 0 else 0,
            "compressor": 1 if (start_seq + i) % 3 == 0 else 0,
            "soc_pct": 95.0 - ((start_seq + i) % 500) * 0.05,
        }
        for i in range(count)
    ]


def summarize_latencies(lat_ms: list[float]):
    if not lat_ms:
        return {}
    arr = np.array(lat_ms)
    return {
        "count": len(lat_ms),
        "mean_ms": round(float(arr.mean()), 2),
        "p50_ms": round(float(np.percentile(arr, 50)), 2),
        "p95_ms": round(float(np.percentile(arr, 95)), 2),
        "p99_ms": round(float(np.percentile(arr, 99)), 2),
        "max_ms": round(float(arr.max()), 2),
    }


async def run_steady(client: httpx.AsyncClient, carts: int, rounds: int, batch_size: int, concurrency: int):
    # 2,000 carts * 6 records/min = 200 records/s = 33.333 req/s
    target_rps = (carts / 60.0)
    total_reqs = carts * rounds
    sem = asyncio.Semaphore(concurrency)
    lats = []
    errors = 0
    accepted = 0
    t0 = time.perf_counter()

    async def send_one(idx: int, rnd: int, cid: str):
        nonlocal errors, accepted
        target_t = t0 + (idx / target_rps)
        now = time.perf_counter()
        if target_t > now:
            await asyncio.sleep(target_t - now)
        seq0 = rnd * batch_size
        body = {
            "schema_version": 1,
            "cart_id": cid,
            "boot_id": 1,
            "time_valid": True,
            "records": make_records(seq0, batch_size, seq0 * 10.0),
        }
        async with sem:
            ts = time.perf_counter()
            try:
                r = await client.post("/v1/ingest/batch", json=body)
                r.raise_for_status()
                accepted += r.json()["accepted"]
                lats.append((time.perf_counter() - ts) * 1000.0)
            except Exception:
                errors += 1

    tasks = []
    idx = 0
    for rnd in range(rounds):
        for c in range(1, carts + 1):
            tasks.append(asyncio.create_task(send_one(idx, rnd, f"L{c:04d}")))
            idx += 1
    await asyncio.gather(*tasks)
    elapsed = time.perf_counter() - t0
    return {
        "scenario": "steady_state",
        "carts": carts,
        "rounds_per_cart": rounds,
        "batch_size": batch_size,
        "target_records_per_s": round(carts * 0.1, 1),
        "requests": total_reqs,
        "records_sent": total_reqs * batch_size,
        "accepted": accepted,
        "errors": errors,
        "elapsed_s": round(elapsed, 2),
        "achieved_req_per_s": round(total_reqs / elapsed, 2),
        "achieved_records_per_s": round((total_reqs * batch_size) / elapsed, 1),
        "latency": summarize_latencies(lats),
    }, lats


async def run_reconnect_storm(client: httpx.AsyncClient, carts: int, backlog_records: int,
                              batch_size: int, concurrency: int, seq_offset: int):
    # Each cart drains its own backlog batches sequentially (realistic gateway FIFO),
    # while up to `concurrency` carts upload simultaneously.
    batches_per_cart = math.ceil(backlog_records / batch_size)
    sem = asyncio.Semaphore(concurrency)
    lats = []
    errors = 0
    accepted = 0
    total_records = 0
    t0 = time.perf_counter()

    async def drain_cart(c: int):
        nonlocal errors, accepted, total_records
        cid = f"L{c:04d}"
        async with sem:
            for b in range(batches_per_cart):
                rem = backlog_records - b * batch_size
                n = min(batch_size, rem)
                seq0 = seq_offset + b * batch_size
                body = {
                    "schema_version": 1,
                    "cart_id": cid,
                    "boot_id": 1,
                    "time_valid": True,
                    "records": make_records(seq0, n, seq0 * 10.0),
                }
                ts = time.perf_counter()
                try:
                    r = await client.post("/v1/ingest/batch", json=body)
                    r.raise_for_status()
                    accepted += r.json()["accepted"]
                    total_records += n
                    lats.append((time.perf_counter() - ts) * 1000.0)
                except Exception:
                    errors += 1

    await asyncio.gather(*(drain_cart(c) for c in range(1, carts + 1)))
    elapsed = time.perf_counter() - t0
    return {
        "scenario": "reconnect_storm_5h",
        "carts": carts,
        "backlog_per_cart": backlog_records,
        "batch_size": batch_size,
        "concurrency": concurrency,
        "requests": carts * batches_per_cart,
        "records_sent": total_records,
        "accepted": accepted,
        "errors": errors,
        "elapsed_s": round(elapsed, 2),
        "achieved_req_per_s": round((carts * batches_per_cart) / elapsed, 2),
        "achieved_records_per_s": round(total_records / elapsed, 1),
        "latency": summarize_latencies(lats),
    }, lats


async def run_replay(client: httpx.AsyncClient, carts: int, batch_size: int, concurrency: int, seq_offset: int):
    # Re-send 1 batch per cart from the reconnect storm -> 0 new rows, 100% duplicates
    sem = asyncio.Semaphore(concurrency)
    lats = []
    errors = 0
    accepted = 0
    duplicates = 0
    conflicts = 0
    t0 = time.perf_counter()

    async def resend_cart(c: int):
        nonlocal errors, accepted, duplicates, conflicts
        cid = f"L{c:04d}"
        body = {
            "schema_version": 1,
            "cart_id": cid,
            "boot_id": 1,
            "time_valid": True,
            "records": make_records(seq_offset, batch_size, seq_offset * 10.0),
        }
        async with sem:
            ts = time.perf_counter()
            try:
                r = await client.post("/v1/ingest/batch", json=body)
                r.raise_for_status()
                res = r.json()
                accepted += res["accepted"]
                duplicates += res["duplicates"]
                conflicts += res["conflicts"]
                lats.append((time.perf_counter() - ts) * 1000.0)
            except Exception:
                errors += 1

    await asyncio.gather(*(resend_cart(c) for c in range(1, carts + 1)))
    elapsed = time.perf_counter() - t0
    return {
        "scenario": "idempotent_replay",
        "carts": carts,
        "batch_size": batch_size,
        "requests": carts,
        "records_resent": carts * batch_size,
        "accepted": accepted,
        "duplicates": duplicates,
        "conflicts": conflicts,
        "errors": errors,
        "elapsed_s": round(elapsed, 2),
        "achieved_req_per_s": round(carts / elapsed, 2),
        "achieved_records_per_s": round((carts * batch_size) / elapsed, 1),
        "latency": summarize_latencies(lats),
    }, lats


def plot_results(steady_res, storm_res, replay_res, steady_lats, storm_lats, replay_lats):
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10.5, 4.0))

    # Left: Throughput (records/s)
    names = ["Steady\n(0.1 Hz)", "Reconnect Storm\n(5h backlog)", "Replay\n(dedupe)"]
    vals = [
        steady_res["achieved_records_per_s"],
        storm_res["achieved_records_per_s"],
        replay_res["achieved_records_per_s"],
    ]
    bars = ax1.bar(names, vals, color=["#2b6cb0", "#c53030", "#2f855a"], width=0.55)
    ax1.set_ylabel("Ingest throughput (records / s)")
    ax1.set_title("S=7115: 2,000-Cart Throughput by Scenario")
    for b, v in zip(bars, vals):
        ax1.text(b.get_x() + b.get_width() / 2, v * 1.02, f"{v:,.0f}", ha="center", va="bottom", fontsize=9)
    ax1.set_ylim(0, max(vals) * 1.18)

    # Right: Latency percentiles (p50, p95, p99)
    x = np.arange(3)
    w = 0.25
    p50 = [steady_res["latency"]["p50_ms"], storm_res["latency"]["p50_ms"], replay_res["latency"]["p50_ms"]]
    p95 = [steady_res["latency"]["p95_ms"], storm_res["latency"]["p95_ms"], replay_res["latency"]["p95_ms"]]
    p99 = [steady_res["latency"]["p99_ms"], storm_res["latency"]["p99_ms"], replay_res["latency"]["p99_ms"]]
    ax2.bar(x - w, p50, w, label="p50", color="#4299e1")
    ax2.bar(x, p95, w, label="p95", color="#ed8936")
    ax2.bar(x + w, p99, w, label="p99", color="#e53e3e")
    ax2.set_xticks(x)
    ax2.set_xticklabels(names)
    ax2.set_ylabel("Batch POST latency (ms)")
    ax2.set_title("Batch Latency Percentiles (2,000 carts)")
    ax2.legend()

    fig.tight_layout()
    fig.savefig(ROOT / "results" / "load_test.png", dpi=150)
    plt.close(fig)


async def async_main(args):
    # Clean DB before load test
    conn = await asyncpg.connect(DSN)
    await conn.execute("TRUNCATE telemetry, cart_status, ingest_conflicts")
    await conn.close()

    limits = httpx.Limits(max_connections=args.concurrency + 20, max_keepalive_connections=args.concurrency + 20)
    async with httpx.AsyncClient(base_url=args.url, timeout=60.0, limits=limits) as client:
        print("== 1. Steady state: 2,000 carts @ 0.1 Hz (6 rec/min)...", flush=True)
        steady_res, steady_lats = await run_steady(client, args.carts, args.steady_rounds, 6, args.concurrency)
        print("STEADY:", json.dumps(steady_res), flush=True)

        seq_offset = args.steady_rounds * 6
        print(f"== 2. Reconnect storm: {args.carts} carts x {args.storm_records} records "
              f"({args.carts * args.storm_records:,} total)...", flush=True)
        storm_res, storm_lats = await run_reconnect_storm(
            client, args.carts, args.storm_records, args.storm_batch, args.concurrency, seq_offset
        )
        print("STORM:", json.dumps(storm_res), flush=True)

        conn = await asyncpg.connect(DSN)
        rows_after_storm = await conn.fetchval("SELECT count(*) FROM telemetry")
        await conn.close()

        print("== 3. Replay check (1 storm batch per cart re-sent)...", flush=True)
        replay_res, replay_lats = await run_replay(client, args.carts, args.storm_batch, args.concurrency, seq_offset)
        print("REPLAY:", json.dumps(replay_res), flush=True)

        conn = await asyncpg.connect(DSN)
        rows_after_replay = await conn.fetchval("SELECT count(*) FROM telemetry")
        conflicts_db = await conn.fetchval("SELECT count(*) FROM ingest_conflicts")
        await conn.close()

    expected_rows = steady_res["records_sent"] + storm_res["records_sent"]
    summary = {
        "hardware": get_hardware_info(),
        "steady_state": steady_res,
        "reconnect_storm": storm_res,
        "replay": replay_res,
        "db_verification": {
            "expected_rows": expected_rows,
            "rows_after_storm": rows_after_storm,
            "rows_after_replay": rows_after_replay,
            "new_rows_on_replay": rows_after_replay - rows_after_storm,
            "ingest_conflicts": conflicts_db,
            "PASS": (
                rows_after_storm == expected_rows
                and rows_after_replay == rows_after_storm
                and replay_res["accepted"] == 0
                and conflicts_db == 0
                and steady_res["errors"] == 0
                and storm_res["errors"] == 0
                and replay_res["errors"] == 0
            ),
        },
    }
    (ROOT / "results").mkdir(exist_ok=True)
    (ROOT / "results" / "load_test.json").write_text(json.dumps(summary, indent=1))
    plot_results(steady_res, storm_res, replay_res, steady_lats, storm_lats, replay_lats)
    print("DB VERIFICATION:", json.dumps(summary["db_verification"], indent=1), flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--carts", type=int, default=2000)
    ap.add_argument("--steady-rounds", type=int, default=2, help="minutes at 1 batch/min/cart")
    ap.add_argument("--storm-records", type=int, default=1800, help="D=5h -> 1800 records/cart")
    ap.add_argument("--storm-batch", type=int, default=300)
    ap.add_argument("--concurrency", type=int, default=64)
    args = ap.parse_args()
    asyncio.run(async_main(args))


if __name__ == "__main__":
    main()
