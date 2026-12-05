"""Reference model for lake-frame + lake-codec wire layouts; round-trip checks and golden vectors."""
import random, struct
import crc32c as _c

MASK = {4: (1 << 32) - 1, 8: (1 << 64) - 1}


# ---------------- lake-frame ----------------
def encode_frame(payload, payload_type, raw_length, flags=0):
    assert 1 <= payload_type <= 255 and flags in (0, 1)
    assert len(payload) <= 0xFFFFFFFF - 24
    if not flags & 1:
        assert raw_length == len(payload)
    h = struct.pack("<4sBBHIII", b"LKF1", 1, payload_type, flags, raw_length, len(payload), _c.crc32c(payload))
    return h + struct.pack("<I", _c.crc32c(h)) + payload


def decode_frame(buf, max_payload_bytes):
    if len(buf) < 24:
        raise ValueError("ERR_FRAME_TRUNCATED_HEADER")
    magic, ver, ptype, flags, raw, plen, pcrc, hcrc = struct.unpack_from("<4sBBHIIII", buf, 0)
    if magic != b"LKF1":
        raise ValueError("ERR_FRAME_BAD_MAGIC")
    if ver != 1:
        raise ValueError("ERR_FRAME_BAD_VERSION")
    if flags & 0xFFFE:
        raise ValueError("ERR_FRAME_RESERVED_FLAGS")
    if _c.crc32c(bytes(buf[:20])) != hcrc:
        raise ValueError("ERR_FRAME_HEADER_CRC")
    if ptype == 0:
        raise ValueError("ERR_FRAME_BAD_PAYLOAD_TYPE")
    if plen > 0xFFFFFFFF - 24:
        raise ValueError("ERR_FRAME_LENGTH")
    if not flags & 1 and raw != plen:
        raise ValueError("ERR_FRAME_RAW_LENGTH")
    if plen > max_payload_bytes:
        raise ValueError("ERR_FRAME_PAYLOAD_TOO_LARGE")
    if len(buf) < 24 + plen:
        raise ValueError("ERR_FRAME_TRUNCATED_PAYLOAD")
    payload = memoryview(buf)[24:24 + plen]
    if _c.crc32c(bytes(payload)) != pcrc:
        raise ValueError("ERR_FRAME_PAYLOAD_CRC")
    return ptype, flags, raw, payload, 24 + plen


# ---------------- varints ----------------
def uvarint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def read_uvarint(buf, pos, end):
    n = shift = 0
    for i in range(10):
        if pos >= end:
            raise ValueError("ERR_CODEC_TRUNCATED")
        b = buf[pos]
        pos += 1
        if i == 9 and b > 1:
            raise ValueError("ERR_CODEC_VARINT_OVERFLOW")
        n |= (b & 0x7F) << shift
        shift += 7
        if not b & 0x80:
            if b == 0 and i > 0:
                raise ValueError("ERR_CODEC_VARINT_OVERLONG")
            return n, pos
    raise ValueError("ERR_CODEC_VARINT_OVERFLOW")


def zigzag(s, W):          # s: signed W-bit value
    return ((s << 1) ^ (s >> (W - 1))) & ((1 << W) - 1)


def unzigzag(u):
    return (u >> 1) ^ -(u & 1)


def to_signed(u, W):
    return u - (1 << W) if u >> (W - 1) else u


