"""S = 7115. Whole path: device buffer -> HTTP API -> Postgres, with outages, lost acks and reboots."""
import random

from sim.buffer import RingLog
from sim.device import Device, PermanentReject
from tests.conftest import q


def poster(client):
    def post(body):
        r = client.post("/v1/ingest/batch", json=body)
        if 400 <= r.status_code < 500:
            raise PermanentReject(r.text)
        r.raise_for_status()
        return r.json()
    return post


def run(dev, n, outage=(3600, 10800), t0=0, drain=True):
    for i in range(n):
        ts = t0 + i * 10.0
        dev.log(ts, 5.0, 0, 1, 80.0)
        dev.tick(link_up=not (outage[0] <= ts < outage[1]))
    for _ in range(30 if drain else 0):
        dev.flush()
        if dev.buf.n_unacked == 0:
            break


def test_two_hour_outage_with_lost_acks_loses_nothing_and_duplicates_nothing(clean, tmp_path):
    dev = Device("E1", RingLog(str(tmp_path)), poster(clean), ack_loss=0.2, rng=random.Random(1))
    run(dev, 2000)
    assert dev.buf.n_unacked == 0 and dev.stats["lost_acks"] > 0 and dev.stats["max_backlog"] >= 700
    assert q("SELECT count(*) FROM telemetry WHERE cart_id='E1'") == 2000
    assert q("SELECT count(DISTINCT (boot_id, seq)) FROM telemetry WHERE cart_id='E1'") == 2000
    assert q("SELECT count(*) FROM ingest_conflicts") == 0


def test_crash_after_send_before_ack_resends_but_stores_once(clean, tmp_path):
    post = poster(clean)
    b = RingLog(str(tmp_path))
    for i in range(50):
        b.append(ts_s=i * 10.0, cabin_temp=5.0, door=0, compressor=1, soc_pct=80.0)
    recs = b.peek(50)
    post({"schema_version": 1, "cart_id": "E2", "boot_id": recs[0]["boot_id"], "records":
          [{k: r[k] for k in ("seq", "ts_s", "cabin_temp", "door", "compressor", "soc_pct")} for r in recs]})
    b.close()                                                               # power lost BEFORE ack()
    dev = Device("E2", RingLog(str(tmp_path)), post)                        # reboot: new boot_id, old records resent
    run(dev, 20, outage=(0, 0), t0=1000)
    assert q("SELECT count(*) FROM telemetry WHERE cart_id='E2'") == 70      # 50 once + 20 new
    assert q("SELECT count(DISTINCT boot_id) FROM telemetry WHERE cart_id='E2'") == 2


def test_reboot_during_outage_keeps_the_backlog(clean, tmp_path):
    post = poster(clean)
    b = RingLog(str(tmp_path))
    dev = Device("E3", b, post)
    run(dev, 300, outage=(0, 10**9), drain=False)                           # link down the whole time
    assert q("SELECT count(*) FROM telemetry WHERE cart_id='E3'") == 0
    b.close()
    dev2 = Device("E3", RingLog(str(tmp_path)), post)                       # reboot, link comes back
    run(dev2, 100, outage=(0, 0), t0=5000)
    assert q("SELECT count(*) FROM telemetry WHERE cart_id='E3'") == 400


def test_permanent_reject_does_not_loop_forever(clean, tmp_path):
    def bad_post(body):
        raise PermanentReject("schema")
    dev = Device("E4", RingLog(str(tmp_path)), bad_post)
    run(dev, 30, outage=(0, 0))
    assert dev.stats["rejected"] == 30 and dev.buf.n_unacked == 0
