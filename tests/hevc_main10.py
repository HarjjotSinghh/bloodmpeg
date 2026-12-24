"""Check 10-bit HEVC decoding and the way from HEVC in any container to filters and encoders.

Usage: python3 tests/hevc_main10.py /absolute/path/to/bmpeg [filter ...]

FFmpeg and libx265 make the fixtures and the reference pictures, times and samples. The converter
runs without FFmpeg on its PATH. A filter keeps the cases whose name contains it.
"""
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path

binary = Path(sys.argv[1]).resolve()
only = sys.argv[2:]
work = Path(tempfile.mkdtemp(prefix="hevc_main10_"))
failures = []
passed = 0


def ffmpeg(*args):
    result = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *map(str, args)],
                            capture_output=True, timeout=300)
    assert result.returncode == 0, result.stderr[-500:]
    return result.stdout


def probe(path, stream, entry):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", stream, "-show_entries", entry,
                          "-of", "csv=p=0", str(path)], capture_output=True, timeout=120)
    assert out.returncode == 0, out.stderr[-500:]
    return [line.strip(",") for line in out.stdout.decode().split() if line.strip(",")]


def run(*args, timeout=300):
    env = {**os.environ, "PATH": "/nonexistent"}
    return subprocess.run([str(binary), *map(str, args)], env=env, capture_output=True, timeout=timeout)


def convert(source, target, *options):
    path = work / target
    path.unlink(missing_ok=True)
    result = run("-i", source, *options, path)
    assert result.returncode == 0, result.stderr[-500:]
    return path


def case(name, body):
    """Runs one check and counts it."""
    global passed
    if only and not any(f in name for f in only):
        return
    try:
        body()
        passed += 1
        print(f"ok   {name}")
    except Exception as error:
        failures.append(name)
        print(f"FAIL {name}: {type(error).__name__} {str(error)[:400]}")


def make(name, size="320x240", frames=12, x265="", pix="yuv420p10le", rate="25", noise=20, filters=""):
    path = work / name
    ffmpeg("-f", "lavfi", "-i", f"testsrc2=size={size}:rate={rate}", "-frames:v", frames,
           "-vf", f"{filters}format={pix},noise=alls={noise}:allf=t:all_seed=5", "-pix_fmt", pix, "-c:v", "libx265",
           "-x265-params", f"pools=none:log-level=error:{x265}", path)
    return path


def same(ours, theirs, what):
    if ours == theirs:
        return
    at = next((i for i, (a, b) in enumerate(zip(ours, theirs)) if a != b), min(len(ours), len(theirs)))
    raise AssertionError(f"{what}: {len(ours)} and {len(theirs)} bytes, first difference at {at}")


def body_of(data):
    return data[data.index(b"\n"):]


# Coding tools of x265, each with pictures busy enough to use them.
TOOLS = [
    ("intra", dict(x265="keyint=1")),
    ("intra_fine", dict(x265="keyint=1:qp=2")),
    ("intra_coarse", dict(x265="keyint=1:qp=48", noise=4)),
    ("qp_zero", dict(x265="qp=0", frames=6)),
    ("lossless", dict(x265="lossless=1", frames=6)),
    ("cu_lossless", dict(x265="cu-lossless=1:rd=5:qp=4", frames=6)),
    ("low_delay", dict(x265="bframes=0:ref=4")),
    ("pyramid", dict(x265="bframes=8:b-pyramid=1:ref=5", frames=30)),
    ("weighted", dict(x265="weightp=1:weightb=1:bframes=3", frames=20, filters="fade=in:0:20,")),
    ("partitions", dict(x265="rect=1:amp=1:tu-intra-depth=4:tu-inter-depth=4:limit-tu=0", frames=16)),
    ("transform_skip", dict(x265="tskip=1:rdpenalty=2:qp=12")),
    ("scaling_lists", dict(x265="scaling-list=default:qp=20")),
    ("small_blocks", dict(x265="ctu=16:min-cu-size=8:max-tu-size=16")),
    ("slices", dict(x265="slices=4:wpp=1:pools=2", size="640x480", frames=6)),
    ("wavefront", dict(x265="wpp=1", size="640x360", frames=8)),
    ("no_filters", dict(x265="deblock=0:sao=0:strong-intra-smoothing=0:signhide=0")),
    ("filter_offsets", dict(x265="deblock=3,-3:cbqpoffs=5:crqpoffs=-5:qp=34")),
    ("adaptive_qp", dict(x265="aq-mode=3:aq-strength=2:qg-size=16:crf=26")),
    ("constrained_intra", dict(x265="constrained-intra=1")),
    ("open_gop", dict(x265="open-gop=1:keyint=8:min-keyint=8:bframes=3", frames=30)),
    ("cropped", dict(size="322x182")),
    ("tiny", dict(size="64x64", x265="ctu=32")),
    ("full_range", dict(x265="range=full")),
    ("other_rate", dict(rate="30000/1001")),
]


