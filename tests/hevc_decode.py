"""Check the pure Blood HEVC decoder against FFmpeg, byte for byte.

Usage: python3 tests/hevc_decode.py /absolute/path/to/bmpeg [filter ...]

FFmpeg and libx265 make the fixtures and the reference pictures. The converter runs without FFmpeg
on its PATH. A filter keeps the cases whose name contains it. Set HEVC_SPEED=1 to time the decoder
next to FFmpeg's. HEVC_SEED=n picks the noise that fills the pictures (default 7).
"""
import os
import random
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

binary = Path(sys.argv[1]).resolve()
only = sys.argv[2:]
work = Path(tempfile.mkdtemp(prefix="hevc_decode_"))
SEED = int(os.environ.get("HEVC_SEED", "7"))
failures = []
counts = {"pass": 0, "fail": 0}


def ffmpeg(*args):
    return subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", *args],
                          capture_output=True, timeout=300)


def make(name, size, frames, x265, source="testsrc2", noise=12, extra=()):
    """Encodes an all-intra fixture and returns its path."""
    path = work / f"{name}.hevc"
    filters = f"noise=alls={noise}:allf=t:all_seed={SEED}" if noise else "null"
    result = ffmpeg("-f", "lavfi", "-i", f"{source}=size={size}:rate=25", "-frames:v", str(frames),
                    "-vf", filters, "-pix_fmt", "yuv420p", "-c:v", "libx265", *extra,
                    "-x265-params", f"keyint=1:pools=none:log-level=error:{x265}", "-f", "hevc", str(path))
    assert result.returncode == 0, result.stderr
    return path


def scaling_file(name, shift):
    """A scaling list file in x265's text format. Some lists repeat, which the stream codes by reference."""
    path = work / f"{name}.txt"
    lines = []
    for size, count in [("4X4", 16), ("8X8", 64), ("16X16", 64), ("32X32", 64)]:
        kinds = ["INTRA_LUMA", "INTRA_CHROMAU", "INTRA_CHROMAV", "INTER_LUMA", "INTER_CHROMAU", "INTER_CHROMAV"]
        for i, kind in enumerate(kinds):
            if size == "32X32" and i % 3:
                continue
            tag, part = kind.split("_")
            # Chroma V repeats chroma U, so the stream refers back to it.
            seed = i - 1 if part == "CHROMAV" else i
            lines.append(f"{tag}{size}_{part}")
            lines.append(",".join(str(8 + (seed * 13 + k * 3 + shift) % 90) for k in range(count)))
            if size in ("16X16", "32X32"):
                lines.append(f"{tag}{size}_{part}_DC")
                lines.append(str(10 + (seed * 7 + shift) % 80))
    path.write_text("\n".join(lines) + "\n")
    return path


def reference(path):
    result = ffmpeg("-i", str(path), "-map", "0:v:0", "-fps_mode", "passthrough",
                    "-pix_fmt", "yuv420p", "-f", "rawvideo", "-")
    assert result.returncode == 0, result.stderr
    return result.stdout


def run(*args, timeout=300):
    env = {**os.environ, "PATH": "/nonexistent"}
    return subprocess.run([binary, *args], env=env, capture_output=True, timeout=timeout)


def y4m_pictures(data):
    """The raw pictures of a Y4M file, and its width and height."""
    line = data[:data.index(b"\n")]
    fields = line.split()
    width = int(next(f for f in fields if f.startswith(b"W"))[1:])
    height = int(next(f for f in fields if f.startswith(b"H"))[1:])
    step = width * height * 3 // 2
    at = len(line) + 1
    out = bytearray()
    while at < len(data):
        end = data.index(b"\n", at)
        assert data[at:end] == b"FRAME", data[at:end]
        out += data[end + 1:end + 1 + step]
        at = end + 1 + step
    assert at == len(data)
    return bytes(out), width, height


def decode(path):
    target = work / (path.stem + ".y4m")
    result = run("-i", str(path), str(target))
    assert result.returncode == 0, result.stderr
    return y4m_pictures(target.read_bytes())[0]


