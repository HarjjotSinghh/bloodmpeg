"""Check the pure Blood VP9 decoder against FFmpeg, picture by picture.

Usage: python3 tests/vp9_decode.py /absolute/path/to/bmpeg [filter ...]

FFmpeg and libvpx-vp9 make the fixtures; FFmpeg's own VP9 decoder gives the MD5 of every picture. The
converter runs without FFmpeg on its PATH. A filter keeps the cases whose name contains it. Set
VP9_SPEED=1 to time the decoder next to FFmpeg's at 1280x720. VP9_SEED=n picks the noise that fills
the pictures (default 7).
"""
import hashlib
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

binary = Path(sys.argv[1]).resolve()
only = sys.argv[2:]
work = Path(tempfile.mkdtemp(prefix="vp9_decode_"))
SEED = int(os.environ.get("VP9_SEED", "7"))
failures = []
counts = {"pass": 0, "fail": 0}

# Picture bytes for one luma sample, as (numerator, denominator), by Y4M colour tag.
COLOURS = {"420jpeg": (3, 2), "420mpeg2": (3, 2), "420": (3, 2), "422": (2, 1), "444": (3, 1), "440": (2, 1),
           "420p10": (3, 1), "422p10": (4, 1), "444p10": (6, 1), "440p10": (4, 1),
           "420p12": (3, 1), "422p12": (4, 1), "444p12": (6, 1), "440p12": (4, 1)}
FAST = "-deadline realtime -cpu-used 8"


def wanted(name):
    return not only or any(f in name for f in only)


def case(name, body):
    """Runs one named case and counts it."""
    if not wanted(name):
        return
    try:
        body()
        counts["pass"] += 1
        print(f"ok   {name}")
    except Exception as error:
        counts["fail"] += 1
        failures.append(name)
        print(f"FAIL {name}: {error}")


def ffmpeg(*args, timeout=600):
    result = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", *args], capture_output=True, timeout=timeout)
    assert result.returncode == 0, result.stderr[-600:]
    return result.stdout


def run(*args, timeout=600, env=()):
    env = {**os.environ, "PATH": "/nonexistent", **dict(env)}
    return subprocess.run([binary, *args], env=env, capture_output=True, timeout=timeout)


def make(name, size, frames, options="", source="testsrc2", noise=12, pixels="yuv420p", kind="ivf"):
    """Encodes a fixture with libvpx-vp9 and returns its path."""
    path = work / f"{name}.{kind}"
    filters = f"noise=alls={noise}:allf=t:all_seed={SEED}" if noise else "null"
    ffmpeg("-f", "lavfi", "-i", f"{source}=size={size}:rate=25", "-frames:v", str(frames), "-vf", filters,
           "-pix_fmt", pixels, "-c:v", "libvpx-vp9", *options.split(), str(path))
    return path


def expected(path, *options):
    """FFmpeg's MD5 of every decoded picture."""
    text = ffmpeg("-i", str(path), "-map", "0:v:0", *options, "-fps_mode", "passthrough", "-f", "framemd5", "-")
    lines = [line for line in text.decode().splitlines() if line and not line.startswith("#")]
    return [line.split(",")[-1].strip() for line in lines]


