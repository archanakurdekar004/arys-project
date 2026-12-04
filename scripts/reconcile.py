"""S = 7115. Headline proof: every row the devices logged is in the DB exactly once.
Usage: python scripts/reconcile.py <csv> [--carts N]"""
import argparse, asyncio, json, os, sys
import asyncpg, pandas as pd

async def main(a):
    df = pd.read_csv(a.csv)
    df["cart_id"] = df["cart_id"].astype(str)
    carts = list(dict.fromkeys(df.cart_id))[: a.carts or None]
    df = df[df.cart_id.isin(carts)]
    c = await asyncpg.connect(os.getenv("DATABASE_URL", "postgresql://cart:cart@localhost:5432/cart"))
    n_db = await c.fetchval("SELECT count(*) FROM telemetry WHERE cart_id = ANY($1)", carts)
    n_pk = await c.fetchval("SELECT count(*) FROM (SELECT DISTINCT cart_id, boot_id, seq FROM telemetry WHERE cart_id = ANY($1)) x", carts)
    d_db = await c.fetchval("SELECT count(*) FROM (SELECT DISTINCT cart_id, ts_s FROM telemetry WHERE cart_id = ANY($1)) x", carts)
    conf = await c.fetchval("SELECT count(*) FROM ingest_conflicts")
    per_db = {r["cart_id"]: r["n"] for r in await c.fetch("SELECT cart_id, count(*) n FROM telemetry GROUP BY 1")}
    per_csv = df.groupby("cart_id").size().to_dict()
    bad = {k: (per_csv[k], per_db.get(k, 0)) for k in per_csv if per_csv[k] != per_db.get(k, 0)}
    res = dict(carts=len(carts), rows_in_csv=len(df), rows_in_db=n_db, distinct_keys_in_db=n_pk,
               lost=len(df) - n_db, transport_duplicates=n_db - n_pk, key_conflicts=conf,
               distinct_cart_ts_csv=len(df.drop_duplicates(["cart_id", "ts_s"])), distinct_cart_ts_db=d_db,
               carts_with_mismatch=bad)
    res["PASS"] = (n_db == len(df) and n_pk == n_db and conf == 0 and not bad)
    os.makedirs("results", exist_ok=True)
    json.dump(res, open("results/reconcile.json", "w"), indent=1)
    print(json.dumps(res, indent=1))
    sys.exit(0 if res["PASS"] else 1)

ap = argparse.ArgumentParser(); ap.add_argument("csv"); ap.add_argument("--carts", type=int, default=0)
asyncio.run(main(ap.parse_args()))