def first_difference(a, b):
    for i in range(min(len(a), len(b))):
        if a[i] != b[i]:
            return i
    return min(len(a), len(b))


def wanted(name):
    return not only or any(f in name for f in only)


def require_slices(path):
    """Fails unless some picture has a second slice: x265 drops the option without a word."""
    data, at, more = path.read_bytes(), 0, 0
    while (at := data.find(b"\0\0\1", at) + 3) > 2 and at + 2 < len(data):
        more += (data[at] >> 1) & 63 < 32 and data[at + 2] < 0x80
    assert more, "the fixture has one slice per picture"


def check(name, size, frames, x265, **kw):
    if not wanted(name):
        return
    try:
        path = make(name, size, frames, x265, **kw)
        if name.startswith("slices_"):
            require_slices(path)
        expected = reference(path)
        actual = decode(path)
        if actual != expected:
            w = int(size.split("x")[0])
            h = int(size.split("x")[1])
            step = w * h * 3 // 2
            at = first_difference(actual, expected)
            raise AssertionError(f"differs at byte {at} (picture {at // step}, offset {at % step}, "
                                 f"plane {'Y' if at % step < w * h else 'C'}); sizes {len(actual)} vs {len(expected)}")
        counts["pass"] += 1
        print(f"ok   {name}")
    except Exception as error:
        counts["fail"] += 1
        failures.append(name)
        print(f"FAIL {name}: {error}")


# ---- Synthetic PCM streams -------------------------------------------------------------------------------
# x265 writes neither PCM nor tiles nor dependent slice segments, so these streams are written here: every
# 16x16 coding block is one PCM unit of random but smooth samples. The point is the layout of the stream
# (tile scan order, entry points, slice and context handling, filters across slice and tile borders), not
# the picture. FFmpeg decodes them to make the reference.


RANGE_LPS = None
# transIdxLps of table 9-53. The decoder joins it with the other transitions in one table.
NEXT_LPS = [
    0, 0, 1, 2, 2, 4, 4, 5, 6, 7, 8, 9, 9, 11, 11, 12,
    13, 13, 15, 15, 16, 16, 18, 18, 19, 19, 21, 21, 22, 22, 23, 24,
    24, 25, 26, 26, 27, 27, 28, 29, 29, 30, 30, 30, 31, 32, 32, 33,
    33, 33, 34, 34, 35, 35, 35, 36, 36, 36, 37, 37, 37, 38, 38, 63,
]


def cabac_tables():
    global RANGE_LPS
    if RANGE_LPS is None:
        text = (Path(__file__).resolve().parent.parent / "hevcdec/src/tables.blood").read_text()
        body = re.search(r"RANGE_LPS: \[\[u8; 4\]; 64\] = \[(.*?)\n\]", text, re.S).group(1)
        RANGE_LPS = [[int(v) for v in row.split(",")] for row in re.findall(r"\[([^\]]*)\]", body)]
        assert len(RANGE_LPS) == 64 and len(NEXT_LPS) == 64
    return RANGE_LPS, NEXT_LPS


class Bits:
    def __init__(self):
        self.bits = []

    def put(self, value, count):
        for i in range(count - 1, -1, -1):
            self.bits.append((value >> i) & 1)

    def ue(self, value):
        value += 1
        n = value.bit_length()
        self.put(0, n - 1)
        self.put(value, n)

    def se(self, value):
        self.ue(2 * value - 1 if value > 0 else -2 * value)

    def align_zero(self):
        while len(self.bits) % 8:
            self.bits.append(0)

    def trailing(self):
        self.bits.append(1)
        self.align_zero()

    def to_bytes(self):
        assert len(self.bits) % 8 == 0
        return bytes(int("".join(map(str, self.bits[i:i + 8])), 2) for i in range(0, len(self.bits), 8))


