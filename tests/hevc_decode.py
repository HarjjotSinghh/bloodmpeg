"""Check the pure Blood HEVC decoder against FFmpeg, byte for byte.

Usage: python3 tests/hevc_decode.py /absolute/path/to/bmpeg [filter ...]

FFmpeg and libx265 make the fixtures and the reference pictures. The converter runs without FFmpeg
on its PATH. A filter keeps the cases whose name contains it. Set HEVC_SPEED=1 to time the decoder
next to FFmpeg's. HEVC_SEED=n picks the noise that fills the pictures (default 7).
"""
import os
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


def check(name, size, frames, x265, **kw):
    if not wanted(name):
        return
    try:
        path = make(name, size, frames, x265, **kw)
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
    rejects("refuse_inter", inter.read_bytes(), "not supported")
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
damaged()
speed()
print(f"{counts['pass']} passed, {counts['fail']} failed")
if failures:
    print("failed:", ", ".join(failures))
    sys.exit(1)
