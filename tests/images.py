"""Check pictures as output and input: PNG, JPEG, BMP, PPM and GIF files.

Usage: python3 tests/images.py out/bmpeg
Needs ffmpeg and ffprobe. Fixtures are synthetic test patterns built here.
Decoded pixels are compared with what FFmpeg decodes from the same file.
"""
import json
import struct
import math
import os
import platform
import random
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

W, H = 320, 240

# bmpeg turns YUV into RGB with the numbers of FFmpeg's x86 code. FFmpeg's plain C code and its ARM code
# round otherwise: up to 3 steps of 255 away.
SAME_ROUNDING = platform.machine() in ("x86_64", "AMD64")


def command(*args, timeout=120):
    return subprocess.check_output(args, timeout=timeout)


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", "-xerror", *args)


def bmpeg(*args, reject=False):
    """Runs bmpeg without a PATH, so it cannot call FFmpeg behind our back."""
    result = subprocess.run([binary, *args], env={**os.environ, "PATH": "/nonexistent"},
                            capture_output=True, timeout=300)
    assert result.returncode == int(reject), (args, result.returncode, result.stderr)
    if reject:
        assert b"bmpeg:" in result.stderr, (args, result.stderr)
    return result.stderr.decode()


def rgb(path):
    """The rgb24 pixels FFmpeg decodes from a picture file."""
    return ffmpeg("-i", str(path), "-pix_fmt", "rgb24", "-f", "rawvideo", "-")


def same_rgb(got, want, label):
    """The pixels are FFmpeg's: exactly where its x86 code runs, and within 4 steps elsewhere."""
    assert len(got) == len(want), (label, len(got), len(want))
    if SAME_ROUNDING:
        assert got == want, f"{label} differs from FFmpeg rgb24"
    else:
        away = max(abs(a - b) for a, b in zip(got, want))
        assert away <= 4, f"{label} is {away} steps away from FFmpeg rgb24"


def size_of(path):
    out = command("ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                  "stream=width,height", "-of", "csv=p=0", str(path)).decode().strip()
    w, h = out.split(",")
    return int(w), int(h)


def psnr(a, b):
    import math
    assert len(a) == len(b), (len(a), len(b))
    total = sum((x - y) * (x - y) for x, y in zip(a, b))
    if total == 0:
        return 99.0
    return 10 * math.log10(255.0 * 255.0 * len(a) / total)


def make_video(path, source, size=(W, H), seconds=3):
    ffmpeg("-f", "lavfi", "-i", f"{source}=size={size[0]}x{size[1]}:rate=25", "-t", str(seconds),
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "25", str(path))


def check_png_output(work):
    for name, source in (("test", "testsrc2"), ("mandel", "mandelbrot")):
        video = work / f"{name}.mp4"
        make_video(video, source)
        one = work / f"{name}_one.png"
        bmpeg("-i", str(video), "-ss", "1", "-frames:v", "1", str(one))
        reference = ffmpeg("-ss", "1", "-i", str(video), "-frames:v", "1", "-pix_fmt", "rgb24",
                           "-f", "rawvideo", "-")
        same_rgb(rgb(one), reference, f"{name}: single PNG")
        assert size_of(one) == (W, H)
        theirs = work / f"{name}_ffmpeg.png"
        ffmpeg("-ss", "1", "-i", str(video), "-frames:v", "1", str(theirs))
        assert one.stat().st_size <= theirs.stat().st_size * 11 // 10, \
            (name, one.stat().st_size, theirs.stat().st_size)
        pattern = str(work / f"{name}_%03d.png")
        bmpeg("-i", str(video), "-frames:v", "4", pattern)
        ffmpeg("-i", str(video), "-frames:v", "4", str(work / f"{name}_ref%03d.png"))
        for n in range(1, 5):
            got = work / f"{name}_{n:03d}.png"
            same_rgb(rgb(got), rgb(work / f"{name}_ref{n:03d}.png"), f"{name}: PNG {n}")
        assert not (work / f"{name}_005.png").exists()
        # A start number and a trimmed range.
        bmpeg("-i", str(video), "-ss", "2", "-t", "0.2", "-start_number", "10", str(work / f"{name}_s%02d.png"))
        made = sorted(p.name for p in work.glob(f"{name}_s*.png"))
        assert made == [f"{name}_s{n}.png" for n in range(10, 15)], made


def check_png_refusals(work):
    video = work / "test.mp4"
    one = work / "refuse_one.png"
    bmpeg("-i", str(video), "-frames:v", "1", str(one))
    bmpeg("-i", str(video), "-frames:v", "1", str(one), reject=True)  # exists
    bmpeg("-i", str(video), str(work / "refuse_two.png"), reject=True)  # needs -frames:v 1
    bmpeg("-i", str(video), "-frames:v", "2", str(work / "refuse_three.png"), reject=True)
    bmpeg("-i", str(video), "-frames:v", "0", str(work / "refuse_%d.png"), reject=True)
    bmpeg("-i", str(video), "-frames:v", "1", "-frames:v", "1", str(work / "refuse_four.png"), reject=True)
    bmpeg("-i", str(video), "-frames:v", "1", "-q:v", "3", str(work / "refuse_five.png"), reject=True)
    bmpeg("-i", str(video), "-frames:v", "1", "-b:v", "1M", str(work / "refuse_six.png"), reject=True)
    bmpeg("-i", str(video), "-frames:v", "1", str(work / "refuse_%q.png"), reject=True)
    bmpeg("-i", str(video), "-ss", "50", "-frames:v", "1", str(work / "refuse_seven.png"), reject=True)
    assert not (work / "refuse_two.png").exists()


def quant_table_of(path):
    """The first quantization table (zigzag order, 8-bit) of a JPEG file."""
    data = Path(path).read_bytes()
    i = 2
    while i + 4 <= len(data):
        assert data[i] == 0xFF, (path, i)
        marker, length = data[i + 1], data[i + 2] * 256 + data[i + 3]
        if marker == 0xDB:
            assert data[i + 4] >> 4 == 0
            return list(data[i + 5:i + 69])
        if marker == 0xDA:
            break
        i += 2 + length
    raise AssertionError(f"{path}: no quantization table")


def check_jpeg_output(work):
    for name in ("test", "mandel"):
        video = work / f"{name}.mp4"
        reference = ffmpeg("-ss", "1", "-i", str(video), "-frames:v", "1", "-pix_fmt", "rgb24",
                           "-f", "rawvideo", "-")
        for quality in (2, 5, 8, 15, 31):
            ours = work / f"{name}_q{quality}.jpg"
            theirs = work / f"{name}_ffmpeg_q{quality}.jpg"
            bmpeg("-i", str(video), "-ss", "1", "-frames:v", "1", "-q:v", str(quality), str(ours))
            ffmpeg("-ss", "1", "-i", str(video), "-frames:v", "1", "-q:v", str(quality), str(theirs))
            assert size_of(ours) == (W, H)
            assert quant_table_of(ours) == quant_table_of(theirs), (name, quality)
            got, want = psnr(rgb(ours), reference), psnr(rgb(theirs), reference)
            assert got >= want - 0.75, (name, quality, got, want)
            assert ours.stat().st_size <= theirs.stat().st_size * 11 // 10, \
                (name, quality, ours.stat().st_size, theirs.stat().st_size)
        # The default quality and a numbered sequence.
        default = work / f"{name}_default.jpg"
        bmpeg("-i", str(video), "-frames:v", "1", str(default))
        assert psnr(rgb(default), ffmpeg("-i", str(video), "-frames:v", "1", "-pix_fmt", "rgb24",
                                         "-f", "rawvideo", "-")) > 30
        bmpeg("-i", str(video), "-frames:v", "3", str(work / f"{name}_frame_%03d.jpg"))
        for n in (1, 2, 3):
            assert size_of(work / f"{name}_frame_{n:03d}.jpg") == (W, H)
        assert not (work / f"{name}_frame_004.jpg").exists()


# ---------------------------------------------------------------- picture writers used as fixtures

def png_chunk(kind, data):
    body = kind + data
    return len(data).to_bytes(4, "big") + body + (zlib.crc32(body) & 0xFFFFFFFF).to_bytes(4, "big")


def pack_samples(samples, depth):
    if depth == 8:
        return bytes(samples)
    if depth == 16:
        return b"".join(v.to_bytes(2, "big") for v in samples)
    out, acc, used = bytearray(), 0, 0
    for v in samples:
        acc = (acc << depth) | v
        used += depth
        if used == 8:
            out.append(acc)
            acc, used = 0, 0
    if used:
        out.append(acc << (8 - used))
    return bytes(out)


ADAM7 = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4), (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2))
CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}


