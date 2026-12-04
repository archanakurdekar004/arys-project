"""S = 7115"""
import asyncio
import os

import asyncpg
import pytest
from fastapi.testclient import TestClient

DSN = os.getenv("DATABASE_URL", "postgresql://cart:cart@localhost:5432/cart")
os.environ["DATABASE_URL"] = DSN
os.environ.setdefault("LIVE_SIM", "0")


def q(sql, *args, fetch=False):
    async def go():
        c = await asyncpg.connect(DSN)
        try:
            return await (c.fetch(sql, *args) if fetch else c.fetchval(sql, *args))
        finally:
            await c.close()
    return asyncio.run(go())


@pytest.fixture(scope="session")
def client():
    try:
        q("SELECT 1")
    except Exception:
        pytest.skip("Postgres not reachable (set DATABASE_URL)")
    from app.main import app
    with TestClient(app) as c:
        yield c


@pytest.fixture
def clean(client):
    q("TRUNCATE telemetry, cart_status, ingest_conflicts")
    return client


def mk_batch(cart="T1", boot=1, seqs=range(5), temp=5.0, t0=0.0, **extra):
    return {"schema_version": 1, "cart_id": cart, "boot_id": boot, **extra,
            "records": [{"seq": s, "ts_s": t0 + s * 10.0, "cabin_temp": temp, "door": 0,
                         "compressor": 1, "soc_pct": 80.0} for s in seqs]}
