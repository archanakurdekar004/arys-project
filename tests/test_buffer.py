"""S = 7115. Gateway buffer: torn writes, restarts, compaction crashes, overflow policy, kill -9."""
import os
import signal
import subprocess
import sys
import time

from sim.buffer import RingLog, is_interesting

ROOT = os.path.dirname(os.path.dirname(__file__))


def fill(buf, n, temp=5.0, t0=0):
    for i in range(n):
        buf.append(ts_s=t0 + i * 10.0, cabin_temp=temp, door=0, compressor=1, soc_pct=80.0)


def test_append_peek_ack(tmp_path):
    b = RingLog(str(tmp_path))
    fill(b, 10)
    assert [r["seq"] for r in b.peek(6)] == list(range(6))
    b.ack(6)
    assert [r["seq"] for r in b.peek(99)] == [6, 7, 8, 9] and b.n_unacked == 4


def test_ack_survives_restart_and_boot_id_increments(tmp_path):
    b = RingLog(str(tmp_path)); fill(b, 10); b.ack(4); b.close()
    b2 = RingLog(str(tmp_path))
    assert b2.boot_id == 2 and b2.n_unacked == 6
    first = b2.peek(1)[0]
    assert (first["boot_id"], first["seq"]) == (1, 4)                       # resumes exactly after the ack


def test_batches_never_mix_boot_ids(tmp_path):
    b = RingLog(str(tmp_path)); fill(b, 3); b.close()
    b2 = RingLog(str(tmp_path)); fill(b2, 3)
    first = b2.peek(99)
    assert {r["boot_id"] for r in first} == {1} and len(first) == 3
    b2.ack(3)
    assert {r["boot_id"] for r in b2.peek(99)} == {2}


def test_torn_write_is_truncated_and_buffer_keeps_working(tmp_path):
    b = RingLog(str(tmp_path)); fill(b, 10); b.close()
    p = tmp_path / "buffer.0.log"
    with open(p, "r+b") as f:
        f.truncate(os.path.getsize(p) - 7)                                  # power cut mid-record
    b2 = RingLog(str(tmp_path))
    assert b2.n_unacked == 9 and b2.truncated_bytes > 0
    fill(b2, 2)                                                             # new boot (2)
    assert b2.n_unacked == 11 and len(b2.peek(99)) == 9                    # batches never mix boots
    b2.ack(9)
    assert [r["boot_id"] for r in b2.peek(99)] == [2, 2]


def test_crc_corruption_in_tail_is_dropped(tmp_path):
    b = RingLog(str(tmp_path)); fill(b, 5); b.close()
    p = tmp_path / "buffer.0.log"
    data = bytearray(p.read_bytes()); data[-3] ^= 0xFF; p.write_bytes(bytes(data))
    assert RingLog(str(tmp_path)).n_unacked == 4


def test_crash_leftovers_from_compaction_are_cleaned(tmp_path):
    b = RingLog(str(tmp_path)); fill(b, 10); b.close()
    (tmp_path / "buffer.1.log").write_bytes(b"half-written new generation")  # crash BEFORE watermark switch
    (tmp_path / "buffer.0.log.tmp").write_bytes(b"x")
    b2 = RingLog(str(tmp_path))
    assert b2.n_unacked == 10 and sorted(os.listdir(tmp_path)) == ["boot_id", "buffer.0.log"]


def test_compaction_preserves_unacked_records(tmp_path):
    cap = 6000
    b = RingLog(str(tmp_path), capacity_bytes=cap)
    fill(b, 30); b.ack(25)                                                  # 5 unacked
    fill(b, 40, t0=1000)                                                    # forces compaction (acked space reclaimed)
    seqs = [r["seq"] for r in b.peek(999)]
    assert seqs == list(range(25, 70)) and b.shed_normal == 0 and b.gen >= 1


def test_overflow_sheds_normal_records_first_and_keeps_excursions(tmp_path):
    b = RingLog(str(tmp_path), capacity_bytes=6000)
    for i in range(400):
        hot = 150 <= i < 170
        b.append(ts_s=i * 10.0, cabin_temp=9.5 if hot else 5.0, door=0, compressor=1, soc_pct=80.0)
    kept = b.peek(10_000)
    hot_kept = [r for r in kept if is_interesting(r)]
    assert b.shed_normal > 0 and b.shed_interesting == 0
    assert len(hot_kept) == 20                                              # every excursion record survived
    assert b.size <= 6000


def test_kill9_leaves_a_valid_prefix(tmp_path):
    code = ("import sys; from sim.buffer import RingLog\n"
            f"b = RingLog({str(tmp_path)!r}, capacity_bytes=10**9)\n"
            "i = 0\n"
            "while True:\n"
            "    b.append(ts_s=i*10.0, cabin_temp=5.0, door=0, compressor=1, soc_pct=80.0); i += 1\n")
    p = subprocess.Popen([sys.executable, "-c", code], cwd=ROOT)
    time.sleep(0.4)
    p.kill(); p.wait()
    b = RingLog(str(tmp_path))
    recs = b.peek(10**9)
    assert len(recs) > 100
    assert [r["seq"] for r in recs] == list(range(len(recs)))               # contiguous, no holes, no garbage
