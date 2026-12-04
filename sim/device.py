"""S = 7115. Simulated gateway: logs every record to the crash-safe buffer, uploads when the link is up.

`post` is any callable taking the batch dict and returning the server's JSON dict; it raises on failure.
That lets the same Device talk to real HTTP (httpx) or to FastAPI's TestClient.
"""
import random

from sim.buffer import RingLog

SCHEMA_VERSION = 1


class PermanentReject(Exception):
    """Server said 4xx: retrying will never help (dead-letter the batch instead of looping forever)."""


class Device:
    def __init__(self, cart_id: str, buf: RingLog, post, batch_every: int = 6, max_batch: int = 300,
                 ack_loss: float = 0.0, rng: random.Random = None):
        self.cart_id, self.buf, self.post = cart_id, buf, post
        self.batch_every, self.max_batch = batch_every, max_batch
        self.ack_loss = ack_loss
        self.rng = rng or random.Random(7115)
        self.stats = dict(sent_batches=0, failed_posts=0, lost_acks=0, rejected=0, max_backlog=0, last_error=None)

    def log(self, ts_s, cabin_temp, door, compressor, soc_pct):
        self.buf.append(ts_s=ts_s, cabin_temp=cabin_temp, door=door, compressor=compressor, soc_pct=soc_pct)
        self.stats["max_backlog"] = max(self.stats["max_backlog"], self.buf.n_unacked)

    def tick(self, link_up: bool):
        """Called once per logged record. Normal cadence: upload every `batch_every` records."""
        if link_up and self.buf.n_unacked >= self.batch_every:
            self.flush()

    def flush(self):
        """Drain the backlog in batches. Stops at the first failure (retry on next tick)."""
        while True:
            recs = self.buf.peek(self.max_batch)
            if not recs:
                return
            body = {"schema_version": SCHEMA_VERSION, "cart_id": self.cart_id,
                    "boot_id": recs[0]["boot_id"], "time_valid": True,
                    "records": [{k: r[k] for k in ("seq", "ts_s", "cabin_temp", "door", "compressor", "soc_pct")}
                                for r in recs]}
            try:
                self.post(body)
                if self.rng.random() < self.ack_loss:     # server stored it, but the reply never arrived
                    self.stats["lost_acks"] += 1
                    raise TimeoutError("ack lost")
            except PermanentReject:
                self.stats["rejected"] += len(recs)
                self.buf.ack(len(recs))
                continue
            except Exception as e:
                self.stats["failed_posts"] += 1
                self.stats["last_error"] = f"{type(e).__name__}: {e}"[:120]
                return
            self.stats["sent_batches"] += 1
            self.buf.ack(len(recs))
