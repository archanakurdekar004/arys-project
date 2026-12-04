"""S = 7115. Replay the dataset through simulated gateways into the real HTTP API.

  python -m sim.run_sim --csv data/7115_data.csv --url http://localhost:8000 \
      --outage-hours 5 --outage-start-h 3 --ack-loss 0.05
"""
import argparse
import csv
import json
import math
import shutil
import time
from pathlib import Path

import httpx
import pandas as pd

from sim.buffer import RingLog
from sim.device import Device, PermanentReject

B = 180 + (7115 % 121)       # 277 bytes/record on the wire
D = 2 + (7115 % 7)           # 5 h outage to survive


def clean(v):
    return None if v is None or (isinstance(v, float) and math.isnan(v)) else v


def make_post(url, api_key):
    client = httpx.Client(base_url=url, timeout=30,
                          headers={"X-API-Key": api_key} if api_key else {})

    def post(body):
        r = client.post("/v1/ingest/batch", json=body)
        if 400 <= r.status_code < 500:
            raise PermanentReject(r.text)
        r.raise_for_status()
        return r.json()
    return post


def run_cart(cart_id, rows, post, workdir, args, trace_writer=None):
    shutil.rmtree(workdir, ignore_errors=True)
    # capacity from the check calculation: D h * 360 rec/h * (B + 12 B framing) * 2x margin
    cap = args.capacity or int(D * 360 * (B + 12) * 2)
    buf = RingLog(workdir, capacity_bytes=cap)
    dev = Device(cart_id, buf, post, ack_loss=args.ack_loss)
    t_down0 = args.outage_start_h * 3600
    t_down1 = t_down0 + args.outage_hours * 3600
    next_trace = 0
    for ts, temp, door, comp, soc in rows:
        dev.log(ts, temp, door, comp, soc)
        dev.tick(link_up=not (t_down0 <= ts < t_down1))
        if trace_writer and ts >= next_trace:
            trace_writer.writerow([cart_id, ts, buf.n_unacked, buf.unacked_bytes])
            next_trace = ts + 60
    for _ in range(20):                                     # final drain; retry through lost acks
        dev.flush()
        if buf.n_unacked == 0:
            break
    out = dict(cart_id=cart_id, rows=len(rows), left_in_buffer=buf.n_unacked,
               shed_normal=buf.shed_normal, shed_interesting=buf.shed_interesting, **dev.stats)
    buf.close()
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", required=True)
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--api-key", default=None)
    ap.add_argument("--outage-hours", type=float, default=D)
    ap.add_argument("--outage-start-h", type=float, default=3.0)
    ap.add_argument("--ack-loss", type=float, default=0.05)
    ap.add_argument("--capacity", type=int, default=0, help="buffer bytes (0 = computed from D and B)")
    ap.add_argument("--limit-carts", type=int, default=0)
    ap.add_argument("--workdir", default="results/buffers")
    ap.add_argument("--out", default="results/sim_summary.json")
    args = ap.parse_args()

    df = pd.read_csv(args.csv)
    df["cart_id"] = df["cart_id"].astype(str)        # real file has integer ids; the wire/DB use text
    for c in ("cabin_temp", "soc_pct", "door", "compressor"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    post = make_post(args.url, args.api_key)
    Path("results").mkdir(exist_ok=True)
    tf = open("results/buffer_trace.csv", "w", newline="")
    tw = csv.writer(tf)
    tw.writerow(["cart_id", "ts_s", "unacked_records", "unacked_bytes"])
    summary, t0 = [], time.time()
    carts = list(dict.fromkeys(df.cart_id))                 # preserve file order
    if args.limit_carts:
        carts = carts[:args.limit_carts]
    for i, cid in enumerate(carts):
        g = df[df.cart_id == cid]
        rows = [(float(r.ts_s), clean(r.cabin_temp),
                 None if clean(r.door) is None else int(r.door),
                 None if clean(r.compressor) is None else int(r.compressor),
                 clean(r.soc_pct)) for r in g.itertuples()]
        summary.append(run_cart(cid, rows, post, f"{args.workdir}/{cid}", args, tw if i == 0 else None))
        print(f"[{i+1}/{len(carts)}] {cid}: {summary[-1]}", flush=True)
    tf.close()
    total = dict(rows_sent=sum(s["rows"] for s in summary), carts=len(summary),
                 seconds=round(time.time() - t0, 1), outage_hours=args.outage_hours,
                 left_in_buffer=sum(s["left_in_buffer"] for s in summary),
                 lost_acks=sum(s["lost_acks"] for s in summary),
                 shed_normal=sum(s["shed_normal"] for s in summary),
                 shed_interesting=sum(s["shed_interesting"] for s in summary))
    Path(args.out).write_text(json.dumps({"total": total, "per_cart": summary}, indent=1))
    print("TOTAL", total)


if __name__ == "__main__":
    main()
