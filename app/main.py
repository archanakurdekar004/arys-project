"""S = 7115. Cart telemetry ingestion + fleet API.

Run:  uvicorn app.main:app --port 8000
"""
import hashlib
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

import asyncpg
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, ConfigDict, Field

from app.excursion import find_excursions, to_dicts
from app.live_sim import DEFAULT_CSV, LiveFleetSimulator, N_STEPS

DSN = os.getenv("DATABASE_URL", "postgresql://cart:cart@localhost:5432/cart")
API_KEY = os.getenv("API_KEY")                   # unset = auth disabled (dev only)
SUPPORTED_VERSIONS = {1}
MAX_BATCH = 5000
SCHEMA_SQL = (Path(__file__).resolve().parent.parent / "schema.sql").read_text()


# ---------------------------------------------------------------- wire schema (v1)
class Record(BaseModel):
    model_config = ConfigDict(extra="ignore")    # forward-compat: newer devices may add fields
    seq: int = Field(ge=0)
    ts_s: float
    cabin_temp: Optional[float] = None
    door: Optional[int] = None
    compressor: Optional[int] = None
    soc_pct: Optional[float] = None


class Batch(BaseModel):
    model_config = ConfigDict(extra="ignore")
    schema_version: int
    cart_id: str = Field(min_length=1, max_length=64)
    boot_id: int = Field(ge=0)
    time_valid: bool = True                      # False = device clock not yet synced
    records: list[Record] = Field(min_length=1, max_length=MAX_BATCH)


class IngestResult(BaseModel):
    accepted: int            # newly stored
    duplicates: int          # already stored (same key)
    conflicts: int           # same key but DIFFERENT payload (logged, original kept)
    acked_through_seq: int   # whole batch is durable on 200; device may delete it


def payload_hash(r: Record) -> int:
    h = hashlib.sha256(json.dumps([r.ts_s, r.cabin_temp, r.door, r.compressor, r.soc_pct]).encode()).digest()
    return int.from_bytes(h[:8], "big", signed=True)


# ---------------------------------------------------------------- app
async def _db_count() -> int:
    async with app.state.pool.acquire() as c:
        return int(await c.fetchval("SELECT count(*) FROM telemetry"))


async def _truncate_tables() -> None:
    async with app.state.pool.acquire() as c:
        await c.execute("TRUNCATE telemetry, cart_status, ingest_conflicts")


async def _ingest_dict(body: dict) -> dict:
    res = await ingest(Batch(**body))
    return res.model_dump()


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.pool = await asyncpg.create_pool(DSN, min_size=2, max_size=int(os.getenv("DB_POOL", "15")))
    async with app.state.pool.acquire() as c:
        await c.execute(SCHEMA_SQL)
    app.state.live = None
    if os.getenv("LIVE_SIM", "1") == "1" and DEFAULT_CSV.exists():
        app.state.live = LiveFleetSimulator(_ingest_dict, _truncate_tables)
        app.state.live.start_loop(_db_count)
    try:
        yield
    finally:
        if app.state.live is not None:
            await app.state.live.stop_loop()
        await app.state.pool.close()


app = FastAPI(title="Cart fleet API (S=7115)", version="1.0", lifespan=lifespan)


def auth(x_api_key: Optional[str] = Header(default=None)):
    if API_KEY and x_api_key != API_KEY:
        raise HTTPException(401, "bad api key")


router = APIRouter(prefix="/v1", dependencies=[Depends(auth)])

INGEST_SQL = """
WITH incoming AS (
    SELECT * FROM unnest($3::bigint[], $4::float8[], $5::float4[], $6::int2[], $7::int2[], $8::float4[], $9::int8[])
        AS t(seq, ts_s, cabin_temp, door, compressor, soc_pct, phash)
), ins AS (
    INSERT INTO telemetry (cart_id, boot_id, seq, ts_s, cabin_temp, door, compressor, soc_pct, phash,
                           schema_version, time_valid)
    SELECT $1, $2, seq, ts_s, cabin_temp, door, compressor, soc_pct, phash, $10::int2, $11
    FROM incoming
    ON CONFLICT (cart_id, boot_id, seq) DO NOTHING
    RETURNING seq
)
SELECT (SELECT count(*) FROM ins) AS inserted,
       -- sees only rows that existed BEFORE this statement, i.e. true duplicates
       ARRAY(SELECT i.seq FROM incoming i
             JOIN telemetry t ON t.cart_id = $1 AND t.boot_id = $2 AND t.seq = i.seq
             WHERE t.phash <> i.phash) AS conflict_seqs
"""