class Encoder:
    """The arithmetic encoder of the standard, with the one context that these streams use (part_mode)."""

    def __init__(self, out):
        self.out = out
        self.state, self.mps = 0, 0
        self.restart()

    def restart(self):
        self.low, self.range, self.first, self.outstanding = 0, 510, True, 0

    def init_context(self, qp=26, init_value=184):
        m = (init_value >> 4) * 5 - 45
        n = ((init_value & 15) << 3) - 16
        pre = min(126, max(1, ((m * qp) >> 4) + n))
        self.mps = 1 if pre > 63 else 0
        self.state = pre - 64 if pre > 63 else 63 - pre

    def put_bit(self, bit):
        if self.first:
            self.first = False
        else:
            self.out.bits.append(bit)
        while self.outstanding:
            self.out.bits.append(1 - bit)
            self.outstanding -= 1

    def renorm(self):
        while self.range < 256:
            if self.low < 256:
                self.put_bit(0)
            elif self.low >= 512:
                self.low -= 512
                self.put_bit(1)
            else:
                self.low -= 256
                self.outstanding += 1
            self.range <<= 1
            self.low <<= 1

    def decision(self, value):
        lps_table, next_lps = cabac_tables()
        lps = lps_table[self.state][(self.range >> 6) & 3]
        self.range -= lps
        if value != self.mps:
            self.low += self.range
            self.range = lps
            if self.state == 0:
                self.mps = 1 - self.mps
            self.state = next_lps[self.state]
        else:
            self.state = min(self.state + 1, 62)
        self.renorm()

    def terminate(self, value):
        self.range -= 2
        if value:
            self.low += self.range
            self.range = 2
            self.renorm()
            self.put_bit((self.low >> 9) & 1)
            self.out.put(((self.low >> 7) & 3) | 1, 2)
        else:
            self.renorm()


def nal(kind, payload):
    return b"\x00\x00\x00\x01" + bytes([kind << 1, 1]) + payload


def ceil_log2(n):
    return (n - 1).bit_length() if n > 1 else 0


def synth_sps(w, h, luma_bits, chroma_bits, pcm_lf_disabled):
    b = Bits()
    b.put(0, 4)  # vps id
    b.put(0, 3)  # max sub layers - 1
    b.put(1, 1)  # temporal id nesting
    b.put(0, 2)
    b.put(0, 1)
    b.put(1, 5)  # profile: Main
    b.put(0x60000000, 32)
    b.put(0b1001, 4)  # progressive source, not interlaced, not non packed, frame only
    b.put(0, 44)
    b.put(30, 8)  # level 1
    b.ue(0)  # sps id
    b.ue(1)  # 4:2:0
    b.ue(w)
    b.ue(h)
    b.put(0, 1)  # conformance window
    b.ue(0)
    b.ue(0)  # 8 bit
    b.ue(4)  # log2 max poc lsb - 4
    b.put(1, 1)
    b.ue(0)
    b.ue(0)
    b.ue(0)  # dpb sizes
    b.ue(1)  # min coding block 16
    b.ue(0)  # coding tree block 16
    b.ue(0)  # min transform block 4
    b.ue(2)  # max transform block 16
    b.ue(0)
    b.ue(0)  # hierarchy depths
    b.put(0, 1)  # scaling lists
    b.put(0, 1)  # amp
    b.put(0, 1)  # sao
    b.put(1, 1)  # pcm
    b.put(luma_bits - 1, 4)
    b.put(chroma_bits - 1, 4)
    b.ue(1)  # min pcm 16
    b.ue(0)
    b.put(pcm_lf_disabled, 1)
    b.ue(0)  # short term sets
    b.put(0, 1)  # long term
    b.put(0, 1)  # temporal mvp
    b.put(0, 1)  # strong intra smoothing
    b.put(0, 1)  # vui
    b.put(0, 1)  # extension
    b.trailing()
    return nal(33, b.to_bytes())