# ---------------- bit packing (LSB-first) ----------------
def pack_bits(vals, b):
    acc = 0
    for i, v in enumerate(vals):
        acc |= v << (i * b)
    return acc.to_bytes((len(vals) * b + 7) // 8, "little")


def unpack_bits(buf, pos, n, b):
    nbytes = (n * b + 7) // 8
    acc = int.from_bytes(buf[pos:pos + nbytes], "little")
    mask = (1 << b) - 1
    vals = [(acc >> (i * b)) & mask for i in range(n)]
    pad = acc >> (n * b)
    return vals, nbytes, pad


# ---------------- codecs (values are unsigned width-bit ints) ----------------
def enc_dod(vals, width):
    W, M = 8 * width, MASK[width]
    out = bytearray()
    if vals:
        out += uvarint(zigzag(to_signed(vals[0], W), W))
    if len(vals) > 1:
        out += uvarint(zigzag(to_signed((vals[1] - vals[0]) & M, W), W))
    for i in range(2, len(vals)):
        dd = ((vals[i] - vals[i - 1]) - (vals[i - 1] - vals[i - 2])) & M
        out += uvarint(zigzag(to_signed(dd, W), W))
    return bytes(out)


def dec_dod(body, n, width):
    W, M = 8 * width, MASK[width]
    pos, out, delta = 0, [], 0
    for i in range(n):
        u, pos = read_uvarint(body, pos, len(body))
        if u > M:
            raise ValueError("ERR_CODEC_VALUE_RANGE")
        s = unzigzag(u) & M
        if i == 0:
            out.append(s)
        else:
            delta = s if i == 1 else (delta + s) & M
            out.append((out[-1] + delta) & M)
    if pos != len(body):
        raise ValueError("ERR_CODEC_TRAILING_BYTES")
    return out


def enc_for(vals, width, signed):
    W, M = 8 * width, MASK[width]
    out = bytearray()
    for j in range(0, len(vals), 128):
        blk = vals[j:j + 128]
        ref = min(blk, key=lambda v: to_signed(v, W)) if signed else min(blk)
        offs = [(v - ref) & M for v in blk]
        b = max(offs).bit_length()
        out += ref.to_bytes(width, "little") + bytes([b]) + pack_bits(offs, b)
    return bytes(out)


def dec_for(body, n, width):
    W, M = 8 * width, MASK[width]
    pos, out = 0, []
    while len(out) < n:
        nb = min(128, n - len(out))
        if pos + width + 1 > len(body):
            raise ValueError("ERR_CODEC_TRUNCATED")
        ref = int.from_bytes(body[pos:pos + width], "little")
        b = body[pos + width]
        pos += width + 1
        if b > W:
            raise ValueError("ERR_CODEC_BIT_WIDTH")
        need = (nb * b + 7) // 8
        if pos + need > len(body):
            raise ValueError("ERR_CODEC_TRUNCATED")
        offs, used, pad = unpack_bits(body, pos, nb, b)
        if pad:
            raise ValueError("ERR_CODEC_NONZERO_PADDING")
        pos += used
        out += [(ref + o) & M for o in offs]
    if pos != len(body):
        raise ValueError("ERR_CODEC_TRAILING_BYTES")
    return out


def enc_rle(vals, bw):
    """vals: ints < 2**bw. Deterministic segmentation: RLE iff run >= 8 at a segment boundary."""
    out = bytearray([bw])
    n, i, vb = len(vals), 0, (bw + 7) // 8

    def runlen(p):
        q = p
        while q < n and vals[q] == vals[p]:
            q += 1
        return q - p
    while i < n:
        r = runlen(i)
        if r >= 8:
            out += uvarint(r << 1) + vals[i].to_bytes(vb, "little")
            i += r
            continue
        groups, lit = 0, []
        while i < n and runlen(i) < 8:
            g = vals[i:i + 8]
            i += len(g)
            lit += g + [0] * (8 - len(g))
            groups += 1
        out += uvarint((groups << 1) | 1) + pack_bits(lit, bw)
    return bytes(out)


def dec_rle(body, n, max_bw):
    if not body:
        raise ValueError("ERR_CODEC_TRUNCATED")
    bw = body[0]
    if bw > max_bw:
        raise ValueError("ERR_CODEC_BIT_WIDTH")
    pos, out, vb = 1, [], (bw + 7) // 8
    while len(out) < n:
        h, pos = read_uvarint(body, pos, len(body))
        cnt = h >> 1
        if cnt == 0:
            raise ValueError("ERR_CODEC_EMPTY_RUN")
        if h & 1 == 0:
            if cnt > n - len(out):
                raise ValueError("ERR_CODEC_COUNT_MISMATCH")
            if pos + vb > len(body):
                raise ValueError("ERR_CODEC_TRUNCATED")
            v = int.from_bytes(body[pos:pos + vb], "little")
            pos += vb
            if v >> bw:
                raise ValueError("ERR_CODEC_VALUE_RANGE")
            out += [v] * cnt
        else:
            remaining = n - len(out)
            if (cnt - 1) * 8 >= remaining:
                raise ValueError("ERR_CODEC_COUNT_MISMATCH")
            if pos + cnt * bw > len(body):
                raise ValueError("ERR_CODEC_TRUNCATED")
            vals, used, _ = unpack_bits(body, pos, cnt * 8, bw)
            pos += cnt * bw
            take = min(remaining, cnt * 8)
            if any(vals[take:]):
                raise ValueError("ERR_CODEC_NONZERO_PADDING")
            out += vals[:take]
    if pos != len(body):
        raise ValueError("ERR_CODEC_TRAILING_BYTES")
    return out


def block(codec_id, width, n, body):
    return struct.pack("<BBHII", codec_id, width, 0, n, len(body)) + body


if __name__ == "__main__":
    rng = random.Random(1)
    # frame golden vector
    f = encode_frame(b"hello", 0x01, 5)
    print("frame('hello', type=0x01):", f.hex())
    assert decode_frame(f, 1 << 20)[3] == b"hello" and decode_frame(f, 1 << 20)[4] == 29
    e = encode_frame(b"", 0x01, 0)
    print("frame(empty, type=0x01):  ", e.hex())
    for cut in range(len(f)):
        try:
            decode_frame(f[:cut], 1 << 20)
            raise SystemExit("truncation accepted")
        except ValueError:
            pass
    # every single-bit flip must be rejected
    for bit in range(len(f) * 8):
        g = bytearray(f)
        g[bit // 8] ^= 1 << (bit % 8)
        try:
            decode_frame(bytes(g), 1 << 20)
            raise SystemExit(f"bit flip {bit} accepted")
        except ValueError:
            pass
    print("frame: all truncations and single-bit flips rejected")

    # codecs round trip
    def rnd_vals(width, n):
        M = MASK[width]
        kind = rng.choice(["small", "mono", "wild", "edge", "const"])
        if kind == "small":
            return [rng.randrange(0, 50) for _ in range(n)]
        if kind == "mono":
            x, out = rng.randrange(M), []
            for _ in range(n):
                x = (x + rng.randrange(0, 1000)) & M
                out.append(x)
            return out
        if kind == "wild":
            return [rng.randrange(M + 1) for _ in range(n)]
        if kind == "const":
            return [rng.randrange(M + 1)] * n
        return [rng.choice([0, 1, M, M - 1, M >> 1, (M >> 1) + 1]) for _ in range(n)]
    for _ in range(4000):
        width = rng.choice([4, 8])
        n = rng.choice([0, 1, 2, 3, 7, 8, 9, 127, 128, 129, 300])
        v = rnd_vals(width, n)
        assert dec_dod(enc_dod(v, width), n, width) == v
        for signed in (False, True):
            assert dec_for(enc_for(v, width, signed), n, width) == v
        bw = max(v).bit_length() if v else 0
        assert dec_rle(enc_rle(v, bw), n, 8 * width) == v
        bits = [rng.random() < rng.choice([0.01, 0.5, 0.99]) for _ in range(n)]
        bits = [int(b) for b in bits]
        assert dec_rle(enc_rle(bits, 1), n, 1) == bits
    print("codec round trips ok")

    # golden vectors
    ts = [1000, 1010, 1020, 1030, 1041]
    print("DoD int64 [1000,1010,1020,1030,1041]:", block(1, 8, 5, enc_dod(ts, 8)).hex())
    neg = [(-3) & MASK[8], 5, (-3) & MASK[8], 0]
    print("FOR int64 [-3,5,-3,0] signed:", block(2, 8, 4, enc_for(neg, 8, True)).hex())
    print("FOR uint32 [7,7,7] :", block(2, 4, 3, enc_for([7, 7, 7], 4, False)).hex())
    b10 = [1] * 10 + [0, 1, 1]
    print("RLE bool 10x1 then 0,1,1:", block(3, 1, 13, enc_rle(b10, 1)).hex())
    ids = [3] * 9 + [1, 2, 3]
    print("RLE uint32 9x3 then 1,2,3 (bw=2):", block(3, 4, 12, enc_rle(ids, 2)).hex())
    print("uvarint(300):", uvarint(300).hex(), " zigzag64(-1):", zigzag(-1, 64), " zigzag64(1):", zigzag(1, 64))
