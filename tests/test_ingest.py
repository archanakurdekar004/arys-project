"""S = 7115. Ingestion contract: versioning, idempotency, replay, ordering, conflicts."""
from tests.conftest import mk_batch, q


def count(cart="T1"):
    return q("SELECT count(*) FROM telemetry WHERE cart_id=$1", cart)


def test_basic_then_exact_duplicate(clean):
    r = clean.post("/v1/ingest/batch", json=mk_batch(seqs=range(10))).json()
    assert (r["accepted"], r["duplicates"], r["conflicts"], r["acked_through_seq"]) == (10, 0, 0, 9)
    r = clean.post("/v1/ingest/batch", json=mk_batch(seqs=range(10))).json()
    assert (r["accepted"], r["duplicates"]) == (0, 10)
    assert count() == 10


def test_overlapping_and_out_of_order_batches(clean):
    clean.post("/v1/ingest/batch", json=mk_batch(seqs=range(5, 10)))          # later data first
    r = clean.post("/v1/ingest/batch", json=mk_batch(seqs=range(0, 8))).json()  # overlaps 5..7
    assert (r["accepted"], r["duplicates"]) == (5, 3)
    assert count() == 10


def test_same_key_different_payload_is_a_conflict_and_original_is_kept(clean):
    clean.post("/v1/ingest/batch", json=mk_batch(seqs=[0, 1, 2], temp=5.0))
    r = clean.post("/v1/ingest/batch", json=mk_batch(seqs=[1, 2, 3], temp=9.9)).json()
    assert (r["accepted"], r["duplicates"], r["conflicts"]) == (1, 2, 2)
    assert q("SELECT cabin_temp FROM telemetry WHERE cart_id='T1' AND seq=1") == 5.0   # not overwritten
    assert q("SELECT count(*) FROM ingest_conflicts") == 2


def test_unsupported_schema_version_rejected(clean):
    b = mk_batch(); b["schema_version"] = 99
    r = clean.post("/v1/ingest/batch", json=b)
    assert r.status_code == 400 and r.json()["detail"]["supported"] == [1]


def test_missing_required_field_rejected(clean):
    b = mk_batch(); del b["cart_id"]
    assert clean.post("/v1/ingest/batch", json=b).status_code == 422
    b = mk_batch(); del b["records"][0]["ts_s"]
    assert clean.post("/v1/ingest/batch", json=b).status_code == 422


def test_unknown_fields_are_ignored_for_forward_compat(clean):
    b = mk_batch(future_batch_field="x")
    b["records"][0]["fan_rpm"] = 1200                                         # a v1.1 device
    assert clean.post("/v1/ingest/batch", json=b).status_code == 200


def test_empty_batch_and_duplicate_seq_in_batch_rejected(clean):
    assert clean.post("/v1/ingest/batch", json=mk_batch(seqs=[])).status_code == 422
    b = mk_batch(seqs=[1, 1])
    assert clean.post("/v1/ingest/batch", json=b).status_code == 400


def test_status_never_regresses_on_replay(clean):
    clean.post("/v1/ingest/batch", json=mk_batch(seqs=range(10, 20)))
    clean.post("/v1/ingest/batch", json=mk_batch(seqs=range(0, 10)))         # old data arrives late
    s = clean.get("/v1/carts/T1/status").json()
    assert s["last_seq"] == 19


def test_new_boot_is_a_new_keyspace_and_old_backlog_does_not_regress_status(clean):
    clean.post("/v1/ingest/batch", json=mk_batch(boot=1, seqs=range(5)))
    clean.post("/v1/ingest/batch", json=mk_batch(boot=2, seqs=range(5)))      # same seqs, new boot
    clean.post("/v1/ingest/batch", json=mk_batch(boot=1, seqs=range(5, 9)))   # late backlog from boot 1
    assert count() == 14
    s = clean.get("/v1/carts/T1/status").json()
    assert (s["last_boot_id"], s["last_seq"]) == (2, 4)


def test_null_sensor_values_are_stored(clean):
    b = mk_batch(seqs=[0]); b["records"][0]["cabin_temp"] = None
    assert clean.post("/v1/ingest/batch", json=b).status_code == 200


def test_temperature_record_flags_excursion(clean):
    # 25 min above 8 C at 10 s sampling
    b = mk_batch(seqs=range(200), temp=5.0)
    for r in b["records"][30:180]:
        r["cabin_temp"] = 8.9
    clean.post("/v1/ingest/batch", json=b)
    r = clean.get("/v1/carts/T1/temperature-record", params={"from_ts_s": 0, "to_ts_s": 2000}).json()
    assert r["excursion"] is True and r["excursions"][0]["kind"] == "high"
    assert r["excursions"][0]["duration_s"] >= 600
    assert r["coverage"]["gaps_over_limit"] == 0


def test_temperature_record_ignores_short_blips(clean):
    b = mk_batch(seqs=range(100), temp=5.0)
    for r in b["records"][10:20]:
        r["cabin_temp"] = 9.0                                                # 90 s only
    clean.post("/v1/ingest/batch", json=b)
    r = clean.get("/v1/carts/T1/temperature-record", params={"from_ts_s": 0, "to_ts_s": 2000}).json()
    assert r["excursion"] is False and r["max_c"] == 9.0