def synth_pps(dependent, tiles, wpp, across_tiles, across_slices, deblock, uniform):
    b = Bits()
    b.ue(0)
    b.ue(0)
    b.put(dependent, 1)
    b.put(0, 1)  # output flag
    b.put(0, 3)  # extra slice header bits
    b.put(0, 1)  # sign hiding
    b.put(0, 1)  # cabac init present
    b.ue(0)
    b.ue(0)
    b.se(0)  # init qp 26
    b.put(0, 1)  # constrained intra
    b.put(0, 1)  # transform skip
    b.put(0, 1)  # cu qp delta
    b.se(0)
    b.se(0)
    b.put(0, 1)  # slice chroma qp offsets
    b.put(0, 1)
    b.put(0, 1)  # weighted
    b.put(0, 1)  # transquant bypass
    b.put(1 if tiles else 0, 1)
    b.put(wpp, 1)
    if tiles:
        cols, rows = tiles
        b.ue(len(cols) - 1)
        b.ue(len(rows) - 1)
        b.put(1 if uniform else 0, 1)
        if not uniform:
            for c in cols[:-1]:
                b.ue(c - 1)
            for r in rows[:-1]:
                b.ue(r - 1)
        b.put(across_tiles, 1)
    b.put(across_slices, 1)
    b.put(1, 1)  # deblocking control present
    b.put(0, 1)  # override
    b.put(0 if deblock else 1, 1)  # disabled
    if deblock:
        b.se(0)
        b.se(0)
    b.put(0, 1)  # scaling list data
    b.put(0, 1)  # lists modification
    b.ue(0)
    b.put(0, 1)  # header extension
    b.put(0, 1)  # extension
    b.trailing()
    return nal(34, b.to_bytes())


def scan_order(wc, hc, tiles):
    """The raster scan address of each coding tree block in tile scan order."""
    cols, rows = tiles if tiles else ([wc], [hc])
    order = []
    y0 = 0
    for rh in rows:
        x0 = 0
        for cw in cols:
            for y in range(y0, y0 + rh):
                for x in range(x0, x0 + cw):
                    order.append(y * wc + x)
            x0 += cw
        y0 += rh
    return order


