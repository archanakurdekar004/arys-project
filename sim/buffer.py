"""S = 7115. Crash-safe append-only buffer for the gateway (simulated flash).

Design (all of it is testable):
  * record framing   : <len u32><crc32 u32><json payload>; a torn tail is detected by CRC and truncated
  * ack watermark    : separate file, replaced atomically (write tmp, fsync, os.replace)
  * compaction       : rewrites unacked records into a NEW generation file, then switches the watermark
                       to (new_gen, 0) atomically. A power cut at any step leaves a valid old OR new state.
  * boot_id          : persisted counter, +1 per boot. seq restarts at 0 each boot, so we never need to
                       persist seq per record - (boot_id, seq) is unique forever.
  * overflow policy  : if full, thin out 'normal' records first; excursion-relevant records are kept
                       until nothing else is left.
"""
from collections import deque
import json
import os
import struct
import time
import zlib

HDR = struct.Struct("<II")


def is_interesting(rec: dict) -> bool:
    """Records that matter for a delivery's temperature record. Shed these LAST."""
    t = rec.get("cabin_temp")
    return (t is not None and (t < 2.0 or t > 8.0)) or rec.get("door") == 1   # assumes door 1 = open


def _atomic_write(path: str, data: bytes):
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    for attempt in range(10):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.01 * (attempt + 1))


class RingLog:
    def __init__(self, dirpath: str, capacity_bytes: int = 1_040_000, fsync_every: int = 0):
        os.makedirs(dirpath, exist_ok=True)
        self.dir = dirpath
        self.capacity = capacity_bytes
        self.fsync_every = fsync_every
        self._since_sync = 0
        self.shed_normal = 0
        self.shed_interesting = 0
        self.truncated_bytes = 0
        self.boot_id = self._next_boot_id()
        self.seq = 0
        self._recover()

    # ---- persistent small state ----
    @property
    def _wm_path(self):
        return os.path.join(self.dir, "watermark.json")

    def _path(self, gen):
        return os.path.join(self.dir, f"buffer.{gen}.log")

    def _next_boot_id(self) -> int:
        p = os.path.join(self.dir, "boot_id")
        n = int(open(p).read()) + 1 if os.path.exists(p) else 1
        _atomic_write(p, str(n).encode())
        return n

    def _write_wm(self, gen, off):
        self.gen, self.wm_off = gen, off
        _atomic_write(self._wm_path, json.dumps({"gen": gen, "off": off}).encode())

    # ---- recovery ----
    def _recover(self):
        gen, off = 0, 0
        if os.path.exists(self._wm_path):
            try:
                d = json.load(open(self._wm_path))
                gen, off = d["gen"], d["off"]
            except Exception:
                gen, off = 0, 0
        self.gen, self.wm_off = gen, off
        for fn in os.listdir(self.dir):                       # stale generations / tmp files
            if fn.startswith("buffer.") and fn != os.path.basename(self._path(gen)):
                os.remove(os.path.join(self.dir, fn))
        path = self._path(gen)
        open(path, "ab").close()
        valid_end, n_unacked = 0, 0
        self._queue = deque()
        for start, end, rec in self._scan(path, 0):
            valid_end = end
            if start >= self.wm_off:
                n_unacked += 1
                self._queue.append((end, rec))
        real = os.path.getsize(path)
        if real > valid_end:                                  # torn / corrupt tail
            self.truncated_bytes = real - valid_end
            with open(path, "r+b") as f:
                f.truncate(valid_end)
        self.wm_off = min(self.wm_off, valid_end)
        self.size, self.n_unacked = valid_end, n_unacked
        self._f = open(path, "ab")

    @staticmethod
    def _scan(path, start):
        """Yield (start_off, end_off, record) for valid records; stop at the first bad one."""
        with open(path, "rb") as f:
            f.seek(start)
            off = start
            while True:
                h = f.read(HDR.size)
                if len(h) < HDR.size:
                    return
                ln, crc = HDR.unpack(h)
                payload = f.read(ln)
                if len(payload) < ln or zlib.crc32(payload) != crc:
                    return
                end = off + HDR.size + ln
                yield off, end, json.loads(payload)
                off = end

    @staticmethod
    def _blob(rec: dict) -> bytes:
        p = json.dumps(rec, separators=(",", ":")).encode()
        return HDR.pack(len(p), zlib.crc32(p)) + p

    # ---- public API ----
    @property
    def unacked_bytes(self):
        return self.size - self.wm_off

    def append(self, **fields) -> dict:
        rec = {"boot_id": self.boot_id, "seq": self.seq, **fields}
        blob = self._blob(rec)
        if self.size + len(blob) > self.capacity:
            self._compact(need=len(blob))
        self._f.write(blob)
        self._f.flush()
        self._since_sync += 1
        if self.fsync_every and self._since_sync >= self.fsync_every:
            os.fsync(self._f.fileno())
            self._since_sync = 0
        self.size += len(blob)
        self.n_unacked += 1
        self._queue.append((self.size, rec))
        self.seq += 1
        return rec

    def peek(self, max_n: int) -> list:
        """Oldest unacked records that share one boot_id (a batch header carries a single boot_id)."""
        out, boot = [], None
        for _, r in self._queue:
            boot = r["boot_id"] if boot is None else boot
            if r["boot_id"] != boot or len(out) >= max_n:
                break
            out.append(r)
        return out

    def ack(self, n: int):
        """Server confirmed the first n unacked records are durable."""
        if n <= 0:
            return
        end = self.wm_off
        for _ in range(min(n, len(self._queue))):
            end, _ = self._queue.popleft()
        self._write_wm(self.gen, end)
        self.n_unacked -= n

    def close(self):
        self._f.close()

    # ---- compaction + overflow ----
    def _compact(self, need: int):
        recs = [r for _, r in self._queue]
        blobs = [self._blob(r) for r in recs]
        budget = int(self.capacity * 0.8) - need
        if sum(map(len, blobs)) > budget:
            recs, blobs = self._shed(recs, blobs, budget)
        old, new_gen = self._path(self.gen), self.gen + 1
        _atomic_write(self._path(new_gen), b"".join(blobs))   # new file complete + fsynced FIRST
        self._f.close()
        self._write_wm(new_gen, 0)                            # atomic switch point
        os.remove(old)
        self._queue = deque()
        off = 0
        for r, bl in zip(recs, blobs):
            off += len(bl)
            self._queue.append((off, r))
        self.size, self.n_unacked = off, len(recs)
        self._f = open(self._path(new_gen), "ab")

    def _shed(self, recs, blobs, budget):
        keep = [True] * len(recs)
        total = sum(map(len, blobs))
        normal = [i for i, r in enumerate(recs) if not is_interesting(r)]
        while total > budget and normal:                      # thin normal data, oldest first
            drop = normal[1::2] or normal
            for i in drop:
                if total <= budget:
                    break
                keep[i] = False
                total -= len(blobs[i])
                self.shed_normal += 1
            normal = [i for i in normal if keep[i]]
        for i in range(len(recs)):                            # last resort: oldest excursion data
            if total <= budget:
                break
            if keep[i]:
                keep[i] = False
                total -= len(blobs[i])
                self.shed_interesting += 1
        idx = [i for i in range(len(recs)) if keep[i]]
        return [recs[i] for i in idx], [blobs[i] for i in idx]