def pictures(data):
    """The MD5 of every picture in a Y4M file."""
    head = data[:data.index(b"\n")].decode()
    fields = {f[0]: f[1:] for f in head.split()[1:] if f[0] in "WHC"}
    width, height, colour = int(fields["W"]), int(fields["H"]), fields.get("C", "420jpeg")
    up, down = COLOURS[colour]
    deep = 2 if "p1" in colour else 1
    if colour.startswith("420"):
        step = (width * height + 2 * ((width + 1) // 2) * ((height + 1) // 2)) * deep
    elif colour.startswith("422"):
        step = (width * height + 2 * ((width + 1) // 2) * height) * deep
    elif colour.startswith("440"):
        step = (width * height + 2 * width * ((height + 1) // 2)) * deep
    else:
        step = width * height * up // down
    at = len(head) + 1
    out = []
    while at < len(data):
        end = data.index(b"\n", at)
        assert data[at:end] == b"FRAME", data[at:end]
        picture = data[end + 1:end + 1 + step]
        assert len(picture) == step, "the last picture is cut"
        out.append(hashlib.md5(picture).hexdigest())
        at = end + 1 + step
    return out


def decoded(path, *options, env=()):
    target = work / f"{path.name}.y4m"
    result = run("-i", str(path), *options, str(target), env=env)
    assert result.returncode == 0, result.stderr[-600:]
    data = target.read_bytes()
    target.unlink()
    return pictures(data)


def compare(path, env=()):
    ours, theirs = decoded(path, env=env), expected(path)
    assert theirs, "FFmpeg decoded no pictures"
    assert len(ours) == len(theirs), f"{len(ours)} pictures, FFmpeg has {len(theirs)}"
    for i, (a, b) in enumerate(zip(ours, theirs)):
        assert a == b, f"picture {i} differs"


def check(name, size, frames, options="", env=(), **kw):
    case(name, lambda: compare(make(name, size, frames, options, **kw), env))


def sizes():
    for size in ["2x2", "8x8", "16x16", "18x34", "34x18", "62x66", "64x64", "66x62", "130x70", "200x120", "322x182"]:
        check(f"size_{size}", size, 6, "-crf 30 -b:v 0")
    # Odd sizes: chroma planes round up, and the loop filter meets a last odd row and column.
    check("size_odd_1x1", "1x1", 6, "-crf 30 -b:v 0", source="color", noise=0)
    for size in ["3x5", "9x7", "17x33", "65x63", "71x129", "131x67", "201x119"]:
        check(f"size_odd_{size}", size, 6, "-crf 30 -b:v 0")
    check("size_wide", "2050x18", 4, f"-crf 40 -b:v 0 {FAST}")
    check("size_tall", "18x2050", 4, f"-crf 40 -b:v 0 {FAST}")


def tools():
    for speed in range(0, 6):
        check(f"good_cpu{speed}", "176x144", 12, f"-deadline good -cpu-used {speed} -crf 32 -b:v 0")
    for speed in range(5, 9):
        check(f"realtime_cpu{speed}", "176x144", 12, f"-deadline realtime -cpu-used {speed} -b:v 300k")
    check("best", "96x80", 8, "-deadline best -crf 24 -b:v 0")
    for crf in [0, 4, 15, 45, 63]:
        check(f"crf{crf}", "176x144", 6, f"-crf {crf} -b:v 0 -cpu-used 4")
    check("smooth", "320x180", 12, "-crf 50 -b:v 0 -cpu-used 2", source="gradients", noise=0)
    check("flat", "128x128", 10, "-crf 40 -b:v 0", source="color", noise=0)
    check("fractal", "320x180", 20, "-crf 30 -b:v 0 -cpu-used 1", source="mandelbrot", noise=0)
    check("lossless", "176x144", 6, "-lossless 1")
    check("lossless_odd", "67x45", 5, "-lossless 1")
    check("intra_only_gop", "176x144", 6, "-g 1 -crf 30 -b:v 0")
    check("resilient", "176x144", 12, "-error-resilient 1 -crf 34 -b:v 0")
    check("parallel", "176x144", 12, "-frame-parallel 1 -crf 34 -b:v 0")
    check("resilient_partitions", "176x144", 12, "-error-resilient default+partitions -crf 34 -b:v 0")
    for mode in range(0, 5):
        check(f"aq{mode}", "320x180", 12, f"-aq-mode {mode} -b:v 250k -cpu-used 3")
    check("sharpness", "176x144", 10, "-sharpness 5 -crf 40 -b:v 0")
    check("screen", "320x180", 12, "-tune-content screen -crf 34 -b:v 0", noise=0)


def references():
    """Hidden pictures, compound prediction, superframes and pictures that are only shown again."""
    check("altref", "176x144", 40, "-auto-alt-ref 1 -lag-in-frames 25 -crf 34 -b:v 0 -cpu-used 2")
    check("altref_layers", "176x144", 60, "-auto-alt-ref 6 -lag-in-frames 25 -crf 36 -b:v 0 -cpu-used 2")
    check("altref_noise", "320x180", 40, "-auto-alt-ref 1 -lag-in-frames 19 -arnr-strength 6 -b:v 200k -cpu-used 1",
          noise=30)
    check("still_altref", "176x144", 50, "-auto-alt-ref 1 -lag-in-frames 25 -crf 30 -b:v 0", source="smptebars", noise=0)
    check("two_keys", "176x144", 40, "-g 15 -crf 34 -b:v 0 -auto-alt-ref 1 -lag-in-frames 16")


def tiles():
    for columns, size in [(1, "640x360"), (2, "1280x72"), (3, "2048x64")]:
        check(f"columns{1 << columns}", size, 8, f"-tile-columns {columns} -crf 36 -b:v 0 -cpu-used 5")
    for rows in [1, 2]:
        check(f"rows{1 << rows}", "320x360", 8, f"-tile-rows {rows} -crf 36 -b:v 0 -cpu-used 5")
    check("columns_rows", "640x360", 8, "-tile-columns 1 -tile-rows 2 -crf 36 -b:v 0 -cpu-used 4")
    check("row_mt", "640x360", 8, "-row-mt 1 -tile-columns 1 -threads 4 -crf 36 -b:v 0 -cpu-used 4")


def threads():
    """The pictures do not depend on the number of threads."""
    def body():
        path = make("threads", "640x360", 30, "-tile-columns 1 -crf 34 -b:v 0 -cpu-used 5")
        for width in ["1", "2", "3", "8"]:
            compare(path, {"BLOOD_THREADS": width}.items())
    case("threads", body)


def formats():
    for name, pixels in [("p0", "yuv420p"), ("p1_422", "yuv422p"), ("p1_444", "yuv444p"), ("p1_440", "yuv440p"),
                         ("p2_10", "yuv420p10le"), ("p2_12", "yuv420p12le"),
                         ("p3_422_10", "yuv422p10le"), ("p3_444_10", "yuv444p10le"), ("p3_440_10", "yuv440p10le"),
                         ("p3_444_12", "yuv444p12le")]:
        for size in ["176x144", "67x45"]:
            check(f"format_{name}_{size}", size, 10, "-crf 30 -b:v 0 -cpu-used 3", pixels=pixels)
    check("format_p2_lossless", "96x80", 5, "-lossless 1", pixels="yuv420p10le")


def containers():
    for kind in ["ivf", "webm", "mkv"]:
        check(f"container_{kind}", "176x144", 30, "-crf 34 -b:v 0 -auto-alt-ref 1 -lag-in-frames 16", kind=kind)

    def converts():
        path = make("to_mp4", "176x144", 20, "-crf 30 -b:v 0", kind="mkv")
        target = work / "to_mp4.mp4"
        result = run("-i", str(path), str(target))
        assert result.returncode == 0, result.stderr[-600:]
        assert len(expected(target)) == 20
    case("container_to_mp4", converts)

    def starts():
        """Seeking begins at a key picture and drops what comes before the wanted time."""
        path = make("seek", "176x144", 60, "-g 20 -crf 34 -b:v 0", kind="mkv")
        ours = decoded(path, "-ss", "1.2")
        assert ours == expected(path)[30:], len(ours)
    case("container_seek", starts)


def packets(data):
    """The IVF header and the packets of an IVF file with their headers."""
    at, out = 32, []
    while at < len(data):
        size = int.from_bytes(data[at:at + 4], "little")
        out.append((data[at:at + 12], data[at + 12:at + 12 + size]))
        at += 12 + size
    return data[:32], out


def pack(head, parts):
    return head + b"".join(len(p).to_bytes(4, "little") + h[4:] + p for h, p in parts)


def rejects(name, data, reason=None, kind="ivf"):
    def body():
        path = work / f"{name}.{kind}"
        path.write_bytes(data)
        result = run("-i", str(path), str(work / f"{name}.y4m"), timeout=60)
        said = result.stderr.decode(errors="replace")
        assert result.returncode == 1, (result.returncode, said[-300:])
        assert "bmpeg:" in said and "panic" not in said, said[-300:]
        assert reason is None or reason in said, said
    case(name, body)


def survives(name, data):
    """A damaged stream must finish, with an error or with pictures, and never panic."""
    def body():
        path = work / f"{name}.ivf"
        path.write_bytes(data)
        result = run("-i", str(path), str(work / f"{name}.y4m"), timeout=60)
        assert result.returncode in (0, 1), (result.returncode, result.stderr[-300:])
        assert b"panic" not in result.stderr and b"trap" not in result.stderr, result.stderr[-300:]
        assert result.returncode == 0 or b"bmpeg:" in result.stderr, result.stderr[-300:]
    case(name, body)


def damaged():
    if only and not any("damaged".startswith(f) or f.startswith("damaged") or f.startswith("refuse") for f in only):
        return
    good = make("damaged_source", "176x144", 12, "-crf 30 -b:v 0 -auto-alt-ref 1 -lag-in-frames 8").read_bytes()
    head, parts = packets(good)
    rejects("refuse_empty", b"")
    rejects("refuse_header_only", head, "")
    rejects("refuse_header_cut", good[:20])
    rejects("refuse_last_byte", good[:-1])
    rejects("refuse_first_missing", pack(head, parts[1:]), "refers to a picture that is not there")
    first_head, first = parts[0]
    rejects("refuse_marker", pack(head, [(first_head, bytes([first[0] ^ 0x80]) + first[1:])]))
    rejects("refuse_sync", pack(head, [(first_head, first[:1] + b"\0\0\0" + first[4:])]))
    for i, keep in enumerate([1, 5, 12, len(first) // 4, len(first) // 2]):
        rejects(f"refuse_cut_picture{i}", pack(head, [(first_head, first[:keep])]))

    def resized():
        """Two sizes in one file are refused with a reason; FFmpeg would rescale the second."""
        a = packets(make("resized_a", "176x144", 3, "-crf 30 -b:v 0").read_bytes())
        b = packets(make("resized_b", "128x96", 3, "-crf 30 -b:v 0").read_bytes())
        path = work / "resized.ivf"
        later = [((h[:4] + (int.from_bytes(h[4:12], "little") + 3).to_bytes(8, "little")), p) for h, p in b[1]]
        path.write_bytes(pack(a[0], a[1] + later))
        result = run("-i", str(path), str(work / "resized.y4m"))
        assert result.returncode == 1 and b"changes its picture size" in result.stderr, result.stderr[-300:]
    case("refuse_resized", resized)

    # Flipped bytes at many places, in headers and in coded data, in key and inter pictures.
    step = max(1, len(good) // 40)
    for i, at in enumerate(range(44, len(good) - 8, step)):
        data = bytearray(good)
        for k in range(1 + i % 4):
            data[at + k] ^= (0xFF, 0x01, 0x80, 0x55)[i % 4]
        survives(f"damaged_flip{i}", bytes(data))
    for i, (h, p) in enumerate(parts[:4]):
        for at in range(1, min(len(p), 16), 2):
            hurt = bytearray(p)
            hurt[at] ^= 0x5A
            survives(f"damaged_head{i}_{at}", pack(head, parts[:i] + [(h, bytes(hurt))] + parts[i + 1:]))
    survives("damaged_hole", pack(head, parts[:3] + parts[5:]))
    survives("damaged_order", pack(head, parts[:2] + parts[4:6] + parts[2:4]))


def speed():
    if os.environ.get("VP9_SPEED") != "1":
        return
    path = make("speed", "1280x720", 150, "-b:v 2500k -deadline good -cpu-used 4 -tile-columns 2 -row-mt 1 -threads 4",
                noise=6)
    every = str(os.cpu_count())
    for label, count in [("one thread", "1"), (f"{every} threads", every)]:
        start = time.time()
        ffmpeg("-threads", count, "-i", str(path), "-f", "null", "-")
        theirs = time.time() - start
        start = time.time()
        result = run("-i", str(path), "/dev/shm/vp9_speed.y4m", env={"BLOOD_THREADS": count}.items())
        ours = time.time() - start
        assert result.returncode == 0, result.stderr
        os.unlink("/dev/shm/vp9_speed.y4m")
        print(f"speed 1280x720 x150, {label}: bmpeg {150 / ours:.1f} fps, ffmpeg {150 / theirs:.1f} fps")


sizes()
tools()
references()
tiles()
threads()
formats()
containers()
damaged()
speed()
print(f"{counts['pass']} passed, {counts['fail']} failed")
if failures:
    print("failed:", ", ".join(failures))
    sys.exit(1)
if not counts["pass"] and os.environ.get("VP9_SPEED") != "1":
    print("no case has a name with any of:", ", ".join(only))
    sys.exit(1)