def tools():
    for name, options in TOOLS:
        def check(name=name, options=options):
            source = make(f"{name}.hevc", **options)
            width, height = map(int, probe(source, "v:0", "stream=width,height")[0].split(","))
            # The header is FFmpeg's own too: depth, colour range, rate and pixel shape.
            ours = convert(source, f"{name}.y4m").read_bytes()
            theirs = ffmpeg("-i", source, "-strict", "-1", "-f", "yuv4mpegpipe", "-")
            same(ours, theirs, "10 bits")
            small = convert(source, f"{name}_8.y4m", "-vf", f"scale={width}:{height}").read_bytes()
            theirs = ffmpeg("-i", source, "-pix_fmt", "yuv420p", "-f", "yuv4mpegpipe", "-")
            same(body_of(small), body_of(theirs), "8 bits")
        case(f"main10_{name}", check)


def times_of(path, stream):
    """Shown times in display order from the first of all streams on, in seconds."""
    return sorted(float(t) for t in probe(path, stream, "packet=pts_time"))


def close_to(ours, theirs, slack, what):
    assert len(ours) == len(theirs), f"{what}: {len(ours)} times, expected {len(theirs)}"
    worst = max(abs(a - b) for a, b in zip(ours, theirs))
    assert worst <= slack, f"{what}: off by {worst} s"


def with_sound(name, video, *options):
    path = work / name
    ffmpeg("-i", video, "-f", "lavfi", "-i", "sine=frequency=500:sample_rate=48000:duration=2", "-map", "0:v",
           "-map", "1:a", "-c:v", "copy", "-c:a", "aac", *options, path)
    return path


def frames_of(path, *options):
    return ffmpeg("-i", path, "-map", "0:v", "-fps_mode", "passthrough", *options, "-pix_fmt", "yuv420p", "-f", "rawvideo", "-")