STATUS_SQL = """
INSERT INTO cart_status (cart_id, last_ts_s, last_cabin_temp, last_door, last_compressor,
                         last_soc_pct, last_boot_id, last_seq)
VALUES ($1,$2,$3,$4,$5,$6,$7,$8)
ON CONFLICT (cart_id) DO UPDATE SET
    last_ts_s=EXCLUDED.last_ts_s, last_cabin_temp=EXCLUDED.last_cabin_temp,
    last_door=EXCLUDED.last_door, last_compressor=EXCLUDED.last_compressor,
    last_soc_pct=EXCLUDED.last_soc_pct, last_boot_id=EXCLUDED.last_boot_id,
    last_seq=EXCLUDED.last_seq, last_recv_at=now()
WHERE (EXCLUDED.last_boot_id, EXCLUDED.last_seq) > (cart_status.last_boot_id, cart_status.last_seq)
"""


@router.post("/ingest/batch", response_model=IngestResult)
async def ingest(b: Batch):
    if b.schema_version not in SUPPORTED_VERSIONS:
        raise HTTPException(400, {"error": "unsupported_schema_version",
                                  "got": b.schema_version, "supported": sorted(SUPPORTED_VERSIONS)})
    seqs = [r.seq for r in b.records]
    if len(set(seqs)) != len(seqs):
        raise HTTPException(400, {"error": "duplicate_seq_in_batch"})
    rs = b.records
    args = (b.cart_id, b.boot_id, seqs, [r.ts_s for r in rs], [r.cabin_temp for r in rs],
            [r.door for r in rs], [r.compressor for r in rs], [r.soc_pct for r in rs],
            [payload_hash(r) for r in rs], b.schema_version, b.time_valid)
    last = max(rs, key=lambda r: r.seq)
    async with app.state.pool.acquire() as c:
        async with c.transaction():            # all-or-nothing: 200 means the WHOLE batch is durable
            row = await c.fetchrow(INGEST_SQL, *args)
            conflicts = list(row["conflict_seqs"])
            if conflicts:
                await c.executemany(
                    "INSERT INTO ingest_conflicts (cart_id, boot_id, seq) VALUES ($1,$2,$3)",
                    [(b.cart_id, b.boot_id, s) for s in conflicts])
            await c.execute(STATUS_SQL, b.cart_id, last.ts_s, last.cabin_temp, last.door,
                            last.compressor, last.soc_pct, b.boot_id, last.seq)
    n = len(rs)
    return IngestResult(accepted=row["inserted"], duplicates=n - row["inserted"],
                        conflicts=len(conflicts), acked_through_seq=last.seq)


@router.get("/carts")
async def list_carts():
    async with app.state.pool.acquire() as c:
        rows = await c.fetch("SELECT * FROM cart_status ORDER BY cart_id")
    return [dict(r) for r in rows]


@router.get("/carts/{cart_id}/status")
async def cart_status(cart_id: str):
    async with app.state.pool.acquire() as c:
        r = await c.fetchrow("SELECT * FROM cart_status WHERE cart_id=$1", cart_id)
    if not r:
        raise HTTPException(404, "unknown cart")
    return dict(r)


@router.get("/carts/{cart_id}/telemetry")
async def telemetry(cart_id: str, from_ts_s: float = 0, to_ts_s: float = 1e12,
                    limit: int = Query(1000, le=20000)):
    async with app.state.pool.acquire() as c:
        rows = await c.fetch(
            """SELECT boot_id, seq, ts_s, cabin_temp, door, compressor, soc_pct, time_valid
               FROM telemetry WHERE cart_id=$1 AND ts_s BETWEEN $2 AND $3
               ORDER BY ts_s, boot_id, seq LIMIT $4""", cart_id, from_ts_s, to_ts_s, limit)
    return {"cart_id": cart_id, "count": len(rows), "records": [dict(r) for r in rows]}


@router.get("/carts/{cart_id}/temperature-record")
async def temperature_record(cart_id: str, from_ts_s: float, to_ts_s: float,
                             min_excursion_s: float = 600.0):
    """Customer-facing delivery record. A 'delivery' = (cart, time window): the brief has no delivery IDs."""
    async with app.state.pool.acquire() as c:
        rows = await c.fetch(
            """SELECT DISTINCT ON (ts_s) ts_s, cabin_temp FROM telemetry
               WHERE cart_id=$1 AND ts_s BETWEEN $2 AND $3 ORDER BY ts_s LIMIT 50000""",
            cart_id, from_ts_s, to_ts_s)
    temps = [r["cabin_temp"] for r in rows if r["cabin_temp"] is not None]
    if not temps:
        raise HTTPException(404, "no data in window")
    exc, cov = find_excursions([(r["ts_s"], r["cabin_temp"]) for r in rows], min_excursion_s)
    return {"cart_id": cart_id, "from_ts_s": from_ts_s, "to_ts_s": to_ts_s,
            "min_c": min(temps), "max_c": max(temps), "mean_c": sum(temps) / len(temps),
            "excursion": bool(exc), "excursions": to_dicts(exc), "coverage": cov,
            "rule": {"range_c": [2, 8], "min_excursion_s": min_excursion_s}}


class LiveControl(BaseModel):
    action: str
    hour: Optional[float] = None
    delta_hours: Optional[float] = None
    speed: Optional[float] = None
    link_up: Optional[bool] = None
    cart_id: Optional[str] = "1"


