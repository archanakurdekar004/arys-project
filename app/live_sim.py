"""S = 7115. Live 40-cart 12-hour interactive simulator backed by real RingLog buffers + Postgres ingest."""
import asyncio
import math
import shutil
import time
from pathlib import Path
from typing import Awaitable, Callable

import pandas as pd

from sim.buffer import RingLog

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CSV = ROOT / "data" / "7115_data.csv"
LIVE_BUF_DIR = ROOT / "results" / "live_buffers"

B = 180 + (7115 % 121)       # 277 B
D = 2 + (7115 % 7)           # 5 h
CAPACITY_BYTES = D * 360 * (B + 12) * 2  # 1,040,400 B (~1 MB)
N_STEPS = 4320               # 12 h * 360 records/h


def _clean(v):
    return None if v is None or (isinstance(v, float) and math.isnan(v)) else v


def load_dataset_ticks(csv_path: Path = DEFAULT_CSV) -> tuple[list[str], dict[str, list[list[tuple]]]]:
    """Load 40 carts x 4,320 logical 10s ticks (preserving adjacent duplicates at the same tick)."""
    df = pd.read_csv(csv_path)
    df["cart_id"] = df["cart_id"].astype(str)
    for c in ("cabin_temp", "soc_pct", "door", "compressor"):
        df[c] = pd.to_numeric(df[c], errors="coerce")

    carts = sorted(df["cart_id"].unique(), key=lambda x: int(x) if x.isdigit() else x)
    ticks_by_cart: dict[str, list[list[tuple]]] = {}
    for cid in carts:
        g = df[df["cart_id"] == cid]
        buckets: list[list[tuple]] = [[] for _ in range(N_STEPS)]
        seen_ts: dict[float, int] = {}
        rank = -1
        for r in g.itertuples():
            ts = float(r.ts_s)
            if ts not in seen_ts:
                rank = min(N_STEPS - 1, rank + 1)
                seen_ts[ts] = rank
            idx = seen_ts[ts]
            buckets[idx].append((
                ts,
                _clean(r.cabin_temp),
                None if _clean(r.door) is None else int(r.door),
                None if _clean(r.compressor) is None else int(r.compressor),
                _clean(r.soc_pct),
            ))
        ticks_by_cart[cid] = buckets
    return carts, ticks_by_cart