def likeness(a, b):
    """PSNR over all samples of two raw videos."""
    assert len(a) == len(b) and a, f"{len(a)} and {len(b)} bytes"
    step = max(1, len(a) // 400000)
    pairs = list(zip(a[::step], b[::step]))
    error = sum((x - y) ** 2 for x, y in pairs) / len(pairs)
    return 99 if error == 0 else 10 * math.log10(65025 / error)


def containers():
    for pix, depth in [("yuv420p", 8), ("yuv420p10le", 10)]:
        # Matroska needs frames that carry times, so the fixtures start from MP4.
        base = make(f"base{depth}.mp4", frames=60, rate="30", pix=pix, noise=0, x265="bframes=4:keyint=20:min-keyint=20")
        for kind in ["mp4", "mov", "mkv", "ts", "hevc"]:
            def check(kind=kind, base=base, depth=depth):
                if kind == "hevc":
                    source = work / f"c{depth}.hevc"
                    ffmpeg("-i", base, "-c", "copy", source)
                else:
                    source = with_sound(f"c{depth}.{kind}", base)
                flipped = convert(source, f"c{depth}_{kind}.y4m", "-vf", "hflip").read_bytes()
                theirs = ffmpeg("-i", source, "-map", "0:v", "-fps_mode", "passthrough", "-vf", "format=yuv420p,hflip",
                                "-f", "yuv4mpegpipe", "-")
                same(body_of(flipped), body_of(theirs), "filtered pictures")
                out = convert(source, f"c{depth}_{kind}.mp4", "-vf", "scale=160:120", "-c:v", "h264")
                assert probe(out, "v:0", "stream=codec_name") == ["h264"]
                want = times_of(source, "v:0") if kind != "hevc" else [i / 30 for i in range(60)]
                first = min(want)
                if kind != "hevc":
                    sound = times_of(source, "a:0")
                    # FFmpeg shows the priming of AAC before zero.
                    first = min(first, max(0, sound[0]) if kind != "ts" else sound[0])
                    assert abs(len(times_of(out, "a:0")) - len(sound)) <= 1, "sound packets"
                close_to(times_of(out, "v:0"), [t - first for t in want], 0.0011, "video")
                score = likeness(frames_of(out), frames_of(source, "-vf", "scale=160:120:flags=bicubic"))
                assert score > 28, f"PSNR {score:.1f}"
            case(f"to_h264_{depth}bit_{kind}", check)


def timing():
    base = make("vfr_base.mp4", frames=50, rate="25", pix="yuv420p10le", noise=0, x265="bframes=3")

    def variable():
        for kind in ["mp4", "mkv"]:
            source = work / f"vfr.{kind}"
            ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25", "-frames:v", 40, "-vf",
                   "select='not(mod(n,3))+lt(n,12)',format=yuv420p10le", "-fps_mode", "vfr", "-c:v", "libx265", "-x265-params",
                   "pools=none:log-level=error:bframes=3", source)
            want = times_of(source, "v:0")
            assert len({round(b - a, 2) for a, b in zip(want, want[1:])}) > 1, "the fixture has one frame rate"
            close_to(times_of(convert(source, f"vfr_{kind}.mp4", "-c:v", "h264"), "v:0"),
                     [t - want[0] for t in want], 0.0011, kind)
    case("variable_rate", variable)

    def cut():
        # The start falls between two key pictures, among reordered pictures.
        source = make("cut_source.mp4", frames=75, noise=0, x265="bframes=4:keyint=25:min-keyint=25")
        for name, options, first, count in [("cut", ("-ss", "1.4", "-t", "0.8"), 35, 20), ("head", ("-t", "0.48"), 0, 12),
                                            ("tail", ("-ss", "2.6"), 65, 10)]:
            whole = ffmpeg("-i", source, "-pix_fmt", "yuv420p10le", "-f", "rawvideo", "-")
            size = 320 * 240 * 3
            ours = convert(source, f"{name}.y4m", *options).read_bytes()
            ours = body_of(ours)[1:]
            pictures = [ours[i * (size + 6) + 6:(i + 1) * (size + 6)] for i in range(len(ours) // (size + 6))]
            assert len(pictures) == count, f"{name}: {len(pictures)} pictures"
            same(b"".join(pictures), whole[first * size:(first + count) * size], name)
            out = convert(source, f"{name}.mp4", *options, "-c:v", "h264")
            close_to(times_of(out, "v:0"), [i / 25 for i in range(count)], 0.0011, name)
    case("cuts_inside_a_group", cut)

    def edits():
        # A copy from inside a group hides the pictures before the cut behind an edit list.
        source = work / "edit.mp4"
        ffmpeg("-ss", "0.6", "-i", base, "-c", "copy", source)
        theirs = ffmpeg("-i", source, "-fps_mode", "passthrough", "-pix_fmt", "yuv420p10le", "-f", "rawvideo", "-")
        ours = convert(source, "edit.y4m").read_bytes()
        ours = body_of(ours)[1:].replace(b"FRAME\n", b"")
        same(ours, theirs, "pictures after the edit")
    case("edit_list", edits)

    def silent():
        source = with_sound("quiet.mp4", base)
        assert probe(convert(source, "quiet_out.mp4", "-an", "-c:v", "h264"), "a", "stream=codec_name") == []
    case("no_audio", silent)


def raw_rate():
    def check():
        for rate in ["30", "24000/1001", "50"]:
            source = make("rate.hevc", frames=12, rate=rate, noise=0, pix="yuv420p")
            ours = convert(source, "rate.mp4", "-c:v", "h264")
            num, den = (rate.split("/") + ["1"])[:2]
            step = int(den) / int(num)
            close_to(times_of(ours, "v:0"), [i * step for i in range(12)], 0.0011, rate)
    case("raw_stream_rate", check)


def memory():
    def check():
        source = make("long.mp4", size="640x360", frames=500, rate="25", noise=0, pix="yuv420p10le", x265="bframes=3:preset=ultrafast")
        raw = 640 * 360 * 3 // 2 * 500
        out = work / "long_out.mp4"
        code = ("import resource,subprocess,sys;r=subprocess.run(sys.argv[1:]).returncode;"
                "print(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss);sys.exit(r)")
        result = subprocess.run([sys.executable, "-c", code, str(binary), "-i", str(source), "-c:v", "h264", str(out)],
                                capture_output=True, timeout=600)
        assert result.returncode == 0, result.stderr[-300:]
        # macOS counts bytes, Linux counts kibibytes.
        peak = int(result.stdout.split()[-1]) * (1 if sys.platform == "darwin" else 1024)
        print(f"     peak {peak >> 20} MiB for {raw >> 20} MiB of pictures")
        assert peak < raw // 2, f"peak {peak >> 20} MiB"
        assert len(times_of(out, "v:0")) == 500
    case("memory_stays_bounded", check)


def refused(name, path, reason, *options):
    def check():
        for target in ["refused.y4m", "refused.mp4"]:
            result = run("-i", path, *options, work / target, timeout=60)
            assert result.returncode == 1, f"exit {result.returncode}: {result.stderr[-200:]}"
            assert reason in result.stderr.decode(), result.stderr[-300:]
            assert not (work / target).exists(), "left a file"
    case(name, check)


def finishes(name, data, suffix):
    """Damaged input ends with pictures or with an error of the converter, never with a trap."""
    def check():
        path = work / f"{name}{suffix}"
        path.write_bytes(data)
        for target in ["damaged.y4m", "damaged.mp4"]:
            (work / target).unlink(missing_ok=True)
            result = run("-i", path, work / target, timeout=60)
            assert result.returncode in (0, 1), f"exit {result.returncode}: {result.stderr[-300:]}"
            assert result.returncode == 0 or b"bmpeg:" in result.stderr, result.stderr[-300:]
    case(name, check)


def units(data):
    """The NAL units of an Annex B stream without their start codes."""
    parts = data.replace(b"\0\0\0\1", b"\0\0\1").split(b"\0\0\1")
    return [p for p in parts if p]


def hostile():
    for pix, what in [("yuv420p12le", "12bit"), ("yuv422p10le", "422"), ("yuv444p", "444")]:
        refused(f"refuse_{what}", make(f"{what}.hevc", frames=2, pix=pix), "HEVC")
    good = make("good.hevc", frames=10, x265="slices=3:wpp=1:pools=2:ctu=32:bframes=2", size="320x240").read_bytes()
    movie = work / "good.mp4"
    ffmpeg("-i", work / "good.hevc", "-c", "copy", movie)
    movie = movie.read_bytes()
    for i in range(8):
        at = len(good) * (i + 1) // 9
        finishes(f"damaged_bytes_{i}", good[:at] + bytes(b ^ 0x5A for b in good[at:at + 9]) + good[at + 9:], ".hevc")
        finishes(f"damaged_cut_{i}", good[:at], ".hevc")
        at = len(movie) * (i + 1) // 9
        finishes(f"damaged_movie_{i}", movie[:at] + bytes(b ^ 0x5A for b in movie[at:at + 9]) + movie[at + 9:], ".mp4")
    # Damage behind the last wanted picture is no failure, however far ahead the decoder ran.
    pictures = units(make("ahead.hevc", frames=12, size="320x240", x265="bframes=0:keyint=1", pix="yuv420p").read_bytes())
    slices = [i for i, u in enumerate(pictures) if u[0] >> 1 < 32]
    ahead = work / "ahead_damaged.hevc"
    ahead.write_bytes(b"".join(b"\0\0\0\1" + (u[:4] if i == slices[6] else u) for i, u in enumerate(pictures)))

    def stops_before_damage():
        assert run("-i", ahead, work / "ahead_all.mp4").returncode != 0, "the damage was not noticed"
        for _ in range(20):
            clip = convert(ahead, "ahead.mp4", "-t", "0.16")
            assert len(times_of(clip, "v:0")) == 4, "wrong number of pictures"

    case("damaged_behind_the_end", stops_before_damage)
    # Parameter sets of another picture between two slices of one picture.
    other = units(make("other.hevc", frames=1, size="640x480", x265="ctu=16", pix="yuv420p").read_bytes())
    sets = [u for u in other if u[0] >> 1 in (33, 34)]
    mixed = units(good)
    slices = [i for i, u in enumerate(mixed) if u[0] >> 1 < 32]
    mixed[slices[1]:slices[1]] = sets
    finishes("damaged_sets_inside_a_picture", b"".join(b"\0\0\0\1" + u for u in mixed), ".hevc")
    # A change of depth in the middle of the stream.
    first = make("first.hevc", frames=3, size="320x240", pix="yuv420p").read_bytes()
    path = work / "depths.hevc"
    path.write_bytes(first + good)
    refused("refuse_depth_change", path, "the bit depth changes inside the stream")
    # The configuration record of an MP4 file, byte by byte.
    at = movie.index(b"hvcC")
    for i in [4, 21, 25, 26, 27, 28, 40]:
        data = bytearray(movie)
        data[at + i] ^= 0xFF
        finishes(f"damaged_config_{i}", bytes(data), ".mp4")


tools()
containers()
timing()
raw_rate()
memory()
hostile()
print(f"{passed} passed, {len(failures)} failed")
if failures:
    print("failed:", ", ".join(failures))
    sys.exit(1)
if not passed:
    print("no case has a name with any of:", ", ".join(only))
    sys.exit(1)