def _require_live() -> LiveFleetSimulator:
    if not getattr(app.state, "live", None):
        raise HTTPException(503, "Live simulator unavailable (missing data/7115_data.csv)")
    return app.state.live


@router.get("/live/state")
async def live_state():
    live = _require_live()
    async with app.state.pool.acquire() as c:
        db_rows = int(await c.fetchval("SELECT count(*) FROM telemetry"))
        conflicts_count = int(await c.fetchval("SELECT count(*) FROM ingest_conflicts"))
        rows = await c.fetch("SELECT * FROM cart_status")
    status_map = {r["cart_id"]: dict(r) for r in rows}
    return {
        "live": live.snapshot(),
        "db_rows": db_rows,
        "conflicts_count": conflicts_count,
        "carts": [status_map.get(cid) for cid in live.carts],
        "cart_ids": live.carts,
    }


@router.post("/live/control")
async def live_control(cmd: LiveControl):
    live = _require_live()
    act = cmd.action
    if act == "play":
        if cmd.speed is not None:
            live.speed = max(1.0, min(1000.0, cmd.speed))
        live.playing = True
    elif act == "pause":
        live.playing = False
    elif act == "speed":
        if cmd.speed is not None:
            live.speed = max(1.0, min(1000.0, cmd.speed))
    elif act == "seek_hour":
        if cmd.hour is None:
            raise HTTPException(400, "hour required")
        live.playing = False
        target = int(round(max(0.0, min(12.0, cmd.hour)) * 360))
        await live.step_to(target, _db_count)
    elif act == "step_hours":
        dh = cmd.delta_hours or 1.0
        target = min(N_STEPS, live.step + int(round(dh * 360)))
        await live.step_to(target, _db_count)
    elif act == "set_link":
        up = True if cmd.link_up is None else bool(cmd.link_up)
        await live.set_link(up, _db_count)
    elif act == "reboot":
        await live.reboot_all(_db_count)
    elif act == "reset":
        await live.reset()
    elif act == "test_duplicate":
        cid = cmd.cart_id or "1"
        body = live.last_batches.get(cid)
        if not body:
            raise HTTPException(400, f"No batch ingested yet for cart {cid}; advance time while online first.")
        res = await _ingest_dict(body)
        return {"test": "duplicate_replay", "cart_id": cid, "result": res}
    elif act == "test_conflict":
        cid = cmd.cart_id or "1"
        body = live.last_batches.get(cid)
        if not body:
            raise HTTPException(400, f"No batch ingested yet for cart {cid}; advance time while online first.")
        mutated = json.loads(json.dumps(body))
        mutated["records"] = [dict(mutated["records"][-1], cabin_temp=99.9)]
        res = await _ingest_dict(mutated)
        return {"test": "payload_conflict", "cart_id": cid, "sent_temp": 99.9, "result": res}
    elif act == "test_bad_schema":
        cid = cmd.cart_id or "1"
        bad = {
            "schema_version": 99,
            "cart_id": cid,
            "boot_id": 1,
            "time_valid": True,
            "records": [{"seq": 0, "ts_s": 0.0, "cabin_temp": 5.0}],
        }
        try:
            await ingest(Batch(**bad))
        except HTTPException as exc:
            return {"test": "unsupported_schema_version", "status_code": exc.status_code, "detail": exc.detail}
    else:
        raise HTTPException(400, f"Unknown action: {act}")
    return await live_state()


@router.get("/live/conflicts")
async def live_conflicts():
    async with app.state.pool.acquire() as c:
        rows = await c.fetch("SELECT id, cart_id, boot_id, seq, seen_at FROM ingest_conflicts ORDER BY id DESC LIMIT 50")
    return [dict(r) for r in rows]


@router.get("/live/artifacts")
async def live_artifacts():
    res_dir = Path(__file__).resolve().parent.parent / "results"
    out = {}
    for name in ("reconcile", "load_test", "cost_model", "size_check", "sim_summary"):
        p = res_dir / f"{name}.json"
        if p.exists():
            data = json.loads(p.read_text())
            if name == "sim_summary" and "per_cart" in data:
                data = {"total": data["total"]}
            out[name] = data
    return out


@router.get("/live/plot/{name}")
async def live_plot(name: str):
    if name not in ("outage_buffer.png", "load_test.png"):
        raise HTTPException(404, "unknown plot")
    p = Path(__file__).resolve().parent.parent / "results" / name
    if not p.exists():
        raise HTTPException(404, "plot not generated yet")
    return FileResponse(p)


app.include_router(router)


@app.get("/", response_class=HTMLResponse)
async def dashboard():
    p = Path(__file__).resolve().parent / "dashboard.html"
    if not p.exists():
        raise HTTPException(404, "dashboard.html missing")
    return HTMLResponse(p.read_text(encoding="utf-8"))


@app.get("/healthz")
async def healthz():
    async with app.state.pool.acquire() as c:
        await c.fetchval("SELECT 1")
    return {"ok": True}
