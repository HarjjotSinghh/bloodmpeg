"""Compare raw Annex B video input with FFmpeg. Run with the path to bmpeg."""
import json
import os
import subprocess
import sys
import tempfile
from fractions import Fraction
from pathlib import Path

from h264_interlaced_maker import I, P, Maker, Source, nals, x264
from h264_rewrite import Bits, Sps

binary = Path(sys.argv[1]).resolve()
failed = []
passed = 0


def run(*args, data=None, refuse=False):
    env = {**os.environ, "PATH": "/nonexistent"} if args[0] == binary else None
    p = subprocess.run(args, input=data, capture_output=True, env=env, timeout=180)
    if refuse:
        assert 0 < p.returncode < 128 and b"bmpeg:" in p.stderr, (p.returncode, p.stderr[-400:])
    elif p.returncode:
        raise AssertionError((args, p.returncode, p.stderr[-400:]))
    return p.stdout


def ffmpeg(*args):
    return run("ffmpeg", "-nostdin", "-v", "error", "-y", *args)


def case(name, task, *args):
    global passed
    try:
        task(*args)
        assert not list(Path(".").glob("*.tmp.*")), "temporary input left behind"
        passed += 1
    except AssertionError as error:
        failed.append(name)
        print(f"FAIL {name}: {error}", flush=True)


def frames(path, *options):
    rows = ffmpeg(*options, "-i", path, "-fps_mode", "passthrough", "-f", "framemd5", "-").decode().splitlines()
    base = Fraction(next(line.split()[-1] for line in rows if line.startswith("#tb 0:")))
    return [(int(row[2]) * base, row[-1].strip()) for row in
            (line.split(",") for line in rows if line.startswith("0,"))]


def compare(actual, wanted):
    assert len(actual) == len(wanted) > 0, (len(actual), len(wanted))
    for i, ((at, digest), (time, expected)) in enumerate(zip(actual, wanted)):
        assert digest == expected, (i, digest, expected)
        assert abs(at - time) <= Fraction(1, 1000), (i, at, time)


def decode(path, options=(), pipe=False):
    data = Path(path).read_bytes() if pipe else None
    run(binary, "-y", *options, "-i", "-" if pipe else path, "-an", "got.y4m", data=data)
    compare(frames("got.y4m"), frames(path, *options))


def packets(path):
    raw = run("ffprobe", "-v", "error", "-show_entries", "packet=pts_time,dts_time", "-of", "json", path)
    return json.loads(raw)["packets"]


def copy(path, suffix, reordered=False, options=()):
    out = "copied." + suffix
    run(binary, "-y", *options, "-i", path, "-c", "copy", out)
    expected = frames(path, *options)
    compare(frames(out), expected)
    got = packets(out)
    assert len(got) == len(expected), len(got)
    if reordered:
        # FFmpeg loses the decode delay when copying these raw streams.
        times = [Fraction(p["pts_time"]) for p in got]
        assert times != sorted(times), "missing composition offsets"
        for at, (time, _) in zip(sorted(times), expected):
            assert abs(at - time) <= Fraction(1, 1000), (at, time)
    else:
        ffmpeg(*options, "-i", path, "-c", "copy", "ref." + suffix)
        ref = packets("ref." + suffix)
        assert len(got) == len(ref)
        for i, (ours, theirs) in enumerate(zip(got, ref)):
            for key in ("pts_time", "dts_time"):
                assert abs(Fraction(ours[key]) - Fraction(theirs[key])) <= Fraction(1, 1000), (i, ours, theirs)


def convert(path):
    run(binary, "-y", "-i", path, "-c:v", "libx264", "encoded.mp4")
    ffmpeg("-i", path, "-c:v", "libx264", "encoded-ref.mp4")
    got = sorted(Fraction(p["pts_time"]) for p in packets("encoded.mp4"))
    ref = sorted(Fraction(p["pts_time"]) for p in packets("encoded-ref.mp4"))
    assert len(frames("encoded.mp4")) == len(got) == len(ref) == 30
    assert all(abs(x - y) <= Fraction(1, 1000) for x, y in zip(got, ref)), (got, ref)