def picture(w, h, rng):
    """Smooth luma and chroma with a different level in each 16x16 block, so that block edges filter."""
    y = [[0] * w for _ in range(h)]
    u = [[0] * (w // 2) for _ in range(h // 2)]
    v = [[0] * (w // 2) for _ in range(h // 2)]
    for by in range(h // 16):
        for bx in range(w // 16):
            lev = rng.randint(70, 170)
            lu, lv = rng.randint(100, 150), rng.randint(100, 150)
            for j in range(16):
                for i in range(16):
                    y[by * 16 + j][bx * 16 + i] = lev + (i + j) // 4 + rng.randint(-2, 2)
            for j in range(8):
                for i in range(8):
                    u[by * 8 + j][bx * 8 + i] = lu + (i + j) // 4 + rng.randint(-1, 1)
                    v[by * 8 + j][bx * 8 + i] = lv + (i - j) // 4 + rng.randint(-1, 1)
    return y, u, v


def synth_stream(w, h, seed, tiles=None, wpp=0, segments=((0, False),), across_tiles=1, across_slices=1,
                 deblock=False, luma_bits=8, chroma_bits=8, pcm_lf_disabled=0, uniform=False):
    """An intra picture of PCM blocks. `segments` lists (first block in tile scan, dependent) for each
    slice segment. Returns the stream and the picture the PCM data stands for."""
    wc, hc = w // 16, h // 16
    rng = random.Random(seed)
    py, pu, pv = picture(w, h, rng)
    order = scan_order(wc, hc, tiles)
    tile_of = {}
    if tiles:
        cols, rows = tiles
        t = 0
        y0 = 0
        for rh in rows:
            x0 = 0
            for cw in cols:
                for y in range(y0, y0 + rh):
                    for x in range(x0, x0 + cw):
                        tile_of[y * wc + x] = t
                t += 1
                x0 += cw
            y0 += rh
    else:
        tile_of = {rs: 0 for rs in range(wc * hc)}
    starts = {ts: dep for ts, dep in segments}
    assert 0 in starts and not starts[0]
    out = synth_sps(w, h, luma_bits, chroma_bits, pcm_lf_disabled) + synth_pps(
        1 if any(d for _, d in segments) else 0, tiles, wpp, across_tiles, across_slices, deblock, uniform)
    expected_y = [row[:] for row in py]
    expected_u = [row[:] for row in pu]
    expected_v = [row[:] for row in pv]
    ts_list = sorted(starts)
    saved = {}  # context states: "wpp" after the second block of a row, "ds" at the end of a segment
    slice_addr = {}  # raster address of the first block of the slice that holds each block
    current_slice = 0
    for n, first in enumerate(ts_list):
        last = (ts_list[n + 1] if n + 1 < len(ts_list) else len(order)) - 1
        data = Bits()
        enc = Encoder(data)
        entry = []
        dependent = starts[first]
        if not dependent:
            current_slice = order[first]
        for ts in range(first, last + 1):
            rs = order[ts]
            x, y = rs % wc, rs // wc
            slice_addr[rs] = current_slice
            tile_start = ts == 0 or tile_of[order[ts - 1]] != tile_of[rs]
            row_start = wpp and (x == 0 or tile_of[rs - 1] != tile_of[rs])
            if ts == first or tile_start or row_start:
                if ts != first:
                    # end_of_subset_one_bit, then the next substream starts on a byte boundary.
                    enc.terminate(1)
                    data.align_zero()
                    enc.restart()
                    entry.append(len(data.bits) // 8)
                if tile_start:
                    enc.init_context()
                elif row_start:
                    top_right = rs - wc + 1
                    ok = y > 0 and x + 1 < wc and slice_addr.get(top_right) == current_slice and \
                        tile_of[top_right] == tile_of[rs]
                    if ok:
                        enc.state, enc.mps = saved["wpp"]
                    else:
                        enc.init_context()
                elif dependent:
                    enc.state, enc.mps = saved["ds"]
                else:
                    enc.init_context()
            # The coding block: part_mode 2Nx2N, pcm_flag, then the samples.
            enc.decision(1)
            enc.terminate(1)
            data.align_zero()
            for j in range(16):
                for i in range(16):
                    s = min(255, max(0, py[y * 16 + j][x * 16 + i])) >> (8 - luma_bits)
                    data.put(s, luma_bits)
                    expected_y[y * 16 + j][x * 16 + i] = s << (8 - luma_bits)
            for plane, ex in ((pu, expected_u), (pv, expected_v)):
                for j in range(8):
                    for i in range(8):
                        s = min(255, max(0, plane[y * 8 + j][x * 8 + i])) >> (8 - chroma_bits)
                        data.put(s, chroma_bits)
                        ex[y * 8 + j][x * 8 + i] = s << (8 - chroma_bits)
            enc.restart()
            # The second block of a row in a tile gives the contexts for the row below.
            if wpp and x >= 1 and tile_of[rs - 1] == tile_of[rs] and (x == 1 or tile_of[rs - 2] != tile_of[rs]):
                saved["wpp"] = (enc.state, enc.mps)
            enc.terminate(1 if ts == last else 0)
            if ts == last:
                data.align_zero()
        saved["ds"] = (enc.state, enc.mps)
        body = data.to_bytes()
        # The slice segment header.
        hdr = Bits()
        hdr.put(1 if first == 0 else 0, 1)
        hdr.put(0, 1)  # no_output_of_prior_pics
        hdr.ue(0)
        if first:
            if any(d for _, d in segments):
                hdr.put(1 if dependent else 0, 1)
            hdr.put(order[first], ceil_log2(wc * hc))
        if not dependent:
            hdr.ue(2)  # I slice
            hdr.se(0)  # slice_qp_delta
            if across_slices and deblock:
                hdr.put(1, 1)
        if tiles or wpp:
            hdr.ue(len(entry))
            if entry:
                sizes = [entry[0]] + [entry[i] - entry[i - 1] for i in range(1, len(entry))]
                width = max(s - 1 for s in sizes).bit_length() or 1
                hdr.ue(width - 1)
                for s in sizes:
                    hdr.put(s - 1, width)
        hdr.trailing()
        payload = hdr.to_bytes() + body
        assert not re.search(rb"\x00\x00[\x00-\x03]", payload), "emulation prevention needed"
        out += nal(19, payload)
    return out, expected_y, expected_u, expected_v


def synth_case(name, w, h, check_picture=True, **kw):
    if not wanted(name):
        return
    try:
        for seed in range(1, 40):
            try:
                data, ey, eu, ev = synth_stream(w, h, SEED * 100 + seed, **kw)
                break
            except AssertionError as error:
                if "emulation" not in str(error):
                    raise
        else:
            raise AssertionError("no seed gives a stream without emulation prevention")
        path = work / f"{name}.hevc"
        path.write_bytes(VPS + data)
        expected = reference(path)
        raw = bytes([c for row in ey for c in row] + [c for row in eu for c in row] + [c for row in ev for c in row])
        unfiltered = not kw.get("deblock") or kw.get("pcm_lf_disabled")
        if unfiltered and check_picture:
            assert expected == raw, "FFmpeg does not decode the stream to the PCM samples (generator problem)"
        if not unfiltered:
            assert expected != raw, "the deblocking filter changed nothing"
        actual = decode(path)
        if actual != expected:
            at = first_difference(actual, expected)
            raise AssertionError(f"differs at byte {at}; sizes {len(actual)} vs {len(expected)}")
        counts["pass"] += 1
        print(f"ok   {name}")
    except Exception as error:
        counts["fail"] += 1
        failures.append(name)
        print(f"FAIL {name}: {error}")


VPS = bytes.fromhex("0000000140010c01ffff0408000003009fa800000300001eba0240")


def synthetic():
    synth_case("pcm_plain", 64, 48)
    synth_case("pcm_low_depth", 64, 48, luma_bits=6, chroma_bits=5)
    synth_case("pcm_wpp", 80, 64, wpp=1)
    synth_case("pcm_tiles_uniform", 96, 64, tiles=([3, 3], [2, 2]))
    synth_case("pcm_tiles_uneven", 96, 64, tiles=([1, 3, 2], [1, 3]))
    # Uniform spacing: seven blocks over three columns are 2, 2 and 3 wide; four over three rows 1, 1 and 2.
    synth_case("pcm_tiles_spacing", 112, 64, tiles=([2, 2, 3], [1, 1, 2]), uniform=True)
    synth_case("pcm_slices", 80, 64, segments=((0, False), (5, False), (11, False)))
    synth_case("pcm_dependent", 80, 64, segments=((0, False), (3, True), (7, False), (9, True), (15, True)))
    synth_case("pcm_wpp_slices", 80, 64, wpp=1, segments=((0, False), (10, False)))
    synth_case("pcm_wpp_dependent", 80, 64, wpp=1, segments=((0, False), (5, True), (10, True), (15, True)))
    synth_case("pcm_tile_slices", 96, 64, tiles=([3, 3], [2, 2]), segments=((0, False), (6, False), (12, False), (18, False)))
    synth_case("pcm_tile_dependent", 96, 64, tiles=([3, 3], [2, 2]), segments=((0, False), (3, True), (6, False), (12, True)))
    for name, kw in [
        ("deblock", {}),
        ("deblock_pcm_kept", {"pcm_lf_disabled": 1}),
        ("deblock_slices", {"segments": ((0, False), (5, False), (11, False))}),
        ("deblock_slices_across_off", {"segments": ((0, False), (5, False), (11, False)), "across_slices": 0}),
        ("deblock_tiles", {"tiles": ([3, 3], [2, 2])}),
        ("deblock_tiles_across_off", {"tiles": ([3, 3], [2, 2]), "across_tiles": 0}),
    ]:
        synth_case(f"pcm_{name}", 96 if "tiles" in name else 80, 64, deblock=True, **kw)


def matrix():
    """Intra pictures from the fastest preset to the slowest, quantizers 10 to 45."""
    for preset in ["ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow"]:
        for qp in [10, 22, 34, 45]:
            check(f"preset_{preset}_qp{qp}", "96x64", 2, f"preset={preset}:qp={qp}:ctu=32")
    for ctu in [16, 32, 64]:
        for size in ["64x64", "72x40", "200x120"]:
            if ctu == 64 and size == "72x40":
                size = "72x72"
            check(f"ctu{ctu}_{size}", size, 2, f"ctu={ctu}:qp=28:min-cu-size=8")
    for preset in ["ultrafast", "veryfast", "medium", "slow"]:
        for qp in [22, 34, 45]:
            check(f"deblock_{preset}_qp{qp}", "96x64", 2, f"preset={preset}:qp={qp}:ctu=32:no-sao=1")
    for ctu in [16, 64]:
        check(f"deblock_ctu{ctu}", "200x120", 2, f"ctu={ctu}:qp=32:min-cu-size=8:no-sao=1")
    for flag in ["no-deblock=1", "no-sao=1", "no-deblock=1:no-sao=1", "deblock=-3,-3", "deblock=3,3"]:
        check(f"loop_{flag}", "96x64", 2, f"{flag}:qp=30:ctu=32")
    check("sign_hiding_off", "96x64", 2, "no-signhide=1:qp=24")
    check("tskip", "96x64", 2, "tskip=1:tskip-fast=0:qp=20", extra=())
    check("rdoq", "96x64", 2, "rdoq-level=2:psy-rdoq=1.0:qp=26")
    check("aq", "96x64", 2, "aq-mode=3:qp=26")
    check("cu_qp_delta", "96x64", 2, "aq-mode=1:crf=24")
    check("strong_intra_off", "96x64", 2, "no-strong-intra-smoothing=1:qp=28")
    check("scaling_default", "96x64", 2, "scaling-list=default:qp=24")
    check("scaling_custom", "96x64", 2, f"scaling-list={scaling_file('lists_a', 5)}:qp=24")
    check("scaling_custom_ctu16", "72x72", 2, f"scaling-list={scaling_file('lists_b', 31)}:ctu=16:qp=30")
    check("lossless", "64x64", 2, "lossless=1")
    check("wpp", "200x120", 2, "wpp=1:ctu=16:qp=26")
    check("wpp_ctu32", "200x120", 2, "wpp=1:ctu=32:qp=26")
    # x265 only writes several slices with wavefronts and worker threads.
    check("slices_ctu32", "200x120", 2, "slices=3:wpp=1:ctu=32:qp=26:pools=2")
    check("slices_ctu16", "200x120", 2, "slices=3:wpp=1:ctu=16:qp=26:pools=2")
    check("slices_ctu64", "200x136", 2, "slices=2:wpp=1:ctu=64:qp=26:pools=2")
    check("odd_crop", "202x118", 2, "qp=26:ctu=32")
    check("gradient", "160x96", 2, "qp=18", source="gradients", noise=0)
    check("smooth_big_qp", "160x96", 2, "qp=45", source="gradients", noise=0)


def rejects(name, data, reason=None):
    if not wanted(name):
        return
    path = work / f"{name}.hevc"
    path.write_bytes(data)
    try:
        result = run("-i", str(path), str(work / f"{name}.y4m"), timeout=60)
        assert result.returncode == 1, (result.returncode, result.stderr[-300:])
        assert b"bmpeg:" in result.stderr and b"panic" not in result.stderr, result.stderr[-300:]
        if reason:
            assert reason in result.stderr.decode(), result.stderr.decode()
        counts["pass"] += 1
        print(f"ok   {name}")
    except Exception as error:
        counts["fail"] += 1
        failures.append(name)
        print(f"FAIL {name}: {error}")


def without_first_picture(data):
    """The stream with every VCL unit up to the second picture removed, parameter sets kept in front."""
    starts = [m.start() for m in re.finditer(b"\x00\x00\x01", data)]
    units = [data[s + 3:(starts[i + 1] if i + 1 < len(starts) else len(data))] for i, s in enumerate(starts)]
    kinds = [(u[0] >> 1) & 63 for u in units]
    heads = [u for u, k in zip(units, kinds) if k in (32, 33, 34)]
    vcl = [i for i, k in enumerate(kinds) if k < 32]
    return b"".join(b"\x00\x00\x01" + u for u in heads + [units[i] for i in vcl[1:]])


def damaged():
    if not wanted("damaged") and not wanted("refuse"):
        return
    good = make("damage_source", "96x64", 3, "qp=26:ctu=32").read_bytes()
    rejects("refuse_empty", b"", "start code")
    rejects("refuse_garbage", bytes(range(256)) * 4, "start code")
    rejects("refuse_truncated_params", good[:20])
    inter = work / "inter.hevc"
    result = ffmpeg("-f", "lavfi", "-i", "testsrc2=size=96x64:rate=25", "-frames:v", "6", "-pix_fmt", "yuv420p",
                    "-c:v", "libx265", "-x265-params", "keyint=30:bframes=2:pools=none:log-level=error",
                    "-f", "hevc", str(inter))
    assert result.returncode == 0, result.stderr
    # P and B pictures decode now (tests/hevc_inter.py covers them at length); a stream that begins
    # after its random access point has nothing to predict from and must be refused.
    if wanted("inter_decodes"):
        try:
            assert decode(inter) == reference(inter), "inter stream differs from FFmpeg"
            counts["pass"] += 1
            print("ok   inter_decodes")
        except Exception as error:
            counts["fail"] += 1
            failures.append("inter_decodes")
            print(f"FAIL inter_decodes: {error}")
    rejects("refuse_inter_without_start", without_first_picture(inter.read_bytes()), "no visible pictures")
    for i, cut in enumerate([len(good) // 4, len(good) // 2]):
        rejects(f"damaged_cut{i}", good[:cut])
    # A cut of a few bytes may fall in padding the decoder never needs, so it may decode or fail.
    for i, cut in enumerate([len(good) - 7, len(good) - 1]):
        sample(f"damaged_cut{i + 2}", good[:cut])
    # Corrupt the slice data at several places: each must end in an error or in different pictures,
    # never a panic or an endless loop.
    for i, at in enumerate([len(good) // 3, len(good) // 2, len(good) * 2 // 3]):
        data = bytearray(good)
        for k in range(12):
            data[at + k] ^= 0xFF
        sample(f"damaged_flip{i}", bytes(data))


def sample(name, data):
    """A damaged stream must finish, with an error or with pictures, and never panic."""
    if not wanted(name):
        return
    path = work / f"{name}.hevc"
    path.write_bytes(data)
    try:
        result = run("-i", str(path), str(work / f"{name}.y4m"), timeout=60)
        assert result.returncode in (0, 1), result.returncode
        assert b"panic" not in result.stderr and b"trap" not in result.stderr, result.stderr[-300:]
        if result.returncode == 1:
            assert b"bmpeg:" in result.stderr, result.stderr[-300:]
        counts["pass"] += 1
        print(f"ok   {name}")
    except Exception as error:
        counts["fail"] += 1
        failures.append(name)
        print(f"FAIL {name}: {error}")


def speed():
    if os.environ.get("HEVC_SPEED") != "1":
        return
    for size, frames in [("320x180", 60), ("1280x720", 20)]:
        path = make(f"speed_{size}", size, frames, "preset=medium:qp=28:ctu=64:wpp=1", source="testsrc2", noise=6)
        start = time.time()
        ffmpeg("-i", str(path), "-f", "null", "-")
        ours_ref = time.time() - start
        start = time.time()
        decode(path)
        ours = time.time() - start
        print(f"speed {size} x{frames}: bmpeg {ours:.2f}s, ffmpeg {ours_ref:.2f}s")


matrix()
synthetic()
damaged()
speed()
print(f"{counts['pass']} passed, {counts['fail']} failed")
if failures:
    print("failed:", ", ".join(failures))
    sys.exit(1)
if not counts["pass"]:
    print("no case has a name with any of:", ", ".join(only))
    sys.exit(1)