def cell_sample(x, y, c, depth):
    """A picture of 2x2 cells, so 4:2:0 chroma loses nothing."""
    return (x // 2 * 37 + y // 2 * 91 + c * 61) % (1 << depth)


def make_png(w, h, color, depth, interlace):
    """A PNG file of the given colour type and bit depth, written by hand with zlib."""
    channels = CHANNELS[color]
    def row(y, xs):
        return [cell_sample(x, y, c, depth) for x in xs for c in range(channels)]
    if interlace:
        raw = b""
        for x0, y0, dx, dy in ADAM7:
            xs = list(range(x0, w, dx))
            if not xs:
                continue
            for y in range(y0, h, dy):
                raw += b"\0" + pack_samples(row(y, xs), depth)
    else:
        raw = b"".join(b"\0" + pack_samples(row(y, range(w)), depth) for y in range(h))
    head = w.to_bytes(4, "big") + h.to_bytes(4, "big") + bytes([depth, color, 0, 0, int(interlace)])
    data = b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", head)
    if color == 3:
        palette = b"".join(bytes((i * 53 % 256, i * 97 % 256, i * 29 % 256)) for i in range(1 << depth))
        data += png_chunk(b"PLTE", palette)
    return data + png_chunk(b"IDAT", zlib.compress(raw)) + png_chunk(b"IEND", b"")


ZIGZAG = [0, 1, 8, 16, 9, 2, 3, 10, 17, 24, 32, 25, 18, 11, 4, 5, 12, 19, 26, 33, 40, 48, 41, 34, 27, 20, 13, 6, 7,
          14, 21, 28, 35, 42, 49, 56, 57, 50, 43, 36, 29, 22, 15, 23, 30, 37, 44, 51, 58, 59, 52, 45, 38, 31, 39,
          46, 53, 60, 61, 54, 47, 55, 62, 63]


class Bits:
    """Entropy-coded bytes with 0xFF stuffing. Every symbol uses the same flat Huffman table."""
    def __init__(self):
        self.out, self.acc, self.used = bytearray(), 0, 0

    def put(self, value, count):
        for i in range(count - 1, -1, -1):
            self.acc = (self.acc << 1) | ((value >> i) & 1)
            self.used += 1
            if self.used == 8:
                self.out.append(self.acc)
                if self.acc == 0xFF:
                    self.out.append(0)
                self.acc, self.used = 0, 0

    def symbol(self, sym):
        # 254 codes of 8 bits (symbols 0..253) and 2 of 9 bits (254, 255), canonical.
        if sym < 254:
            self.put(sym, 8)
        else:
            self.put(508 + sym - 254, 9)

    def flush(self):
        while self.used:
            self.put(1, 1)


FLAT_DHT = bytes([0] * 7 + [254, 2] + [0] * 7) + bytes(range(256))
DC_DHT = bytes([0, 0, 0, 12] + [0] * 12) + bytes(range(12))  # categories 0..11, 4-bit codes


def dct_block(samples):
    out = [0.0] * 64
    for u in range(8):
        for v in range(8):
            total = 0.0
            for x in range(8):
                for y in range(8):
                    total += samples[y * 8 + x] * math.cos((2 * x + 1) * u * math.pi / 16) * \
                        math.cos((2 * y + 1) * v * math.pi / 16)
            cu = math.sqrt(0.5) if u == 0 else 1.0
            cv = math.sqrt(0.5) if v == 0 else 1.0
            out[v * 8 + u] = total * cu * cv / 4
    return out


def jpeg_planes(w, h, hmax, vmax, gray):
    """Full-range planes of a smooth test picture: Y, and Cb and Cr box-filtered down."""
    def px(x, y):
        r = x * 255 // max(w - 1, 1)
        g = y * 255 // max(h - 1, 1)
        b = (x + y) * 5 % 256
        if (x - w // 2) ** 2 + (y - h // 2) ** 2 < (min(w, h) // 3) ** 2:
            r, g, b = 255 - r, b, g
        return r, g, b
    pic = [[px(x, y) for x in range(w)] for y in range(h)]
    luma = [[0.299 * r + 0.587 * g + 0.114 * b for r, g, b in line] for line in pic]
    if gray:
        return [luma]
    cb = [[-0.168736 * r - 0.331264 * g + 0.5 * b + 128 for r, g, b in line] for line in pic]
    cr = [[0.5 * r - 0.418688 * g - 0.081312 * b + 128 for r, g, b in line] for line in pic]
    def down(plane):
        cw, ch = -(-w // hmax), -(-h // vmax)
        return [[sum(plane[min(y * vmax + j, h - 1)][min(x * hmax + i, w - 1)]
                     for j in range(vmax) for i in range(hmax)) / (hmax * vmax)
                 for x in range(cw)] for y in range(ch)]
    return [luma, down(cb), down(cr)]


def jpeg_coefficients(planes, w, h, hs, vs, hmax, vmax, quant):
    """Quantized DCT blocks (zigzag order) of every component, padded to whole MCUs."""
    mcux, mcuy = -(-w // (8 * hmax)), -(-h // (8 * vmax))
    comps = []
    for plane, hc, vc in zip(planes, hs, vs):
        bw, bh = mcux * hc, mcuy * vc
        ph, pw = len(plane), len(plane[0])
        blocks = []
        for by in range(bh):
            for bx in range(bw):
                samples = [plane[min(by * 8 + y, ph - 1)][min(bx * 8 + x, pw - 1)] - 128
                           for y in range(8) for x in range(8)]
                coefs = dct_block(samples)
                blocks.append([int(round(coefs[ZIGZAG[k]] / quant[k])) for k in range(64)])
        comps.append((bw, bh, blocks))
    return comps, mcux, mcuy


def jpeg_marker(marker, body):
    return bytes([0xFF, marker]) + (len(body) + 2).to_bytes(2, "big") + body


def make_jpeg(w, h, kind="progressive", gray=False, sampling=(2, 2), restart=0):
    """A JPEG written by hand: baseline, or progressive with spectral selection and successive
    approximation (including refinement scans). Every scan codes all of the picture's coefficients."""
    hmax, vmax = (1, 1) if gray else sampling
    hs = [hmax] if gray else [hmax, 1, 1]
    vs = [vmax] if gray else [vmax, 1, 1]
    quant = [3 + (ZIGZAG[k] % 8) + (ZIGZAG[k] // 8) for k in range(64)]
    planes = jpeg_planes(w, h, hmax, vmax, gray)
    comps, mcux, mcuy = jpeg_coefficients(planes, w, h, hs, vs, hmax, vmax, quant)
    n = len(comps)
    sof = bytes([8]) + h.to_bytes(2, "big") + w.to_bytes(2, "big") + bytes([n])
    for i in range(n):
        sof += bytes([i + 1, hs[i] << 4 | vs[i], 0])
    data = b"\xFF\xD8" + jpeg_marker(0xDB, bytes([0]) + bytes(quant))
    data += jpeg_marker(0xC0 if kind == "baseline" else 0xC2, sof)
    data += jpeg_marker(0xC4, bytes([0x00]) + DC_DHT) + jpeg_marker(0xC4, bytes([0x10]) + FLAT_DHT)
    if restart:
        data += jpeg_marker(0xDD, restart.to_bytes(2, "big"))

    def cat_bits(bits, value):
        size = abs(value).bit_length()
        bits.put(size, 4)
        if size:
            bits.put(value if value > 0 else value - 1 + (1 << size), size)

    def units(ids, interleaved):
        """The coding units of a scan: lists of (component, block index), in scan order."""
        if interleaved:
            return [[(c, (my * vs[c] + v) * comps[c][0] + mx * hs[c] + h2) for c in ids
                     for v in range(vs[c]) for h2 in range(hs[c])]
                    for my in range(mcuy) for mx in range(mcux)]
        c = ids[0]
        nbx = -(-(-(-w * hs[c] // hmax)) // 8)
        nby = -(-(-(-h * vs[c] // vmax)) // 8)
        return [[(c, by * comps[c][0] + bx)] for by in range(nby) for bx in range(nbx)]

    def scan(ids, ss, se, ah, al, coder):
        head = bytes([len(ids)]) + b"".join(bytes([c + 1, 0]) for c in ids) + bytes([ss, se, ah << 4 | al])
        bits, pred, count, index = Bits(), [0] * n, 0, 0
        for unit in units(ids, len(ids) > 1):
            if restart and count and count % restart == 0:
                bits.flush()
                bits.out += bytes([0xFF, 0xD0 + (index % 8)])
                index += 1
                pred = [0] * n
            for c, b in unit:
                coder(bits, c, comps[c][2][b], pred)
            count += 1
        bits.flush()
        return jpeg_marker(0xDA, head) + bytes(bits.out)

    def sequential(bits, c, block, pred):
        cat_bits(bits, block[0] - pred[c])
        pred[c] = block[0]
        run = 0
        for k in range(1, 64):
            if block[k] == 0:
                run += 1
                continue
            while run > 15:
                bits.symbol(0xF0)
                run -= 16
            size = abs(block[k]).bit_length()
            bits.symbol(run << 4 | size)
            bits.put(block[k] if block[k] > 0 else block[k] - 1 + (1 << size), size)
            run = 0
        if run:
            bits.symbol(0)

    def dc_first(al):
        def coder(bits, c, block, pred):
            value = block[0] >> al
            cat_bits(bits, value - pred[c])
            pred[c] = value
        return coder

    def dc_refine(al):
        def coder(bits, c, block, pred):
            bits.put((block[0] >> al) & 1, 1)
        return coder

    def ac_first(ss, se, al):
        def coder(bits, c, block, pred):
            run = 0
            for k in range(ss, se + 1):
                a = abs(block[k]) >> al
                if a == 0:
                    run += 1
                    continue
                while run > 15:
                    bits.symbol(0xF0)
                    run -= 16
                size = a.bit_length()
                bits.symbol(run << 4 | size)
                bits.put(a if block[k] > 0 else (~a) & ((1 << size) - 1), size)
                run = 0
            if run:
                bits.symbol(0)
        return coder

    def ac_refine(ss, se, al):
        def coder(bits, c, block, pred):
            mags = [abs(v) >> al for v in block]
            last = max([k for k in range(ss, se + 1) if mags[k] == 1] or [0])
            run, held = 0, []
            for k in range(ss, se + 1):
                t = mags[k]
                if t == 0:
                    run += 1
                    continue
                while run > 15 and k <= last:
                    bits.symbol(0xF0)
                    for bit in held:
                        bits.put(bit, 1)
                    held, run = [], run - 16
                if t > 1:
                    held.append(t & 1)
                    continue
                bits.symbol(run << 4 | 1)
                bits.put(1 if block[k] > 0 else 0, 1)
                for bit in held:
                    bits.put(bit, 1)
                held, run = [], 0
            if run or held:
                bits.symbol(0)
                for bit in held:
                    bits.put(bit, 1)
        return coder

    everything = list(range(n))
    if kind == "baseline":
        data += scan(everything, 0, 63, 0, 0, sequential)
    else:
        data += scan(everything, 0, 0, 0, 1, dc_first(1))
        data += scan([0], 1, 5, 0, 2, ac_first(1, 5, 2))
        for c in everything[1:]:
            data += scan([c], 1, 63, 0, 1, ac_first(1, 63, 1))
        data += scan([0], 6, 63, 0, 2, ac_first(6, 63, 2))
        data += scan([0], 1, 63, 2, 1, ac_refine(1, 63, 1))
        data += scan(everything, 0, 0, 1, 0, dc_refine(0))
        for c in everything[1:]:
            data += scan([c], 1, 63, 1, 0, ac_refine(1, 63, 0))
        data += scan([0], 1, 63, 1, 0, ac_refine(1, 63, 0))
    return data + b"\xFF\xD9"


# ---------------------------------------------------------------- picture input

VERBOSE = bool(os.environ.get("IMAGES_VERBOSE"))


def probe(path):
    """Frame count, duration and size of a video file, counted by decoding it."""
    out = json.loads(command("ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
                             "stream=width,height,nb_read_frames:format=duration", "-of", "json", str(path)))
    stream = out["streams"][0]
    return int(stream["nb_read_frames"]), float(out["format"]["duration"]), (stream["width"], stream["height"])


def packet_times(path):
    out = command("ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time",
                  "-of", "csv=p=0", str(path)).decode().split()
    return sorted(float(t) for t in out)


def video_frame(path, index, size):
    """Frame `index` of a video as rgb24."""
    out = ffmpeg("-i", str(path), "-vf", f"select=eq(n\\,{index})", "-frames:v", "1", "-pix_fmt", "rgb24",
                 "-f", "rawvideo", "-")
    assert len(out) == size[0] * size[1] * 3, (path, index, len(out))
    return out


def via_yuv(src, work, tag, floor, relative=True):
    """Converts a picture with bmpeg and with FFmpeg through 4:2:0 video frames and compares both
    with what FFmpeg decodes from the file: bmpeg must stay within 1 dB of FFmpeg."""
    ours = work / f"{tag}_ours.png"
    bmpeg("-i", str(src), "-frames:v", "1", str(ours))
    theirs = work / f"{tag}_theirs.png"
    ffmpeg("-i", str(src), "-frames:v", "1", "-vf", "format=yuv420p,format=rgb24", str(theirs))
    want = rgb(src)
    got, base = psnr(rgb(ours), want), psnr(rgb(theirs), want)
    if VERBOSE:
        print(f"  {tag}: bmpeg {got:.1f} dB, ffmpeg {base:.1f} dB")
    assert size_of(ours) == size_of(src), tag
    # A 4:2:0 JPEG costs FFmpeg nothing, while bmpeg (which goes through RGB) loses some chroma: only
    # the floor applies there.
    assert got >= floor and (not relative or got >= base - 1.0 or got >= 45), (tag, got, base)


def check_png_input(work):
    # Every colour type and bit depth, plain and Adam7 interlaced.
    kinds = [(0, 1), (0, 2), (0, 4), (0, 8), (0, 16), (2, 8), (2, 16), (3, 1), (3, 2), (3, 4), (3, 8),
             (4, 8), (4, 16), (6, 8), (6, 16)]
    for color, depth in kinds:
        for interlace in (False, True):
            for size in ((34, 18), (50, 30)) if (color, depth) in ((2, 8), (0, 1), (3, 4), (4, 16)) else ((34, 18),):
                tag = f"png_c{color}_d{depth}_i{int(interlace)}_{size[0]}"
                path = work / f"{tag}.png"
                path.write_bytes(make_png(size[0], size[1], color, depth, interlace))
                via_yuv(path, work, tag, 33)
    # Interlacing changes nothing about the picture.
    for color, depth in ((2, 8), (4, 16), (3, 4)):
        a, b = work / "plain.png", work / "adam.png"
        a.write_bytes(make_png(34, 18, color, depth, False))
        b.write_bytes(make_png(34, 18, color, depth, True))
        out_a, out_b = work / "plain_out.png", work / "adam_out.png"
        for path in (out_a, out_b):
            path.unlink(missing_ok=True)
        bmpeg("-i", str(a), "-frames:v", "1", str(out_a))
        bmpeg("-i", str(b), "-frames:v", "1", str(out_b))
        assert out_a.read_bytes() == out_b.read_bytes(), (color, depth)


def check_jpeg_input(work):
    cases = [("progressive", {}), ("baseline", {}), ("gray_progressive", {"gray": True}),
             ("gray_baseline", {"gray": True, "kind": "baseline"}), ("restart_baseline", {"kind": "baseline", "restart": 3}),
             ("restart_progressive", {"restart": 5}), ("h2v1", {"sampling": (2, 1)}),
             ("h1v2", {"sampling": (1, 2)}), ("h1v1", {"sampling": (1, 1)})]
    for name, extra in cases:
        for size in ((64, 48), (50, 30), (34, 18)) if name in ("progressive", "baseline") else ((50, 30),):
            tag = f"jpeg_{name}_{size[0]}"
            path = work / f"{tag}.jpg"
            path.write_bytes(make_jpeg(size[0], size[1], **extra))
            other = extra.get("sampling", (2, 2)) != (2, 2)
            via_yuv(path, work, tag, 20 if other else 26, relative=other)
    # The same coefficients, coded as baseline and as progressive, decode to the same pixels.
    a, b = work / "same_base.jpg", work / "same_prog.jpg"
    a.write_bytes(make_jpeg(64, 48, kind="baseline"))
    b.write_bytes(make_jpeg(64, 48))
    outs = []
    for name, path in (("a", a), ("b", b)):
        out = work / f"same_{name}.png"
        bmpeg("-i", str(path), "-frames:v", "1", str(out))
        outs.append(out.read_bytes())
    assert outs[0] == outs[1]
    # FFmpeg's own JPEGs, at several qualities.
    video = work / "test.mp4"
    for quality in (2, 10, 31):
        path = work / f"ffmpeg_q{quality}.jpg"
        ffmpeg("-i", str(video), "-frames:v", "1", "-q:v", str(quality), str(path))
        via_yuv(path, work, f"ffmpeg_jpeg_q{quality}", 26, relative=False)


def check_sequences(work):
    video = work / "test.mp4"
    src = work / "seq"
    src.mkdir()
    ffmpeg("-i", str(video), "-frames:v", "6", str(src / "in_%03d.png"))
    ffmpeg("-i", str(video), "-frames:v", "6", "-q:v", "2", str(src / "in_%03d.jpg"))
    for n in range(6):
        (src / f"late_{n + 7:03d}.png").write_bytes((src / f"in_{n + 1:03d}.png").read_bytes())
    for ext in ("png", "jpg"):
        for container, codec in (("mp4", []), ("mkv", []), ("mkv", ["-c:v", "ffv1"])):
            out = work / f"seq_{ext}{len(codec)}.{container}"
            bmpeg("-framerate", "10", "-i", str(src / f"in_%03d.{ext}"), *codec, str(out))
            count, duration, size = probe(out)
            assert (count, size) == (6, (W, H)), (ext, container, count, size)
            assert abs(duration - 0.6) < 0.02, (ext, container, duration)
            times = packet_times(out)
            assert all(abs(t - i / 10) < 0.005 for i, t in enumerate(times)), times
            floor = 30 if codec else 24
            for i in (0, 3, 5):
                want = rgb(src / f"in_{i + 1:03d}.{ext}")
                got = video_frame(out, i, (W, H))
                value = psnr(got, want)
                if VERBOSE:
                    print(f"  sequence {ext} {container} {codec} frame {i}: {value:.1f} dB")
                assert value >= floor, (ext, container, codec, i, value)
    # A start number, and a frame rate written as a fraction.
    out = work / "late.mp4"
    bmpeg("-start_number", "7", "-framerate", "30000/1001", "-i", str(src / "late_%03d.png"), str(out))
    count, duration, _ = probe(out)
    assert count == 6 and abs(duration - 6 * 1001 / 30000) < 0.02, (count, duration)
    # -frames:v cuts the sequence; a sequence ends at the first missing file.
    out = work / "cut.mp4"
    bmpeg("-framerate", "10", "-i", str(src / "in_%03d.png"), "-frames:v", "4", str(out))
    assert probe(out)[0] == 4
    (src / "gap_001.png").write_bytes((src / "in_001.png").read_bytes())
    (src / "gap_002.png").write_bytes((src / "in_002.png").read_bytes())
    (src / "gap_004.png").write_bytes((src / "in_004.png").read_bytes())
    out = work / "gap.mp4"
    bmpeg("-i", str(src / "gap_%03d.png"), str(out))
    assert probe(out)[0] == 2
    # Default frame rate is 25.
    out = work / "default_rate.mp4"
    bmpeg("-i", str(src / "in_%03d.png"), str(out))
    count, duration, _ = probe(out)
    assert count == 6 and abs(duration - 0.24) < 0.02, (count, duration)
    # Pictures into pictures.
    bmpeg("-framerate", "10", "-i", str(src / "in_%03d.png"), str(work / "copy_%02d.jpg"))
    assert size_of(work / "copy_06.jpg") == (W, H) and not (work / "copy_07.jpg").exists()


def check_name_patterns(work):
    """How `%d` in a file name becomes a number, compared with the names FFmpeg writes."""
    video = work / "test.mp4"
    for name in ("a%d.png", "b%3d.png", "c%03d.png", "d%0d.png"):
        made = []
        for tool, run in (("ours", bmpeg), ("theirs", ffmpeg)):
            folder = work / f"names_{tool}_{name[0]}"
            folder.mkdir()
            run("-i", str(video), "-frames:v", "2", str(folder / name))
            made.append(sorted(p.name for p in folder.iterdir()))
        assert made[0] == made[1] and len(made[0]) == 2, (name, made)
    # Not a pattern this build knows: refused, with no file left behind.
    folder = work / "names_bad"
    folder.mkdir()
    for name in ("%é.png", "%0é.png", "%", "%0", "%99d.png", "%d%d.png", "%d_%q.png"):
        bmpeg("-i", str(video), "-frames:v", "2", str(folder / name), reject=True)
    assert not list(folder.iterdir()), list(folder.iterdir())


def check_sequence_start(work):
    """The first picture of a sequence is the first one found among five numbers, as in FFmpeg."""
    picture = make_png(34, 18, 2, 8, False)
    for given, first, found in ((None, 0, True), (None, 1, True), (None, 4, True), (None, 5, False),
                                (7, 7, True), (7, 11, True), (7, 12, False)):
        folder = work / f"start_{given}_{first}"
        folder.mkdir()
        for n in range(first, first + 3):
            (folder / f"{n:03d}.png").write_bytes(picture)
        option = [] if given is None else ["-start_number", str(given)]
        out = folder / "out.mp4"
        bmpeg(*option, "-i", str(folder / "%03d.png"), str(out), reject=not found)
        if found:
            assert probe(out)[0] == 3, (given, first, probe(out))
        else:
            assert not out.exists(), (given, first)


def check_option_sides(work):
    """`-start_number` and `-loop` mean the input before `-i` and the output after it."""
    src = work / "sides"
    src.mkdir()
    for n in range(7, 10):
        (src / f"{n:03d}.png").write_bytes(make_png(34, 18, 2, 8, False))
    pattern = str(src / "%03d.png")
    for after, first in (([], 1), (["-start_number", "3"], 3), (["-start_number", "0"], 0)):
        out = work / f"sides_{first}"
        out.mkdir()
        bmpeg("-start_number", "7", "-i", pattern, *after, str(out / "%03d.png"))
        made = sorted(p.name for p in out.iterdir())
        assert made == [f"{n:03d}.png" for n in range(first, first + 3)], (after, made)
    video, still = str(work / "test.mp4"), str(src / "007.png")
    bad = work / "sides_bad"
    bad.mkdir()
    # Options that would do nothing on the side they stand.
    bmpeg("-start_number", "7", "-i", video, "-frames:v", "2", str(bad / "%03d.png"), reject=True)
    bmpeg("-start_number", "7", "-i", pattern, "-start_number", "7", str(bad / "a.mp4"), reject=True)
    bmpeg("-loop", "1", "-i", video, "-t", "1", str(bad / "b.gif"), reject=True)
    bmpeg("-i", video, "-t", "1", "-loop", "1", str(bad / "c.gif"), reject=True)
    bmpeg("-i", still, "-loop", "1", "-t", "1", str(bad / "d.mp4"), reject=True)
    bmpeg("-framerate", "10", "-i", video, "-frames:v", "2", str(bad / "%03d.png"), reject=True)
    bmpeg("-start_number", "7", "-i", pattern, "-framerate", "10", str(bad / "e.mp4"), reject=True)
    assert not list(bad.iterdir()), list(bad.iterdir())
    # The usual way to write "repeat for ever", next to a held picture.
    held = work / "sides.gif"
    bmpeg("-loop", "1", "-framerate", "10", "-i", still, "-t", "2", "-loop", "0", str(held))
    assert gif_delays(held) == [200], gif_delays(held)


def check_picture_limits(work):
    """More pictures than one command takes are refused, not quietly cut."""
    most = 100000
    src = work / "many"
    src.mkdir()
    # Links to a few files: one file can carry only some 65000 of them.
    for n in range(1, most + 2):
        path, real = src / f"{n}.png", src / f"{n - n % 50000 + 1}.png"
        if path == real:
            path.write_bytes(make_png(16, 16, 0, 8, False))
        elif not path.exists():
            if not real.exists():
                real.write_bytes(make_png(16, 16, 0, 8, False))
            os.link(real, path)
    pattern, out = str(src / "%d.png"), work / "many.mp4"
    bmpeg("-i", pattern, str(out), reject=True)
    bmpeg("-framerate", "1", "-i", pattern, "-t", "86000", "-ss", "20000", str(out), reject=True)
    assert not out.exists()
    bmpeg("-i", pattern, "-frames:v", "3", str(out))
    assert probe(out)[0] == 3
    timed = work / "many_timed.mp4"
    bmpeg("-i", pattern, "-t", "1", str(timed))
    assert probe(timed)[0] == 25
    # One frame too many from a video.
    long = work / "long.y4m"
    frame = b"FRAME\n" + bytes([90]) * 256 + bytes([128]) * 128
    long.write_bytes(b"YUV4MPEG2 W16 H16 F25:1 Ip A1:1 C420jpeg\n" + frame * (most + 1))
    whole = work / "long.gif"
    bmpeg("-i", str(long), str(whole), reject=True)
    assert not whole.exists()
    bmpeg("-i", str(long), "-frames:v", str(most), str(whole))
    assert sum(gif_delays(whole)) == most * 4, gif_delays(whole)
    long.unlink()


def check_frame_limit(work):
    """`-frames:v` counts the frames of the output, after `-ss` and the filters, as in FFmpeg."""
    src = work / "limit"
    src.mkdir()
    for n in range(1, 51):
        rows = b"".join(b"\0" + bytes([n * 4 + 16]) * 32 for _ in range(32))
        header = struct.pack(">IIBBBBB", 32, 32, 8, 0, 0, 0, 0)
        (src / f"{n:02d}.png").write_bytes(
            b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", header) + png_chunk(b"IDAT", zlib.compress(rows)) + png_chunk(b"IEND", b""))

    def levels(path):
        out = ffmpeg("-i", str(path), "-vf", "scale=1:1,format=gray", "-fps_mode", "passthrough", "-f", "rawvideo", "-")
        return list(out)

    pictures = ["-i", str(src / "%02d.png")]
    looped = ["-loop", "1", *pictures]
    cases = ((pictures, ["-frames:v", "5"]), (pictures, ["-ss", "0.4", "-frames:v", "5"]),
             (pictures, ["-vf", "fps=5", "-frames:v", "3"]), (pictures, ["-vf", "fps=50", "-frames:v", "7"]),
             (pictures, ["-vf", "trim=start=1", "-frames:v", "4"]), (pictures, ["-ss", "1.8", "-frames:v", "40"]),
             (looped, ["-ss", "1.8", "-frames:v", "10"]), (looped, ["-vf", "fps=5", "-frames:v", "12"]),
             (looped, ["-t", "0.2", "-frames:v", "40"]), (looped, ["-vf", "trim=end=1", "-frames:v", "40"]))
    for number, (source, options) in enumerate(cases):
        theirs = work / f"limit_{number}_theirs.mkv"
        ffmpeg(*source, *options, "-c:v", "ffv1", str(theirs))
        want = levels(theirs)
        for name in ("ours.mp4", "ours.mkv", "ours.y4m"):
            ours = work / f"limit_{number}_{name}"
            bmpeg(*source, *options, *(["-c:v", "ffv1"] if name == "ours.mkv" else []), str(ours))
            got = levels(ours)
            assert len(got) == len(want) and all(abs(a - b) <= 3 for a, b in zip(got, want)), (options, name, got, want)
        folder = work / f"limit_{number}"
        folder.mkdir()
        bmpeg(*source, *options, str(folder / "%03d.png"))
        assert len(list(folder.iterdir())) == len(want), (options, len(want), list(folder.iterdir()))


def check_still(work):
    video = work / "test.mp4"
    still = work / "still.png"
    ffmpeg("-ss", "1", "-i", str(video), "-frames:v", "1", str(still))
    jstill = work / "still.jpg"
    ffmpeg("-ss", "1", "-i", str(video), "-frames:v", "1", str(jstill))
    for path in (still, jstill):
        for container in ("mp4", "mkv"):
            out = work / f"still_{path.suffix[1:]}.{container}"
            bmpeg("-loop", "1", "-framerate", "25", "-i", str(path), "-t", "5", str(out))
            count, duration, size = probe(out)
            reference = work / f"still_ffmpeg_{path.suffix[1:]}.{container}"
            ffmpeg("-loop", "1", "-framerate", "25", "-i", str(path), "-t", "5", "-pix_fmt", "yuv420p", str(reference))
            assert (count, size) == probe(reference)[::2], (count, size, probe(reference))
            assert count == 125 and abs(duration - 5.0) < 0.05, (count, duration)
    out = work / "still_slow.mp4"
    bmpeg("-loop", "1", "-framerate", "2", "-i", str(still), "-t", "3", str(out))
    assert probe(out)[0] == 6
    out = work / "still_frames.mp4"
    bmpeg("-loop", "1", "-i", str(still), "-frames:v", "7", str(out))
    assert probe(out)[0] == 7
    # Without -loop a single picture is one frame, whatever -t says.
    out = work / "still_once.mp4"
    bmpeg("-i", str(still), str(out))
    assert probe(out)[0] == 1
    # A looped sequence wraps around.
    seq = work / "seq" / "in_%03d.png"
    out = work / "loop_seq.mp4"
    bmpeg("-loop", "1", "-framerate", "10", "-i", str(seq), "-t", "1.5", str(out))
    assert probe(out)[0] == 15


def make_bmp(w, h, mode, top_down=False, core=False):
    """A BMP file and the RGB bytes it must decode to. `mode`: 1, 4, 8 (palette), 15 (16 bits, 5-5-5),
    16 (16 bits, 5-6-5 by bit masks), 24 or 32."""
    bpp = 16 if mode in (15, 16) else mode
    palette = [(i * 53 % 256, i * 97 % 256, i * 29 % 256) for i in range(1 << bpp)] if bpp <= 8 else []
    stride = (w * bpp + 31) // 32 * 4
    rows, expected = [], []
    for y in range(h):
        if bpp <= 8:
            index = [cell_sample(x, y, 0, bpp) for x in range(w)]
            data, exp = pack_samples(index, bpp), [palette[i] for i in index]
        else:
            px = [tuple(cell_sample(x, y, c, 8) for c in range(3)) for x in range(w)]
            if mode == 24:
                data, exp = b"".join(bytes((b, g, r)) for r, g, b in px), px
            elif mode == 32:
                data, exp = b"".join(bytes((b, g, r, 0)) for r, g, b in px), px
            elif mode == 15:
                data = b"".join(((r >> 3) << 10 | (g >> 3) << 5 | b >> 3).to_bytes(2, "little") for r, g, b in px)
                exp = [tuple(((v >> 3) * 255 + 15) // 31 for v in q) for q in px]
            else:
                data = b"".join(((r >> 3) << 11 | (g >> 2) << 5 | b >> 3).to_bytes(2, "little") for r, g, b in px)
                exp = [(((r >> 3) * 255 + 15) // 31, ((g >> 2) * 255 + 31) // 63, ((b >> 3) * 255 + 15) // 31)
                       for r, g, b in px]
        rows.append(data + bytes(stride - len(data)))
        expected.append(exp)
    pixels = b"".join(rows if top_down else rows[::-1])
    entry = 3 if core else 4
    table = b"".join(bytes((b, g, r, 0)[:entry]) for r, g, b in palette)
    masks = struct.pack("<3I", 0xF800, 0x07E0, 0x001F) if mode == 16 else b""
    head_size = 12 if core else 40
    offset = 14 + head_size + len(masks) + len(table)
    if core:
        head = struct.pack("<IHHHH", 12, w, h, 1, bpp)
    else:
        head = struct.pack("<IiiHHIIiiII", 40, w, -h if top_down else h, 1, bpp, 3 if mode == 16 else 0,
                           len(pixels), 0, 0, 0, 0)
    file = b"BM" + struct.pack("<IHHI", offset + len(pixels), 0, 0, offset) + head + masks + table + pixels
    return file, bytes(v for row in expected for q in row for v in q)


def make_pnm(w, h, kind, maxval):
    """A PGM or PPM file (P2, P3, P5, P6) and the RGB bytes it must decode to."""
    channels = 3 if kind in (3, 6) else 1
    bits = max(1, maxval.bit_length())
    samples = [[cell_sample(x, y, c, bits) % (maxval + 1) for c in range(channels)] for y in range(h) for x in range(w)]
    flat = [v for q in samples for v in q]
    if kind in (5, 6):
        body = b"".join(v.to_bytes(2 if maxval > 255 else 1, "big") for v in flat)
        head = f"P{kind}\n{w} {h}\n{maxval}\n".encode()
    else:
        body = "\n".join(" ".join(str(v) for v in flat[i:i + 9]) + " # row" for i in range(0, len(flat), 9)).encode()
        head = f"P{kind}\n# made by hand\n{w} {h}\n{maxval}\n".encode()
    scale = [(v * 255 + maxval // 2) // maxval for v in flat]
    expected = bytes(scale if channels == 3 else [v for v in scale for _ in range(3)])
    return head + body, expected


def converted(work, tag, data, expected, floor=33):
    """bmpeg reads `data` (a picture file) and writes a PNG: the PNG matches `expected` closely."""
    src = work / tag
    src.write_bytes(data)
    out = work / f"{tag}.png"
    out.unlink(missing_ok=True)
    bmpeg("-i", str(src), "-frames:v", "1", str(out))
    got = psnr(rgb(out), expected)
    if VERBOSE:
        print(f"  {tag}: {got:.1f} dB")
    assert got >= floor, (tag, got)


def same_picture_file(ours, theirs, label):
    """Two BMP or PPM files have the same header and the same pixels, by the rule of same_rgb."""
    got, want = ours.read_bytes(), theirs.read_bytes()
    # The pixels start where a BMP says, and after the third line of a PPM.
    start = struct.unpack("<I", want[10:14])[0] if want[:2] == b"BM" else len(b"\n".join(want.split(b"\n", 3)[:3])) + 1
    assert got[:start] == want[:start], f"{label}: another header than FFmpeg's"
    same_rgb(got[start:], want[start:], label)


def check_bmp_ppm_output(work):
    video = work / "test.mp4"
    for ext in ("bmp", "ppm"):
        ours, theirs = work / f"one.{ext}", work / f"one_ffmpeg.{ext}"
        bmpeg("-i", str(video), "-ss", "1", "-frames:v", "1", str(ours))
        ffmpeg("-ss", "1", "-i", str(video), "-frames:v", "1", str(theirs))
        same_picture_file(ours, theirs, ext)
        bmpeg("-i", str(video), "-frames:v", "3", str(work / f"o_%02d.{ext}"))
        ffmpeg("-i", str(video), "-frames:v", "3", str(work / f"r_%02d.{ext}"))
        for n in range(1, 4):
            same_picture_file(work / f"o_{n:02d}.{ext}", work / f"r_{n:02d}.{ext}", f"{ext} {n}")
        # Odd-sized rows (the padding bytes of a BMP) come out the same too.
        odd = work / f"odd_{ext}.mp4"
        make_video(odd, "testsrc2", size=(50, 30), seconds=1)
        a, b = work / f"odd.{ext}", work / f"odd_ffmpeg.{ext}"
        bmpeg("-i", str(odd), "-frames:v", "1", str(a))
        ffmpeg("-i", str(odd), "-frames:v", "1", str(b))
        same_picture_file(a, b, f"{ext} of an odd size")
    bmpeg("-i", str(video), "-frames:v", "1", "-q:v", "3", str(work / "q.bmp"), reject=True)
    bmpeg("-i", str(video), str(work / "once.ppm"), reject=True)
    assert not (work / "once.ppm").exists() and not (work / "q.bmp").exists()


def gif_frames(path, size):
    """Every frame of a GIF as rgb24, as FFmpeg decodes it."""
    out = ffmpeg("-i", str(path), "-pix_fmt", "rgb24", "-f", "rawvideo", "-")
    n = size[0] * size[1] * 3
    assert len(out) % n == 0, (path, len(out), n)
    return [out[i:i + n] for i in range(0, len(out), n)]


def gif_delays(path):
    """The delay of each frame in hundredths of a second, read from the file itself."""
    data = path.read_bytes()
    assert data[:6] == b"GIF89a"
    delays, at = [], 13
    if data[10] & 0x80:
        at += 3 * (2 << (data[10] & 7))
    while data[at] != 0x3B:
        if data[at] == 0x21:
            if data[at + 1] == 0xF9:
                delays.append(struct.unpack("<H", data[at + 4:at + 6])[0])
            at += 2
            while data[at]:
                at += data[at] + 1
            at += 1
        else:
            flags = data[at + 9]
            at += 10 + (3 * (2 << (flags & 7)) if flags & 0x80 else 0) + 1
            while data[at]:
                at += data[at] + 1
            at += 1
    return delays


def check_gif_output(work):
    video = work / "test.mp4"
    ours, theirs = work / "ours.gif", work / "theirs.gif"
    bmpeg("-i", str(video), "-t", "1", str(ours))
    ffmpeg("-i", str(video), "-t", "1", str(theirs))
    assert ours.read_bytes()[:6] == b"GIF89a"
    count, duration, size = probe(ours)
    assert size == (W, H) and count == probe(theirs)[0] == 25, (count, size)
    assert abs(duration - 1.0) < 0.1, duration
    delays = gif_delays(ours)
    assert len(delays) == 25 and sum(delays) == 100 and all(d in (3, 4, 5) for d in delays), delays
    # Loops forever, like FFmpeg's.
    assert b"NETSCAPE2.0" in ours.read_bytes()[:40]
    want = [video_frame(video, i, (W, H)) for i in range(25)]
    got = gif_frames(ours, (W, H))
    base = gif_frames(theirs, (W, H))
    assert len(got) == 25 and len(base) == 25
    for n in (0, 12, 24):
        a, b = psnr(got[n], want[n]), psnr(base[n], want[n])
        if VERBOSE:
            print(f"  gif frame {n}: bmpeg {a:.1f} dB, ffmpeg {b:.1f} dB, {ours.stat().st_size} vs {theirs.stat().st_size} bytes")
        assert a >= 25 and a >= b - 1.0, (n, a, b)
    # Part of a video: -ss, -t and -frames:v.
    part = work / "part.gif"
    bmpeg("-i", str(video), "-ss", "1", "-t", "0.5", str(part))
    assert probe(part)[0] == 13 or probe(part)[0] == 12, probe(part)
    few = work / "few.gif"
    bmpeg("-i", str(video), "-frames:v", "5", str(few))
    assert probe(few)[0] == 5
    # A still picture held for 3 seconds is one long frame; moving parts only patch the canvas.
    still = work / "still_for_gif.png"
    ffmpeg("-ss", "1", "-i", str(video), "-frames:v", "1", str(still))
    held = work / "held.gif"
    bmpeg("-loop", "1", "-framerate", "10", "-i", str(still), "-t", "3", str(held))
    assert gif_delays(held) == [300], gif_delays(held)
    assert psnr(gif_frames(held, (W, H))[0], rgb(still)) >= 25
    # One GIF frame lasts 655.35 seconds at most, so a longer hold takes more than one.
    longer = work / "longer.gif"
    bmpeg("-loop", "1", "-framerate", "1", "-i", str(still), "-t", "700", str(longer))
    assert sum(gif_delays(longer)) == 70000, gif_delays(longer)
    frames = ffmpeg("-i", str(longer), "-fps_mode", "passthrough", "-pix_fmt", "rgb24", "-f", "rawvideo", "-")
    assert frames == gif_frames(held, (W, H))[0] * len(gif_delays(longer))
    # Two different pictures from numbered files make a slide show.
    for n, t in enumerate((0, 2), start=1):
        ffmpeg("-ss", str(t), "-i", str(video), "-frames:v", "1", str(work / f"slide_{n}.png"))
    show = work / "show.gif"
    bmpeg("-framerate", "2", "-i", str(work / "slide_%d.png"), str(show))
    assert gif_delays(show) == [50, 50], gif_delays(show)
    # What is not possible is refused, and leaves no file.
    bad = work / "bad_%03d.gif"
    bmpeg("-i", str(video), "-t", "1", str(bad), reject=True)
    bmpeg("-i", str(video), "-t", "1", "-q:v", "3", str(work / "q.gif"), reject=True)
    assert not (work / "q.gif").exists()


def check_bmp_ppm_input(work):
    # What FFmpeg writes, read back by bmpeg (320x240, so 4:2:0 loses some detail).
    for ext in ("bmp", "ppm"):
        via_yuv(work / f"one_ffmpeg.{ext}", work, f"ffmpeg_{ext}", 33)
    # Variants, with known contents.
    for mode in (1, 4, 8, 15, 16, 24, 32):
        for top_down in (False, True):
            data, expected = make_bmp(34, 18, mode, top_down)
            converted(work, f"bmp_{mode}_{int(top_down)}.bmp", data, expected)
    # An odd side cannot become video, but it can become another picture.
    bmpeg_refuses(work, "bmp_odd.bmp", make_bmp(35, 18, 24)[0])
    bmpeg("-i", str(work / "bmp_odd.bmp"), "-frames:v", "1", str(work / "bmp_odd.png"))
    assert rgb(work / "bmp_odd.png") == rgb(work / "bmp_odd.bmp") and size_of(work / "bmp_odd.png") == (35, 18)
    for mode in (8, 24):
        data, expected = make_bmp(34, 18, mode, core=True)
        converted(work, f"bmp_core_{mode}.bmp", data, expected)
    for kind in (2, 3, 5, 6):
        for maxval in (255, 15, 1000, 65535):
            data, expected = make_pnm(34, 18, kind, maxval)
            converted(work, f"pnm_{kind}_{maxval}.ppm", data, expected, 30)
    # Sequences of BMP and PPM frames make a video.
    for ext in ("bmp", "ppm"):
        out = work / f"from_{ext}.mp4"
        bmpeg("-start_number", "1", "-framerate", "10", "-i", str(work / f"o_%02d.{ext}"), str(out))
        assert probe(out)[0] == 3, ext


def bmpeg_refuses(work, tag, data):
    """A picture with an odd side cannot become video: bmpeg says so."""
    src = work / tag
    src.write_bytes(data)
    out = work / f"{tag}.out.mp4"
    bmpeg("-i", str(src), str(out), reject=True)
    assert not out.exists()


def check_bmp_ppm_refusals(work):
    out = work / "refused_bmp.mp4"
    good, _ = make_bmp(34, 18, 24)
    pnm, _ = make_pnm(34, 18, 6, 255)
    def poke(data, at, value, size=4):
        return data[:at] + value.to_bytes(size, "little") + data[at + size:]
    cases = {
        "truncated.bmp": good[:len(good) // 2],
        "short.bmp": good[:20],
        "rle.bmp": poke(good, 30, 1),
        "jpeg.bmp": poke(good, 30, 4),
        "huge.bmp": poke(poke(good, 18, 65535), 22, 65535),
        "negative.bmp": poke(good, 18, 0x80000000),
        "zero.bmp": poke(good, 22, 0),
        "planes.bmp": poke(good, 26, 2, 2),
        "depth.bmp": poke(good, 28, 7, 2),
        "header.bmp": poke(good, 14, 8),
        "offset.bmp": poke(good, 10, len(good) + 1),
        "nooffset.bmp": poke(good, 10, 0),
        "inheader.bmp": poke(good, 10, 53),
        "badindex.bmp": poke(make_bmp(34, 18, 4)[0], 46, 2),
        "truncated.ppm": pnm[:len(pnm) // 2],
        "huge.ppm": b"P6\n65535 65535\n255\n" + bytes(100),
        "zero.ppm": b"P6\n0 4\n255\n",
        "maxval.ppm": b"P6\n4 4\n65536\n" + bytes(200),
        "bits.ppm": b"P4\n8 8\n" + bytes(8),
        "text.ppm": b"P3\n2 2\n255\n1 2 3 4 5 6 7 8 999 1 2 3",
        "short.ppm": b"P3\n1000 1000\n255\n1 2 3",
        "nonumber.ppm": b"P6\nx y\n255\n",
    }
    for name, content in cases.items():
        path = work / name
        path.write_bytes(content)
        out.unlink(missing_ok=True)
        bmpeg("-i", str(path), str(out), reject=True)
        assert not out.exists(), name


def zip_bomb_png(w, h, inflated):
    head = w.to_bytes(4, "big") + h.to_bytes(4, "big") + bytes([8, 2, 0, 0, 0])
    return b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", head) + png_chunk(b"IDAT", zlib.compress(b"\0" * inflated, 9)) \
        + png_chunk(b"IEND", b"")


def check_input_refusals(work):
    out = work / "refused.mp4"
    good = work / "seq" / "in_001.png"
    data = good.read_bytes()
    bad = work / "bad"
    bad.mkdir()
    cases = {
        "missing.png": None,
        "garbage.png": b"not a picture at all",
        "empty.png": b"",
        "truncated.png": data[:len(data) // 2],
        "badcrc.png": data[:100] + bytes([data[100] ^ 0xFF]) + data[101:],
        "bomb.png": zip_bomb_png(16, 16, 200 * 1024 * 1024),
        "huge.png": zip_bomb_png(65535, 65535, 1000),
        "toosmall.png": make_png(8, 8, 2, 8, False),
        "odd.png": make_png(17, 18, 2, 8, False),
        "wide.png": make_png(5000, 16, 0, 1, False),
    }
    jpegs = make_jpeg(64, 48)
    cases.update({
        "truncated.jpg": jpegs[:len(jpegs) // 2],
        "garbage.jpg": b"\xFF\xD8\xFF\xE0 not really",
        "huge.jpg": jpegs.replace(bytes([0, 48, 0, 64, 3]), bytes([0xFF, 0xFF, 0xFF, 0xFF, 3]), 1),
        "badtable.jpg": jpegs.replace(bytes([0, 0, 0, 0, 0, 0, 0, 254, 2]), bytes([255, 255, 0, 0, 0, 0, 0, 254, 2]), 1),
        "badscan.jpg": jpegs[:jpegs.index(b"\xFF\xDA") + 20] + b"\xFF\xD9",
    })
    for name, content in cases.items():
        path = bad / name
        if content is not None:
            path.write_bytes(content)
        out.unlink(missing_ok=True)
        bmpeg("-i", str(path), str(out), reject=True)
        assert not out.exists(), name
    # Pictures of different sizes in one sequence, a first picture that does not exist, a loop that
    # never ends and two options given twice.
    mixed = work / "mixed"
    mixed.mkdir()
    (mixed / "m_001.png").write_bytes(make_png(34, 18, 2, 8, False))
    (mixed / "m_002.png").write_bytes(make_png(50, 30, 2, 8, False))
    bmpeg("-i", str(mixed / "m_%03d.png"), str(out), reject=True)
    bmpeg("-start_number", "5", "-i", str(mixed / "m_%03d.png"), str(out), reject=True)
    bmpeg("-loop", "1", "-i", str(good), str(out), reject=True)
    bmpeg("-loop", "1", "-i", str(good), "-t", "100000", str(out), reject=True)
    bmpeg("-framerate", "0", "-i", str(good), str(out), reject=True)
    bmpeg("-framerate", "5000", "-i", str(good), str(out), reject=True)
    bmpeg("-framerate", "5", "-framerate", "6", "-i", str(good), str(out), reject=True)
    bmpeg("-loop", "2", "-i", str(good), "-t", "1", str(out), reject=True)
    bmpeg("-start_number", "x", "-i", str(good), str(out), reject=True)
    assert not out.exists()


def raw_picture(path, pix_fmt, w, h, seed=1):
    """A picture file of random samples in one pixel format."""
    sizes = {"gray": 1, "gray16be": 2, "ya8": 2, "ya16be": 4, "rgb24": 3, "rgb48be": 6, "rgba": 4, "rgba64be": 8, "monob": 0,
             "gray16le": 2, "rgb48le": 6}
    count = (w + 7) // 8 * h if pix_fmt == "monob" else w * h * sizes[pix_fmt]
    data = random.Random(seed).randbytes(count)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-s", f"{w}x{h}", "-pix_fmt", pix_fmt, "-i", "-",
                    "-frames:v", "1", "-update", "1", str(path)], input=data, check=True, timeout=60)


def exact(path):
    """(pixel format, size, bytes) as FFmpeg reads a picture."""
    out = command("ffprobe", "-v", "error", "-show_entries", "stream=pix_fmt,width,height", "-of", "csv=p=0", str(path))
    return out, ffmpeg("-i", str(path), "-f", "rawvideo", "-")


def both(work, src, ext, *options):
    """The same picture command run by bmpeg and by FFmpeg: the two output files."""
    got, want = work / f"got.{ext}", work / f"want.{ext}"
    got.unlink(missing_ok=True)
    want.unlink(missing_ok=True)
    bmpeg("-i", str(src), *options, "-frames:v", "1", str(got))
    ffmpeg("-i", str(src), *options, "-filter_threads", "1", "-frames:v", "1", "-update", "1", str(want))
    return got, want


def check_exact_png(work):
    """Every kind of PNG at sizes video cannot have goes to PNG, PAM, PPM, PGM and BMP as in FFmpeg."""
    for pix_fmt in ("gray", "gray16be", "ya8", "ya16be", "rgb24", "rgb48be", "rgba", "rgba64be", "monob"):
        for w, h in ((1, 1), (7, 5), (33, 19)):
            src = work / "in.png"
            raw_picture(src, pix_fmt, w, h, w)
            for ext in ("png", "pam", "ppm", "bmp", "pgm"):
                if ext == "pgm" and pix_fmt in ("rgb48be", "rgba64be"):
                    bmpeg("-i", str(src), "-frames:v", "1", str(work / "deep.pgm"), reject=True)
                    continue
                if pix_fmt == "monob" and ext != "png":
                    continue
                got, want = both(work, src, ext)
                a, b = exact(got), exact(want)
                name = (pix_fmt, w, h, ext, a[0], b[0])
                if pix_fmt == "monob":
                    assert rgb(got) == rgb(want), name
                    continue
                assert a[0] == b[0] and len(a[1]) == len(b[1]), name
                # FFmpeg does not round 16-bit colour exactly on its way to 8 bits.
                near = 1 if pix_fmt in ("rgb48be", "rgba64be") and ext == "bmp" else 0
                assert max(abs(x - y) for x, y in zip(a[1], b[1])) <= near, name
                if ext != "png" and not near:
                    assert got.read_bytes() == want.read_bytes(), name
    got, want = both(work, src, "png", "-pix_fmt", "rgb24")
    assert exact(got) == exact(want)


def check_png_kinds(work):
    """Palettes, transparent colours, low depths and interlacing keep their pixels and opacity."""
    for color, depth in ((0, 1), (0, 2), (0, 4), (0, 8), (0, 16), (2, 8), (2, 16), (3, 1), (3, 2), (3, 4), (3, 8), (4, 8), (4, 16), (6, 8), (6, 16)):
        for interlace in (False, True):
            src = work / "in.png"
            src.write_bytes(make_png(13, 9, color, depth, interlace))
            got, want = both(work, src, "png")
            # FFmpeg keeps one bit and palettes in the file, and does not read them as exactly 16 bits.
            deep = "rgba" if color == 0 and depth == 1 or color == 3 else "rgba64be"
            a, b = (ffmpeg("-i", str(p), "-pix_fmt", deep, "-f", "rawvideo", "-") for p in (got, want))
            assert a == b, (color, depth, interlace)


def check_pnm_kinds(work):
    """PBM, PGM, PPM and PAM, text and binary, become PNG files with the pixels FFmpeg reads."""
    noise = random.Random(4)
    text = lambda n, top: " ".join(str(noise.randrange(top + 1)) for _ in range(n)).encode()
    pam = lambda depth, top, kind: f"P7\n# note\nWIDTH 5\nHEIGHT 3\nDEPTH {depth}\nMAXVAL {top}\nTUPLTYPE {kind}\nENDHDR\n".encode()
    cases = {
        "bits.pbm": b"P4\n13 3\n" + noise.randbytes(6),
        "gray.pgm": b"P5\n5 3\n255\n" + noise.randbytes(15),
        "gray16.pgm": b"P5\n5 3\n65535\n" + noise.randbytes(30),
        "gray2.pgm": b"P2\n5 3\n255\n" + text(15, 255),
        "colour.ppm": b"P6\n5 3\n255\n" + noise.randbytes(45),
        "colour16.ppm": b"P6\n5 3\n65535\n" + noise.randbytes(90),
        "colour3.ppm": b"P3\n5 3\n255\n" + text(45, 255),
        "gray.pam": pam(1, 255, "GRAYSCALE") + noise.randbytes(15),
        "alpha.pam": pam(2, 255, "GRAYSCALE_ALPHA") + noise.randbytes(30),
        "rgb.pam": pam(3, 255, "RGB") + noise.randbytes(45),
        "rgba.pam": pam(4, 255, "RGB_ALPHA") + noise.randbytes(60),
        "rgba16.pam": pam(4, 65535, "RGB_ALPHA") + noise.randbytes(120),
    }
    for name, data in cases.items():
        src = work / name
        src.write_bytes(data)
        got, want = both(work, src, "png")
        deep = "rgba" if name == "bits.pbm" else "rgba64be"
        a, b = (ffmpeg("-i", str(p), "-pix_fmt", deep, "-f", "rawvideo", "-") for p in (got, want))
        assert a == b, name
        src.write_bytes(data[:-4])
        bmpeg("-i", str(src), "-frames:v", "1", str(work / "cut.png"), reject=True)


def check_bmp_rle(work):
    """BMP files with run-length coding, 8 and 4 bits."""
    palette = b"".join(bytes([i * 16, 255 - i * 9, i * 5, 0]) for i in range(16))
    runs8 = bytes([3, 1, 0, 3, 4, 5, 6, 0, 1, 7, 0, 0, 0, 2, 2, 0, 5, 9, 0, 0, 7, 2, 0, 1])
    runs4 = bytes([5, 0x12, 0, 3, 0x45, 0x60, 0, 0, 0, 2, 1, 0, 6, 0x9A, 0, 0, 8, 0x21, 0, 1])
    for bits, runs in ((8, runs8), (4, runs4)):
        head = struct.pack("<IiiHHIIiiII", 40, 8, 3, 1, bits, 1 if bits == 8 else 2, len(runs), 0, 0, 16, 0)
        src = work / f"rle{bits}.bmp"
        src.write_bytes(b"BM" + struct.pack("<III", 54 + 64 + len(runs), 0, 54 + 64) + head + palette + runs)
        got, want = both(work, src, "png")
        assert rgb(got) == rgb(want), bits


def check_tiff(work):
    """TIFF files of FFmpeg's encoder: packing, depths, sizes, and cut or damaged files."""
    for pack in ("raw", "packbits", "lzw", "deflate"):
        for pix_fmt in ("gray", "gray16le", "ya8", "rgb24", "rgb48le", "rgba", "monob"):
            for w, h in ((1, 1), (35, 41)):
                png, src = work / "in.png", work / "in.tiff"
                raw_picture(png, {"gray16le": "gray16be", "rgb48le": "rgb48be"}.get(pix_fmt, pix_fmt), w, h, 3)
                ffmpeg("-y", "-i", str(png), "-pix_fmt", pix_fmt, "-compression_algo", pack, "-frames:v", "1", "-update", "1", str(src))
                got, want = both(work, src, "png")
                deep = "rgba" if pix_fmt == "monob" else "rgba64be"
                a, b = (ffmpeg("-i", str(p), "-pix_fmt", deep, "-f", "rawvideo", "-") for p in (got, want))
                assert a == b, (pack, pix_fmt, w, h)
        ffmpeg("-y", "-f", "lavfi", "-i", "testsrc2=size=64x48", "-pix_fmt", "rgb24", "-compression_algo", pack, "-frames:v", "1", "-update", "1", str(src))
        bmpeg("-i", str(src), str(work / f"{pack}.mp4"))
        assert size_of(work / f"{pack}.mp4") == (64, 48)
        hostile(work, src)


def check_webp(work):
    """Lossless WebP, in all the forms the encoder picks. Lossy and animated files are refused."""
    src = work / "in.webp"
    flat = "color=c=red:s=31x17"
    few = "testsrc=size=50x37,format=pal8"
    for source, pix_fmt in (("testsrc2=size=64x48", "bgra"), ("color=c=blue:s=2x2,format=bgra,crop=1:1", "bgra"), ("mandelbrot=size=129x77", "bgra"), (flat, "bgra"),
                            (few, "bgra"), ("testsrc2=size=90x60,noise=alls=40:all_seed=3", "bgra"),
                            ("testsrc2=size=40x30,format=rgba,geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':a='X*6'", "bgra")):
        for level in ("0", "4", "6"):
            ffmpeg("-y", "-f", "lavfi", "-i", source, "-pix_fmt", pix_fmt, "-c:v", "libwebp", "-lossless", "1", "-compression_level", level,
                   "-frames:v", "1", "-update", "1", str(src))
            got, want = both(work, src, "png")
            a, b = (ffmpeg("-i", str(p), "-pix_fmt", "rgba", "-f", "rawvideo", "-") for p in (got, want))
            assert a == b, (source, level)
    hostile(work, src)
    ffmpeg("-y", "-f", "lavfi", "-i", "testsrc2=size=64x48", "-pix_fmt", "yuv420p", "-c:v", "libwebp", "-frames:v", "1", "-update", "1", str(src))
    assert "lossy" in bmpeg("-i", str(src), "-frames:v", "1", str(work / "lossy.png"), reject=True)


def hostile(work, src):
    """Cut files are refused; files with a changed byte are read or refused, and never crash bmpeg."""
    data = src.read_bytes()
    bad, out = work / f"bad{src.suffix}", work / "bad_out.png"
    for i in range(12):
        bad.write_bytes(data[:len(data) * i // 12])
        bmpeg("-i", str(bad), "-frames:v", "1", str(out), reject=True)
        assert not out.exists()
    for i in range(40):
        at = (i * i * 7 + i) % min(len(data), 400)
        bad.write_bytes(data[:at] + bytes([data[at] ^ (i * 53 % 255 + 1)]) + data[at + 1:])
        done = subprocess.run([binary, "-i", str(bad), "-frames:v", "1", str(out)], env={"PATH": "/nonexistent"}, capture_output=True, timeout=60)
        assert done.returncode == 0 or done.returncode == 1 and b"bmpeg:" in done.stderr, (src, i, done.returncode, done.stderr[-300:])
        out.unlink(missing_ok=True)


def check_names(work):
    """Glob patterns, -start_number, -framerate, -ss and -t when pictures go to pictures."""
    folder = work / "names"
    folder.mkdir()
    for i in range(12):
        raw_picture(folder / f"b{i}.png", "rgba", 9, 7, i)
    raw_picture(folder / ".b5.png", "rgba", 9, 7, 99)

    def run(tool, before, pattern, after):
        out = work / "names_out"
        out.mkdir(exist_ok=True)
        for old in out.iterdir():
            old.unlink()
        tool(*before, "-i", str(folder / pattern), *after, str(out / "%02d.png"))
        return [(p.name, exact(p)) for p in sorted(out.iterdir())]
    for before, pattern, after in (([], "b%d.png", []), (["-start_number", "4"], "b%d.png", []), (["-framerate", "10"], "b%d.png", ["-t", "0.35"]),
                                   (["-framerate", "10"], "b%d.png", ["-ss", "0.3", "-start_number", "7"]), (["-loop", "1"], "b%d.png", ["-frames:v", "20"]),
                                   (["-pattern_type", "glob"], "b*.png", []), (["-pattern_type", "glob"], "b[13]?.png", []),
                                   (["-pattern_type", "glob", "-framerate", "5"], "*[2-4].png", ["-frames:v", "2"])):
        got, want = run(bmpeg, before, pattern, after), run(ffmpeg, before, pattern, after)
        assert want and got == want, (before, pattern, after, [g[0] for g in got], [w[0] for w in want])
    bmpeg("-pattern_type", "glob", "-i", str(folder / "none*.png"), str(work / "none.mp4"), reject=True)
    bmpeg("-pattern_type", "glob", "-i", str(folder / "b*.png"), str(work / "small.mp4"), reject=True)
    bmpeg("-pattern_type", "glob", "-framerate", "5", "-i", str(folder / "b*.png"), "-vf", "scale=32:32", str(work / "big.mp4"))
    assert probe(work / "big.mp4")[0] == 12 and size_of(work / "big.mp4") == (32, 32)


def check_video_to_pnm(work):
    """Video frames as PGM and PAM files."""
    video = work / "v.y4m"
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=64x48:rate=5", "-t", "0.4", "-pix_fmt", "yuv420p", str(video))
    for ext in ("pgm", "pam"):
        bmpeg("-i", str(video), "-frames:v", "1", str(work / f"g.{ext}"))
        ffmpeg("-i", str(video), "-frames:v", "1", "-update", "1", "-filter_threads", "1", str(work / f"w.{ext}"))
        a, b = exact(work / f"g.{ext}"), exact(work / f"w.{ext}")
        assert a[0] == b[0], ext
        same_rgb(a[1], b[1], f"video to {ext}")


def main():
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        check_png_output(work)
        check_png_refusals(work)
        check_jpeg_output(work)
        check_png_input(work)
        check_jpeg_input(work)
        check_sequences(work)
        check_name_patterns(work)
        check_sequence_start(work)
        check_option_sides(work)
        check_picture_limits(work)
        check_frame_limit(work)
        check_still(work)
        check_input_refusals(work)
        check_bmp_ppm_output(work)
        check_bmp_ppm_input(work)
        check_bmp_ppm_refusals(work)
        check_gif_output(work)
        for check in (check_exact_png, check_png_kinds, check_pnm_kinds, check_bmp_rle, check_tiff, check_webp, check_names, check_video_to_pnm):
            check(work)
    print("ok: images")


if __name__ == "__main__":
    binary = os.path.abspath(sys.argv[1])
    main()