def untimed(unit):
    """Keep the progressive x264 SPS through cropping and turn off VUI."""
    if unit[0] & 31 != 7:
        return unit
    s = Sps(unit)
    padded = s.tail + "0" * (-len(s.tail) % 8)
    b = Bits(int(padded, 2).to_bytes(len(padded) // 8, "big"))
    b.ue(), b.ue()
    assert b.u(1) == 1
    b.u(1)
    if b.u(1):
        for _ in range(4):
            b.ue()
    s.tail = s.tail[:b.pos] + "0"
    return s.nal()


def reject(data):
    Path("bad.h264").write_bytes(data)
    run(binary, "-y", "-i", "bad.h264", "bad.y4m", refuse=True)


def fixtures():
    pattern = ("-f", "lavfi", "-i", "testsrc2=size=128x96:rate=30:duration=1")
    ffmpeg(*pattern, "-c:v", "libx264", "-bf", "0", "plain.h264")
    ffmpeg(*pattern, "-c:v", "libx264", "-x264-params", "bframes=3:b-adapt=0:keyint=12:slices=3", "b.h264")
    ffmpeg(*pattern, "-c:v", "libx264", "-flags", "+ildct+ilme", "-x264-params", "tff=1:aud=1", "inter.h264")
    ffmpeg(*pattern, "-c:v", "libx265", "-x265-params", "pools=none:log-level=error:bframes=0", "plain.hevc")
    Path("plain.h265").write_bytes(Path("plain.hevc").read_bytes())
    fields = x264(128, 48, 24, "cabac=0:ref=3:bframes=2:b-adapt=0:weightp=0:keyint=8:scenecut=0:threads=1:qp=26", source="testsrc2")
    m = Maker(Source(fields), poc_type=1)
    m.pair(I, P, 0, idr=True)
    for i in range(1, 8):
        m.pair(P, P, i)
    Path("fields.h264").write_bytes(m.out)
    plain = Path("plain.h264").read_bytes()
    Path("untimed.h264").write_bytes(b"".join(b"\0\0\0\1" + untimed(n) for n in nals(plain)))
    for suffix in ("264", "avc", "h26l", "bin"):
        Path("plain." + suffix).write_bytes(plain)


with tempfile.TemporaryDirectory(prefix="bmpeg-raw-video-") as work:
    os.chdir(work)
    fixtures()
    for path in ("plain.h264", "plain.264", "plain.avc", "plain.h26l", "b.h264", "inter.h264", "fields.h264",
                 "untimed.h264", "plain.hevc", "plain.h265"):
        case(path, decode, path)
    case("named format", decode, "plain.bin", ("-f", "h264"))
    case("stdin", decode, "b.h264", ("-f", "h264"), True)
    case("sniffed HEVC", decode, "plain.hevc", (), True)
    for path in ("untimed.h264", "b.h264", "plain.hevc"):
        for option in ("-framerate", "-r"):
            case(f"{option} {path}", decode, path, (option, "20"))
    for suffix in ("mp4", "mkv"):
        case("plain copy " + suffix, copy, "plain.h264", suffix)
        case("B copy " + suffix, copy, "b.h264", suffix, True)
    case("HEVC copy", copy, "plain.hevc", "mp4")
    case("HEVC MKV", copy, "plain.hevc", "mkv")
    for path in ("plain.h264", "plain.hevc"):
        case(f"copy -r {path}", copy, path, "mp4", False, ("-r", "20"))
    case("conversion", convert, "b.h264")
    data = Path("plain.h264").read_bytes()
    case("empty", reject, b"")
    case("truncated", reject, data[:10])
    case("garbage", reject, b"not a bitstream" * 20)
    case("no parameter sets", reject, b"".join(b"\0\0\1" + n for n in nals(data) if n[0] & 31 not in (7, 8)))

print(f"raw video: {passed} passed, {len(failed)} failed")
sys.exit(bool(failed))
