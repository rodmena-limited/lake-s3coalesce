"""Reference models for lake-s3writer (parts, directory, trailer), lake-s3coalesce and lake-compact."""
import math, random, struct
import crc32c as _c
import xxhash
from codec_ref import encode_frame, decode_frame

MAX_PARTS, ENTRY, TRAILER = 10_000, 32, 64
MAX_FRAMES = (0xFFFFFFFF - TRAILER) // ENTRY


class Writer:
    def __init__(self, part_size, _min=5 * 1024 * 1024, max_parts=MAX_PARTS):
        if not _min <= part_size <= 5 * 1024 ** 3:
            raise ValueError("ERR_S3W_PART_SIZE")
        self.ps, self.max_parts = part_size, max_parts
        self.pending = bytearray()
        self.frames_bytes = 0
        self.entries = []
        self.xxh = xxhash.xxh3_128(seed=0)
        self.next_part, self.closed = 1, False
        self.emitted = 0

    def append_frame(self, frame, field_id, row_count, row_group=0, stream_kind=0):
        if self.closed:
            raise RuntimeError("ERR_S3W_CLOSED")
        ptype, flags, raw, payload, used = decode_frame(frame, 0xFFFFFFFF)  # header + CRC checks
        if used != len(frame):
            raise ValueError("ERR_S3W_FRAME_LENGTH")
        if len(self.entries) + 1 > MAX_FRAMES:
            raise OverflowError("ERR_S3W_MAX_FRAMES")
        projected = self.frames_bytes + len(frame) + (len(self.entries) + 1) * ENTRY + TRAILER
        if math.ceil(projected / self.ps) > self.max_parts:
            raise OverflowError("ERR_S3_MAX_PARTS_EXCEEDED")
        self.entries.append(struct.pack("<QIIIIBBHI", self.frames_bytes, len(frame), field_id, row_group,
                                        row_count, ptype, stream_kind, 0, 0))
        self.frames_bytes += len(frame)
        self.xxh.update(frame)
        self.pending += frame

    def finish(self):
        if self.closed:
            raise RuntimeError("ERR_S3W_CLOSED")
        directory = b"".join(self.entries)
        t = struct.pack("<4sHHIIQII", b"LKFT", 1, 0, len(self.entries), len(directory), self.frames_bytes,
                        _c.crc32c(directory), 0)
        t += self.xxh.digest()                       # canonical (big-endian) XXH128
        t += struct.pack("<II", len(directory) + TRAILER, 0)
        t += struct.pack("<I", _c.crc32c(t)) + b"LKEN"
        assert len(t) == TRAILER
        self.pending += directory + t
        self.closed = True
        self.object_size = self.frames_bytes + len(directory) + TRAILER

    def poll_part(self):
        if len(self.pending) >= self.ps:
            n = self.ps
        elif self.closed and self.pending:
            n = len(self.pending)
        else:
            return None
        data = bytes(self.pending[:n])
        del self.pending[:n]
        self.emitted += n
        final = self.closed and not self.pending
        pn = self.next_part
        self.next_part += 1
        assert 1 <= pn <= self.max_parts
        return dict(part_number=pn, payload=data, size_bytes=n, is_final=final,
                    xxh3_64=xxhash.xxh3_64_intdigest(data), crc32c=_c.crc32c(data))


def parse_trailer(tail, object_size=None):
    if len(tail) < TRAILER:
        raise ValueError("ERR_S3W_TRUNCATED_TRAILER")
    t = bytes(tail[-TRAILER:])
    magic, ver, rsv, nframes, dbytes, doff, dcrc, rsv2 = struct.unpack_from("<4sHHIIQII", t, 0)
    digest = t[32:48]
    ftl, rsv3, tcrc = struct.unpack_from("<III", t, 48)
    if t[60:] != b"LKEN" or magic != b"LKFT":
        raise ValueError("ERR_S3W_BAD_MAGIC")
    if ver != 1 or rsv or rsv2 or rsv3:
        raise ValueError("ERR_S3W_BAD_VERSION")
    if _c.crc32c(t[:56]) != tcrc:
        raise ValueError("ERR_S3W_TRAILER_CRC")
    if dbytes != nframes * ENTRY or ftl != dbytes + TRAILER:
        raise ValueError("ERR_S3W_TRAILER_INCONSISTENT")
    if object_size is not None and object_size != doff + dbytes + TRAILER:
        raise ValueError("ERR_S3W_OBJECT_SIZE")
    return dict(frame_count=nframes, directory_bytes=dbytes, directory_offset=doff, directory_crc32c=dcrc,
                object_xxh3_128=digest, object_size=doff + dbytes + TRAILER,
                directory_in_tail=len(tail) >= dbytes + TRAILER)