class LiveFleetSimulator:
    def __init__(self, ingest_fn: Callable[[dict], Awaitable[dict]], truncate_fn: Callable[[], Awaitable[None]]):
        self.ingest_fn = ingest_fn
        self.truncate_fn = truncate_fn
        self.carts, self.ticks = load_dataset_ticks()
        self.step = 0
        self.link_up = True
        self.playing = False
        self.speed = 60.0              # 60x => 1 sim min/sec (6 ticks/sec)
        self.ack_loss = 0.0
        self.buffers: dict[str, RingLog] = {}
        self.stats: dict[str, dict] = {}
        self.last_batches: dict[str, dict] = {}
        self.timeline: list[dict] = []  # live outage/drain trace for UI chart
        self.last_action_ms = 0.0
        self._lock = asyncio.Lock()
        self._play_task: asyncio.Task | None = None
        self._init_buffers(clean_dir=True)

    def _init_buffers(self, clean_dir: bool):
        for b in self.buffers.values():
            try:
                b.close()
            except Exception:
                pass
        self.buffers.clear()
        if clean_dir:
            shutil.rmtree(LIVE_BUF_DIR, ignore_errors=True)
        LIVE_BUF_DIR.mkdir(parents=True, exist_ok=True)
        for cid in self.carts:
            cdir = LIVE_BUF_DIR / cid
            self.buffers[cid] = RingLog(str(cdir), capacity_bytes=CAPACITY_BYTES)
            if clean_dir or cid not in self.stats:
                self.stats[cid] = {
                    "sent_batches": 0,
                    "sent_records": 0,
                    "duplicates_seen": 0,
                    "lost_acks": 0,
                }

    @property
    def sim_hour(self) -> float:
        return round(self.step / 360.0, 3)

    def _record_timeline(self, db_rows: int):
        buf_recs = sum(b.n_unacked for b in self.buffers.values())
        buf_bytes = sum(b.unacked_bytes for b in self.buffers.values())
        self.timeline.append({
            "hour": round(self.step / 360.0, 3),
            "step": self.step,
            "link_up": self.link_up,
            "buffered_records": buf_recs,
            "buffered_kb": round(buf_bytes / 1024.0, 1),
            "db_rows": db_rows,
        })
        if len(self.timeline) > 500:
            self.timeline = self.timeline[-500:]

    async def _flush_cart(self, cid: str, max_batch: int = 300) -> int:
        buf = self.buffers[cid]
        st = self.stats[cid]
        flushed = 0
        while True:
            recs = buf.peek(max_batch)
            if not recs:
                break
            body = {
                "schema_version": 1,
                "cart_id": cid,
                "boot_id": recs[0]["boot_id"],
                "time_valid": True,
                "records": [
                    {k: r[k] for k in ("seq", "ts_s", "cabin_temp", "door", "compressor", "soc_pct")}
                    for r in recs
                ],
            }
            res = await self.ingest_fn(body)
            self.last_batches[cid] = body
            st["sent_batches"] += 1
            st["sent_records"] += res["accepted"]
            st["duplicates_seen"] += res["duplicates"]
            buf.ack(len(recs))
            flushed += len(recs)
        return flushed

    async def flush_all(self) -> int:
        if not self.link_up:
            return 0
        t0 = time.perf_counter()
        counts = await asyncio.gather(*(self._flush_cart(cid, 300) for cid in self.carts))
        self.last_action_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return sum(counts)

    async def step_to(self, target_step: int, db_rows_cb: Callable[[], Awaitable[int]]):
        async with self._lock:
            target = max(self.step, min(N_STEPS, target_step))
            if target == self.step:
                return
            t0 = time.perf_counter()
            delta = target - self.step
            for s in range(self.step, target):
                for cid in self.carts:
                    buf = self.buffers[cid]
                    for ts, temp, door, comp, soc in self.ticks[cid][s]:
                        buf.append(ts_s=ts, cabin_temp=temp, door=door, compressor=comp, soc_pct=soc)
                # Periodic timeline snapshots when scrubbing large intervals
                if delta > 20 and ((s - self.step) % max(1, delta // 24) == 0):
                    buf_recs = sum(b.n_unacked for b in self.buffers.values())
                    buf_bytes = sum(b.unacked_bytes for b in self.buffers.values())
                    last_db = self.timeline[-1]["db_rows"] if self.timeline else 0
                    self.timeline.append({
                        "hour": round((s + 1) / 360.0, 3),
                        "step": s + 1,
                        "link_up": self.link_up,
                        "buffered_records": buf_recs,
                        "buffered_kb": round(buf_bytes / 1024.0, 1),
                        "db_rows": last_db,
                    })
            self.step = target
            if self.link_up:
                if delta > 2:
                    await asyncio.gather(*(self._flush_cart(cid, 300) for cid in self.carts))
                else:
                    # Normal cadence: flush carts with >= 6 records (or at final tick)
                    to_flush = [
                        cid for cid in self.carts
                        if self.buffers[cid].n_unacked >= 6 or self.step == N_STEPS
                    ]
                    if to_flush:
                        await asyncio.gather(*(self._flush_cart(cid, 300) for cid in to_flush))
            db_rows = await db_rows_cb()
            self._record_timeline(db_rows)
            self.last_action_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    async def set_link(self, up: bool, db_rows_cb: Callable[[], Awaitable[int]]):
        async with self._lock:
            t0 = time.perf_counter()
            self.link_up = up
            if up:
                await asyncio.gather(*(self._flush_cart(cid, 300) for cid in self.carts))
            db_rows = await db_rows_cb()
            self._record_timeline(db_rows)
            self.last_action_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    async def reboot_all(self, db_rows_cb: Callable[[], Awaitable[int]]):
        async with self._lock:
            self._init_buffers(clean_dir=False)
            db_rows = await db_rows_cb()
            self._record_timeline(db_rows)

    async def reset(self):
        async with self._lock:
            self.playing = False
            self.step = 0
            self.link_up = True
            self.last_batches.clear()
            self.timeline.clear()
            await self.truncate_fn()
            self._init_buffers(clean_dir=True)
            self._record_timeline(0)

    def start_loop(self, db_rows_cb: Callable[[], Awaitable[int]]):
        if self._play_task and not self._play_task.done():
            return
        self._play_task = asyncio.create_task(self._run_loop(db_rows_cb))

    async def stop_loop(self):
        self.playing = False
        if self._play_task and not self._play_task.done():
            self._play_task.cancel()
            try:
                await self._play_task
            except asyncio.CancelledError:
                pass

    async def _run_loop(self, db_rows_cb: Callable[[], Awaitable[int]]):
        while True:
            await asyncio.sleep(0.5)
            if not self.playing:
                continue
            if self.step >= N_STEPS:
                self.playing = False
                continue
            # Each 0.5s wall tick advances (speed * 0.5 / 10) 10s-samples (min 1)
            inc = max(1, int(round(self.speed * 0.5 / 10.0)))
            await self.step_to(self.step + inc, db_rows_cb)

    def snapshot(self) -> dict:
        per_cart = {}
        for cid in self.carts:
            b = self.buffers[cid]
            st = self.stats[cid]
            per_cart[cid] = {
                "boot_id": b.boot_id,
                "seq": b.seq,
                "n_unacked": b.n_unacked,
                "unacked_bytes": b.unacked_bytes,
                "capacity_bytes": b.capacity,
                "shed_normal": b.shed_normal,
                "shed_interesting": b.shed_interesting,
                "sent_batches": st["sent_batches"],
                "sent_records": st["sent_records"],
            }
        return {
            "step": self.step,
            "max_steps": N_STEPS,
            "sim_hour": self.sim_hour,
            "max_hour": 12.0,
            "playing": self.playing,
            "speed": self.speed,
            "link_up": self.link_up,
            "last_action_ms": self.last_action_ms,
            "total_buffered_records": sum(b.n_unacked for b in self.buffers.values()),
            "total_buffered_bytes": sum(b.unacked_bytes for b in self.buffers.values()),
            "total_sent_batches": sum(s["sent_batches"] for s in self.stats.values()),
            "total_shed_normal": sum(b.shed_normal for b in self.buffers.values()),
            "total_shed_interesting": sum(b.shed_interesting for b in self.buffers.values()),
            "timeline": self.timeline[-180:],
            "per_cart": per_cart,
        }