def parse_directory(dbuf, info):
    if len(dbuf) != info["directory_bytes"] or _c.crc32c(bytes(dbuf)) != info["directory_crc32c"]:
        raise ValueError("ERR_S3W_DIRECTORY_CRC")
    out, expect = [], 0
    for i in range(info["frame_count"]):
        off, ln, fid, rg, rc, pt, sk, r1, r2 = struct.unpack_from("<QIIIIBBHI", dbuf, i * ENTRY)
        if off != expect or ln < 24 or pt == 0 or r1 or r2:
            raise ValueError("ERR_S3W_DIRECTORY_ENTRY")
        expect = off + ln
        out.append((off, ln, fid, rg, rc, pt, sk))
    if expect != info["directory_offset"]:
        raise ValueError("ERR_S3W_DIRECTORY_ENTRY")
    return out


def sim_writer(rng, part_size, max_parts):
    w = Writer(part_size, _min=64, max_parts=max_parts)
    parts, frames, rejected = [], [], False
    for i in range(rng.randint(0, 40)):
        payload = rng.randbytes(rng.choice([0, 1, 10, 100, 700]))
        f = encode_frame(payload, 1 + rng.randrange(5), len(payload))
        try:
            w.append_frame(f, field_id=i + 1, row_count=len(payload), row_group=i // 4)
            frames.append(f)
        except OverflowError:
            rejected = True
            break
        if rng.random() < 0.5:
            while (p := w.poll_part()):
                parts.append(p)
    w.finish()
    while (p := w.poll_part()):
        parts.append(p)
    obj = b"".join(p["payload"] for p in parts)
    assert len(obj) == w.object_size
    assert [p["part_number"] for p in parts] == list(range(1, len(parts) + 1))
    assert 1 <= len(parts) <= max_parts, (len(parts), max_parts)
    assert all(p["size_bytes"] == part_size for p in parts[:-1])
    assert 0 < parts[-1]["size_bytes"] <= part_size
    assert [p["is_final"] for p in parts] == [False] * (len(parts) - 1) + [True]
    info = parse_trailer(obj[-min(len(obj), 4096):], object_size=len(obj))
    d = obj[info["directory_offset"]:info["directory_offset"] + info["directory_bytes"]]
    entries = parse_directory(d, info)
    assert len(entries) == len(frames)
    for (off, ln, *_), f in zip(entries, frames):
        assert obj[off:off + ln] == f
    assert xxhash.xxh3_128_digest(obj[:info["directory_offset"]]) == info["object_xxh3_128"]
    return rejected


# ---------------- coalesce ----------------
def coalesce(spans, hole=65536, cap=8 * 1024 * 1024):
    ids = [s[0] for s in spans]
    if len(set(ids)) != len(ids):
        raise ValueError("ERR_S3C_DUPLICATE_SPAN_ID")
    empty = sorted(s[0] for s in spans if s[2] == 0)
    live = sorted(((o, l, i) for i, o, l in spans if l > 0))
    reqs, cur = [], None
    for o, l, i in live:
        end = o + l
        if cur and o <= cur["end"] + hole and (end <= cur["end"] or end - cur["start"] <= cap):
            cur["end"] = max(cur["end"], end)
        else:
            cur = dict(start=o, end=end, slices=[])
            reqs.append(cur)
        cur["slices"].append((i, o - cur["start"], l))
    for r in reqs:
        r["header"] = f"bytes={r['start']}-{r['end'] - 1}"
        r["expected_bytes"] = r["end"] - r["start"]
    return reqs, empty


def split(req, body):
    if len(body) != req["expected_bytes"]:
        raise ValueError("ERR_TRUNCATED_RANGE_RESPONSE")
    mv = memoryview(body)
    return {i: mv[ro:ro + l] for i, ro, l in req["slices"]}


def sim_coalesce(rng):
    size = rng.randint(1, 5000)
    obj = rng.randbytes(size)
    hole, cap = rng.choice([0, 1, 16, 200]), rng.choice([1, 64, 512, 10_000])
    spans = []
    for i in range(rng.randint(0, 25)):
        o = rng.randrange(size)
        spans.append((i * 7, o, rng.choice([0, 1, 5, 50, 900, size]) if rng.random() < 0.9 else 0))
    spans = [(i, o, min(l, size - o)) for i, o, l in spans]
    reqs, empty = coalesce(spans, hole, cap)
    got = {}
    for r in reqs:
        assert r["expected_bytes"] <= cap or len({(ro, l) for _, ro, l in r["slices"] if ro == 0 and l == r["expected_bytes"]}) >= 1
        got.update(split(r, obj[r["start"]:r["end"]]))
        try:
            split(r, obj[r["start"]:r["end"] - 1])
            raise SystemExit("short body accepted")
        except ValueError:
            pass
    for i, o, l in spans:
        if l:
            assert bytes(got[i]) == obj[o:o + l]
        else:
            assert i in empty and i not in got
    assert [r["start"] for r in reqs] == sorted(r["start"] for r in reqs)
    naive = sum(1 for s in spans if s[2])
    return naive, len(reqs)


# ---------------- compaction ----------------
def plan(objects, target, min_group, max_group, ratio, budget, overhead):
    keys = [o["key"] for o in objects]
    assert len(set(keys)) == len(keys)
    tasks = []
    for level in sorted({o["level"] for o in objects}):
        elig = []
        for o in objects:
            if o["level"] != level:
                continue
            assert o["deleted"] <= o["rows"]
            o["dead"] = o["size"] * o["deleted"] // o["rows"] if o["rows"] else 0
            o["live"] = o["size"] - o["dead"]
            o["small"] = 2 * o["size"] < target
            o["tomb"] = (o["deleted"] / max(o["rows"], 1)) >= ratio
            if o["small"] or o["tomb"]:
                elig.append(o)
        elig.sort(key=lambda o: (-o["live"], o["key"]))
        bins = []
        for o in elig:
            for b in bins:
                if b["live"] + o["live"] <= target and len(b["objs"]) < max_group:
                    break
            else:
                b = dict(live=0, objs=[])
                bins.append(b)
            b["objs"].append(o)
            b["live"] += o["live"]
        for b in bins:
            groups = [b["objs"]] if len(b["objs"]) >= min_group else [[o] for o in b["objs"] if o["tomb"]]
            for g in groups:
                g = sorted(g, key=lambda o: o["key"])
                tasks.append(dict(level=level, keys=[o["key"] for o in g], input_bytes=sum(o["size"] for o in g),
                                  live_bytes=sum(o["live"] for o in g),
                                  reclaim=sum(o["dead"] for o in g) + (len(g) - 1) * overhead,
                                  kind="MERGE" if len(g) > 1 else "TOMBSTONE_REWRITE"))
    tasks.sort(key=lambda t: (-t["reclaim"], t["keys"][0]))
    out, cum = [], 0
    for t in tasks:
        if cum >= budget:
            break
        out.append(t)
        cum += t["input_bytes"]
    return out


def sim_compact(rng):
    MB = 1 << 20
    target = 512 * MB
    objs = []
    for i in range(rng.randint(0, 60)):
        rows = rng.choice([0, 1, 1000, 10 ** 6])
        objs.append(dict(key=f"obj-{rng.randrange(10 ** 6):06d}-{i}", size=rng.choice([1, 5, 40, 200, 300, 600, 2000]) * MB,
                         rows=rows, deleted=rng.randint(0, rows) if rng.random() < 0.4 else 0, level=rng.randrange(2)))
    args = dict(target=target, min_group=rng.choice([2, 3, 5]), max_group=rng.choice([5, 10, 50]),
                ratio=rng.choice([0.1, 0.3, 1.0]), budget=rng.choice([1, 1000, 5000, 10 ** 6]) * MB, overhead=4 * MB)
    p1 = plan([dict(o) for o in objs], **args)
    shuffled = [dict(o) for o in objs]
    rng.shuffle(shuffled)
    p2 = plan(shuffled, **args)
    assert p1 == p2, "plan depends on input order"
    seen, cum = set(), 0
    for t in p1:
        assert not seen & set(t["keys"])
        seen |= set(t["keys"])
        assert cum < args["budget"]
        cum += t["input_bytes"]
        if t["kind"] == "MERGE":
            assert args["min_group"] <= len(t["keys"]) <= args["max_group"] and t["live_bytes"] <= target
        else:
            assert len(t["keys"]) == 1
    assert [-t["reclaim"] for t in p1] == sorted(-t["reclaim"] for t in p1)
    return len(p1)


if __name__ == "__main__":
    rng = random.Random(5)
    rej = sum(sim_writer(rng, rng.choice([64, 100, 257, 1000]), rng.choice([3, 5, 12, 10_000])) for _ in range(6000))
    print(f"s3writer: 6000 simulated objects ok ({rej} hit the part ceiling and still finished within it)")
    # the draft's check (ceil((frames_bytes+len)/part_size) <= max) lets finish() overflow the ceiling:
    ps, mx = 100, 3
    f = encode_frame(bytes(276), 1, 276)                       # exactly 300 bytes = 3 parts of frames alone
    assert math.ceil(len(f) / ps) <= mx
    print("draft part check admits a 300-byte frame at part_size=100,max_parts=3; with the 96-byte footer the object needs",
          math.ceil((len(f) + ENTRY + TRAILER) / ps), "parts")
    w = Writer(5 * 1024 * 1024)
    w.finish()
    p = w.poll_part()
    print("empty object:", p["size_bytes"], "bytes, parts=1, final =", p["is_final"], "| trailer hex:", p["payload"].hex())
    print("max frames whose footer fits a 65536-byte tail read:", (65536 - TRAILER) // ENTRY)
    tot = [sim_coalesce(rng) for _ in range(20000)]
    print("coalesce: 20000 random plans ok; GETs naive", sum(t[0] for t in tot), "-> coalesced", sum(t[1] for t in tot))
    r, e = coalesce([(1, 0, 100), (2, 150, 50), (3, 70000, 10), (4, 5, 0)])
    print("example:", [(x["header"], x["expected_bytes"], x["slices"]) for x in r], "empty:", e)
    n = sum(sim_compact(rng) for _ in range(5000))
    print("compact: 5000 random plans deterministic under input shuffling;", n, "tasks checked")
