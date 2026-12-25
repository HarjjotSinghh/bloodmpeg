"""Check the pure Blood HEVC encoder through the installed CLI, and compare its files with FFmpeg.

Usage: python3 tests/hevc_encode.py /absolute/path/to/bmpeg [filter ...]

FFmpeg makes the sources and decodes the results. bmpeg runs with an empty PATH, so it cannot call
FFmpeg or any other program. Every stream has to decode to the same bytes in FFmpeg and in bmpeg,
without one warning, and to look like its source. Times, durations, key flags and sample entries are
compared with files that FFmpeg makes with libx265 from the same input. Options and input that the
encoder does not support must be refused and leave no output. A filter keeps the cases whose name
contains it.
"""
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import traceback
from fractions import Fraction
from pathlib import Path

X265 = "pools=none:log-level=error:frame-threads=1"
PRESETS = ("ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow", "placebo")


def command(*args):
    return subprocess.check_output([str(a) for a in args], stdin=subprocess.DEVNULL, timeout=300)


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-y", "-v", "error", "-xerror", *args)


def bmpeg(*args, reject=False):
    """Run the tool with no PATH at all. A refusal must exit with 1 and a message, not crash."""
    env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
    result = subprocess.run([binary, *map(str, args)], env={**env, "PATH": "/nonexistent"},
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=600)
    if reject:
        assert result.returncode == 1, (args, result.returncode, result.stderr[-500:])
        assert b"bmpeg:" in result.stderr, (args, result.stderr[-500:])
    else:
        assert result.returncode == 0, (args, result.returncode, result.stderr[-500:])
    return result.stderr


# ---------------------------------------------------------------- reading files

def probe(path, stream="v:0"):
    info = json.loads(command("ffprobe", "-v", "error", "-of", "json", "-select_streams", stream,
                              "-show_streams", "-show_packets", path))
    base = Fraction(info["streams"][0]["time_base"])
    # The packets of a bare stream have no times, and some of a Matroska file no decode time.
    packets = [{**{k: int(p[k]) * base for k in ("pts", "dts", "duration") if k in p}, "key": "K" in p["flags"]}
               for p in info["packets"]]
    return info["streams"][0], packets


def pictures(path):
    """The pictures as FFmpeg decodes them. Any warning of the decoder fails the case."""
    result = subprocess.run(["ffmpeg", "-nostdin", "-v", "warning", "-xerror", "-err_detect", "explode", "-i", str(path),
                             "-map", "0:v:0", "-fps_mode", "passthrough", "-pix_fmt", "yuv420p", "-f", "rawvideo", "-"],
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=300)
    assert result.returncode == 0, result.stderr[-1000:]
    noise = [line for line in result.stderr.decode().splitlines() if "[hevc" in line]
    assert not noise, noise[:5]
    return result.stdout


def own_pictures(work, path):
    """The pictures as the decoder in bmpeg sees them."""
    out = work / "own.y4m"
    out.unlink(missing_ok=True)
    bmpeg("-i", path, out)
    data = ffmpeg("-i", out, "-fps_mode", "passthrough", "-pix_fmt", "yuv420p", "-f", "rawvideo", "-")
    out.unlink()
    return data


def psnr(a, b):
    assert len(a) == len(b), ("sizes differ", len(a), len(b))
    wrong = 0
    for x, y in zip(a[::7], b[::7]):
        wrong += (x - y) * (x - y)
    return 99.0 if wrong == 0 else 10 * math.log10(255 * 255 * len(a[::7]) / wrong)


def nal_kinds(path):
    data = Path(path).read_bytes()
    return [(data[m.end()] >> 1) & 63 for m in re.finditer(b"\0\0\x01", data)]


# ---------------------------------------------------------------- sources

class Source:
    """A Y4M file with its raw pictures."""

    def __init__(self, work, name, size, frames, rate="25", graph="testsrc2", filters="null"):
        self.path = work / f"{name}.y4m"
        self.rate = Fraction(rate)
        self.frames = frames
        self.size = size
        ffmpeg("-f", "lavfi", "-i", f"{graph}=size={size}:rate={rate}", "-frames:v", frames, "-vf", filters,
               "-pix_fmt", "yuv420p", self.path)
        self.raw = ffmpeg("-i", self.path, "-f", "rawvideo", "-")


def check(work, source, name, *options, floor=30.0):
    """Encode, decode with both decoders, and compare with the source. Returns the path."""
    out = work / name
    out.unlink(missing_ok=True)
    bmpeg("-i", source.path, "-c:v", "libx265", *options, out)
    seen = pictures(out)
    assert seen == own_pictures(work, out), "FFmpeg and bmpeg decode the file differently"
    quality = psnr(seen, source.raw)
    assert quality >= floor, f"PSNR {quality:.2f} below {floor}"
    return out


# ---------------------------------------------------------------- cases

def sizes(work):
    """Every even size works, and the window cuts the padding off again."""
    for size in ("16x16", "18x16", "34x50", "62x66", "64x64", "130x98", "318x174", "322x130"):
        source = Source(work, f"size_{size}", size, 9)
        out = check(work, source, f"size_{size}.hevc", "-crf", "20")
        stream, _ = probe(out)
        assert f"{stream['width']}x{stream['height']}" == size, (stream["width"], stream["height"])
        assert stream["profile"] == "Main" and stream["pix_fmt"] == "yuv420p", stream


def presets(work, source):
    for name in PRESETS:
        check(work, source, f"preset_{name}.hevc", "-preset", name)


def quantizers(work, source):
    """More quantization means fewer bytes, from the finest to the coarsest."""
    last = None
    for qp in (0, 1, 12, 22, 32, 42, 51):
        size = check(work, source, f"qp_{qp}.hevc", "-qp", qp, floor=15.0 if qp > 40 else 25.0).stat().st_size
        assert last is None or size < last, (qp, size, last)
        last = size
    last = None
    for crf in ("0", "18", "23.5", "28", "40", "51"):
        size = check(work, source, f"crf_{crf}.hevc", "-crf", crf, floor=15.0 if float(crf) > 30 else 25.0).stat().st_size
        assert last is None or size < last, (crf, size, last)
        last = size


def noise(work):
    """Pictures of noise, flat pictures and hard scene cuts."""
    for name, filters in (("noise", "noise=alls=100:allf=t"), ("flat", "drawbox=t=fill:color=gray"),
                          ("cuts", "hue=h='90*floor(n/7)':b='floor(n/7)-1'")):
        source = Source(work, name, "160x96", 24, filters=filters)
        for qp in (4, 30):
            check(work, source, f"{name}_{qp}.hevc", "-qp", qp, floor=12.0)


def key_pictures(work, source):
    for gop in (1, 5, 12):
        out = check(work, source, f"gop_{gop}.mp4", "-g", gop)
        keys = [i for i, p in enumerate(probe(out)[1]) if p["key"]]
        assert keys == list(range(0, source.frames, gop)), (gop, keys)
    out = check(work, source, "gop_default.mp4")
    assert [p["key"] for p in probe(out)[1]].count(True) == 1, "more than one key picture"
    for row in (0, 1, 4, 16):
        out = check(work, source, f"row_{row}.mp4", "-bf", row)
        ordered = [p["pts"] for p in probe(out)[1]]
        assert (ordered == sorted(ordered)) == (row == 0), f"-bf {row} orders pictures the wrong way"


def bit_rate(work):
    source = Source(work, "rate", "320x180", 150, filters="noise=alls=8:allf=t")
    for rate in (200, 600):
        out = check(work, source, f"rate_{rate}.hevc", "-b:v", f"{rate}k", floor=20.0)
        got = out.stat().st_size * 8 / (source.frames / float(source.rate)) / 1000
        assert 0.85 * rate <= got <= 1.15 * rate, (rate, got)


def least_fill(path, peak, size, rate):
    """What is left at worst in the buffer of a decoder that starts at nine tenths, in bits."""
    fill = least = 0.9 * size
    for p in json.loads(command("ffprobe", "-v", "error", "-of", "json", "-show_packets", path))["packets"]:
        least = min(least, fill - int(p["size"]) * 8)
        fill = min(fill - int(p["size"]) * 8 + peak / float(rate), size)
    return least


def buffer_limits(work):
    """-maxrate and -bufsize hold for every picture, across scene cuts and noise."""
    source = Source(work, "limits", "320x180", 120, filters="noise=alls=20:allf=t:enable='gt(n,50)',hue=h='90*floor(n/40)'")
    for name, options, peak, size in (
            ("factor", ("-crf", "16", "-maxrate", "600k", "-bufsize", "600k"), 600e3, 600e3),
            ("small", ("-crf", "20", "-maxrate", "400k", "-bufsize", "100k", "-preset", "ultrafast"), 400e3, 100e3),
            ("average", ("-b:v", "400k", "-maxrate", "600k", "-bufsize", "400k"), 600e3, 400e3),
            ("constant", ("-b:v", "500k", "-bufsize", "250k", "-preset", "fast"), 500e3, 250e3)):
        out = check(work, source, f"limits_{name}.hevc", *options, floor=15.0)
        least = least_fill(out, peak, size, source.rate)
        assert least >= 0, (name, least)
        got = out.stat().st_size * 8 / (source.frames / float(source.rate))
        assert got >= 0.5 * peak, f"{name} uses only {got:.0f} of {peak:.0f} bits per second"
    # A limit that is never reached changes nothing.
    free = check(work, source, "limits_none.hevc", "-crf", "30", floor=15.0).read_bytes()
    wide = check(work, source, "limits_wide.hevc", "-crf", "30", "-maxrate", "12M", "-bufsize", "12M", "-level", "5", floor=15.0).read_bytes()
    assert abs(len(free) - len(wide)) < 16, (len(free), len(wide))


def two_passes(work):
    """The second pass meets the rate with an even quality, and refuses a log that is not its own."""
    source = Source(work, "passes", "320x180", 150, filters="noise=alls=20:allf=t:enable='gt(n,50)',hue=h='90*floor(n/40)'")
    log = work / "passes"
    first = check(work, source, "pass_1.hevc", "-b:v", "500k", "-pass", "1", "-passlogfile", log, floor=15.0)
    assert Path(f"{log}-0.log").exists(), "no log"
    second = check(work, source, "pass_2.hevc", "-b:v", "500k", "-pass", "2", "-passlogfile", log, floor=15.0)
    rates = [p.stat().st_size * 8 / (source.frames / float(source.rate)) / 1000 for p in (first, second)]
    assert 0.95 * 500 <= rates[1] <= 1.05 * 500, rates
    held = check(work, source, "pass_2_held.hevc", "-b:v", "500k", "-maxrate", "800k", "-bufsize", "800k",
                 "-pass", "2", "-passlogfile", log, floor=15.0)
    assert least_fill(held, 800e3, 800e3, source.rate) >= 0
    other = Source(work, "passes_other", "160x96", 5)
    longer = Source(work, "passes_longer", "320x180", 151)
    options = ("-c:v", "libx265", "-b:v", "500k", "-pass", "2")
    broken = work / "broken"
    Path(f"{broken}-0.log").write_text("no log\n")
    for path, prefix in ((other.path, log), (longer.path, log), (source.path, broken), (source.path, work / "missing")):
        out = work / "pass_refused.mp4"
        bmpeg("-i", path, *options, "-passlogfile", prefix, out, reject=True)
        assert not out.exists(), "an output exists"


def levels_and_tunes(work, source):
    for name, value in (("3", 90), ("4.1", 123), ("51", 153), ("6.2", 186)):
        assert probe(check(work, source, "level.mp4", "-level", name))[0]["level"] == value, name
    quality = {}
    for tune in ("", "psnr", "ssim", "zerolatency"):
        out = check(work, source, "tune.mp4", *(("-tune", tune) if tune else ()))
        quality[tune] = out.read_bytes()
        times = [p["pts"] for p in probe(out)[1]]
        assert tune != "zerolatency" or times == sorted(times), "B pictures without latency"
    assert quality[""] == quality["ssim"] != quality["psnr"], "the tunes have the wrong effect"


def same_times(work, source, suffix, *options, slack=Fraction(0)):
    """Display times, durations and the entry are those of FFmpeg with libx265."""
    out = check(work, source, f"times{suffix}", *options)
    ref = work / f"times.ref{suffix}"
    ffmpeg("-i", source.path, "-c:v", "libx265", "-x265-params", X265, *options, ref)
    (mine, a), (theirs, b) = probe(out), probe(ref)
    for key in ("codec_tag_string", "codec_name", "profile", "pix_fmt", "width", "height", "r_frame_rate", "avg_frame_rate", "time_base"):
        # bmpeg writes no registration descriptor for HEVC into MPEG-TS, where the stream type tells it.
        if (suffix, key) == (".ts", "codec_tag_string"):
            continue
        # mkv_from_hevc finds the frame duration in times of whole milliseconds, so it says 17 ms at 60 a second.
        if suffix == ".mkv" and (1000 / source.rate).denominator != 1 and key.endswith("_frame_rate"):
            continue
        assert mine.get(key) == theirs.get(key), (key, mine.get(key), theirs.get(key))
    left, right = sorted(p["pts"] for p in a), sorted(p["pts"] for p in b)
    assert len(left) == len(right) == source.frames, (len(left), len(right))
    start = left[0] - right[0]
    assert suffix == ".ts" or start == 0, ("the start differs", start)
    assert all(abs(x - start - y) <= slack for x, y in zip(left, right)), ("times differ", left[:4], right[:4])
    assert all(abs(x["duration"] - y["duration"]) <= slack for x, y in zip(a, b)), "durations differ"
    # FFprobe cannot tell the first decode times of a Matroska file, which stores none.
    decoded = [p["dts"] for p in a if "dts" in p]
    assert suffix == ".mkv" or len(decoded) == len(a), "decode times are missing"
    assert decoded == sorted(set(decoded)), "decode times do not grow"
    assert all(p["dts"] <= p["pts"] for p in a if "dts" in p), "a picture shows before it is decoded"
    assert a[0]["key"] and b[0]["key"], "the first packet is no key picture"
    return out


def containers(work, sources):
    for name, source in sources.items():
        same_times(work, source, ".mp4")
        same_times(work, source, ".mov")
        same_times(work, source, ".mkv", slack=Fraction(1, 1000))
        same_times(work, source, ".ts", slack=Fraction(1, 90000))
        for tag in ("hvc1", "hev1"):
            out = same_times(work, source, ".mp4", "-tag:v", tag)
            assert probe(out)[0]["codec_tag_string"] == tag, tag


def sound(work, source):
    """AAC sound beside the video in every container, with the times of the sound alone."""
    tone = work / "tone.wav"
    ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", "1.2", tone)
    for suffix in (".mp4", ".mov", ".mkv", ".ts"):
        out = work / f"sound{suffix}"
        bmpeg("-i", source.path, "-i", tone, "-c:v", "hevc", "-c:a", "aac", out)
        assert pictures(out) == own_pictures(work, out), "decoders differ"
        stream, packets = probe(out, "a:0")
        assert stream["codec_name"] == "aac" and stream["sample_rate"] == "48000", stream
        assert len(packets) >= 48, len(packets)
        times = [p["pts"] for p in packets]
        assert times == sorted(times), "sound times go back"
        first = min(p["pts"] for p in probe(out)[1])
        assert abs(times[0] - first) < Fraction(1, 20), ("sound and video start apart", times[0], first)


def pipeline(work):
    """Decoding, filters, cuts and rates in front of the encoder work as they do for H.264."""
    clip = work / "clip.mp4"
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30", "-t", "2", "-c:v", "libx264", "-pix_fmt", "yuv420p", clip)
    out, ref = work / "pipeline.mp4", work / "pipeline.ref.mp4"
    # The start is a whole number of output frames: FFmpeg puts other times on the frame grid of the
    # encoder, while bmpeg keeps them, for H.264 as well.
    options = ("-vf", "scale=160:90,fps=15", "-ss", "0.4", "-t", "1")
    bmpeg("-i", clip, *options, "-c:v", "hevc", "-crf", "20", out)
    ffmpeg("-i", clip, *options, "-c:v", "libx265", "-x265-params", X265, "-crf", "20", ref)
    a, b = probe(out), probe(ref)
    assert [a[0][k] for k in ("width", "height")] == [b[0][k] for k in ("width", "height")] == [160, 90]
    times = [sorted(p["pts"] for p in x[1]) for x in (a, b)]
    assert times[0] == times[1], ("times differ", [[str(t) for t in x] for x in times])
    assert psnr(pictures(out), pictures(ref)) > 28, "the pictures are not those of FFmpeg"


def by_name(work, source):
    """A .hevc or .h265 output alone asks for the encoder, and a bare stream starts with its sets."""
    for suffix in ("hevc", "h265"):
        out = work / f"plain.{suffix}"
        bmpeg("-i", source.path, out)
        kinds = nal_kinds(out)
        assert kinds[:3] == [32, 33, 34] and 19 <= kinds[3] <= 21, kinds[:5]
        assert len([k for k in kinds if k < 32]) == source.frames, len(kinds)
        assert pictures(out) == own_pictures(work, out)


def repeatable(work, source):
    """The number of threads and the run do not change the stream."""
    first = check(work, source, "again_1.hevc").read_bytes()
    assert first == check(work, source, "again_2.hevc").read_bytes(), "two runs differ"


def refusals(work, source):
    y4m = source.path
    odd = work / "odd.y4m"
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=64x64:rate=25", "-frames:v", "3", "-pix_fmt", "yuv420p", odd)
    data = odd.read_bytes()
    cut = work / "cut.y4m"
    cut.write_bytes(data[:len(data) - 100])
    small = work / "small.y4m"
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=8x8:rate=25", "-frames:v", "3", "-pix_fmt", "yuv420p", small)
    empty = work / "empty.y4m"
    empty.write_bytes(data[:data.index(b"\n") + 1])
    codec = ("-c:v", "libx265")
    cases = [
        ("too fine", y4m, (*codec, "-crf", "52"), "mp4"), ("no number", y4m, (*codec, "-crf", "x"), "mp4"),
        ("negative", y4m, (*codec, "-qp", "-1"), "mp4"), ("too coarse", y4m, (*codec, "-qp", "52"), "mp4"),
        ("two ways", y4m, (*codec, "-qp", "20", "-crf", "20"), "mp4"),
        ("rate and factor", y4m, (*codec, "-b:v", "1M", "-crf", "20"), "mp4"),
        ("no rate", y4m, (*codec, "-b:v", "0"), "mp4"), ("preset", y4m, (*codec, "-preset", "quick"), "mp4"),
        ("no distance", y4m, (*codec, "-g", "0"), "mp4"), ("long row", y4m, (*codec, "-bf", "17"), "mp4"),
        ("tag", y4m, (*codec, "-tag:v", "avc1"), "mp4"), ("tag in MKV", y4m, (*codec, "-tag:v", "hvc1"), "mkv"),
        ("profile", y4m, (*codec, "-profile:v", "main10"), "mp4"), ("tune", y4m, (*codec, "-tune", "grain"), "mp4"),
        ("x265 parameters", y4m, (*codec, "-x265-params", "ctu=32"), "mp4"),
        ("largest rate", y4m, (*codec, "-maxrate", "1M"), "mp4"), ("two passes", y4m, (*codec, "-pass", "1"), "mp4"),
        ("buffer alone", y4m, (*codec, "-bufsize", "1M"), "mp4"), ("level", y4m, (*codec, "-level", "7"), "mp4"),
        ("low level", y4m, (*codec, "-level", "1"), "mp4"),
        ("tiny buffer", y4m, (*codec, "-maxrate", "1M", "-bufsize", "10k"), "mp4"),
        ("buffer and quantizer", y4m, (*codec, "-qp", "20", "-maxrate", "1M", "-bufsize", "1M"), "mp4"),
        ("repeated option", y4m, (*codec, "-crf", "20", "-crf", "21"), "mp4"),
        ("WebM", y4m, codec, "webm"), ("AVI", y4m, codec, "avi"), ("IVF", y4m, codec, "ivf"),
        ("cut input", cut, codec, "mp4"), ("cut input, bare", cut, codec, "hevc"),
        ("small input", small, codec, "mp4"), ("no pictures", empty, codec, "hevc"),
        ("sound in a bare stream", y4m, (*codec, "-c:a", "aac"), "hevc"),
        ("missing input", work / "missing.y4m", codec, "mp4"),
    ]
    wrong = []
    for name, path, options, suffix in cases:
        out = work / f"refused.{suffix}"
        try:
            bmpeg("-i", path, *options, out, reject=True)
            assert not out.exists(), "an output exists"
        except AssertionError as problem:
            wrong.append((name, problem))
            out.unlink(missing_ok=True)
    assert not wrong, wrong


def tests(work):
    plain = Source(work, "plain", "176x144", 30)
    yield "sizes", lambda: sizes(work)
    yield "presets", lambda: presets(work, plain)
    yield "quantizers", lambda: quantizers(work, plain)
    yield "noise, flat pictures and cuts", lambda: noise(work)
    yield "key pictures and rows of B pictures", lambda: key_pictures(work, plain)
    yield "bit rate", lambda: bit_rate(work)
    yield "buffer limits", lambda: buffer_limits(work)
    yield "two passes", lambda: two_passes(work)
    yield "levels and tunes", lambda: levels_and_tunes(work, plain)
    yield "containers", lambda: containers(work, {
        "25": plain, "ntsc": Source(work, "ntsc", "176x144", 40, "30000/1001"), "60": Source(work, "60", "176x144", 40, "60")})
    yield "sound", lambda: sound(work, plain)
    yield "pipeline", lambda: pipeline(work)
    yield "output by name", lambda: by_name(work, plain)
    yield "same stream again", lambda: repeatable(work, plain)
    yield "refusals", lambda: refusals(work, plain)


def main():
    failures = passed = 0
    with tempfile.TemporaryDirectory() as tmp:
        for name, run in tests(Path(tmp)):
            if only and not any(word in name for word in only):
                continue
            try:
                run()
                passed += 1
                print(f"ok   {name}", flush=True)
            except Exception:
                failures += 1
                print(f"FAIL {name}", flush=True)
                traceback.print_exc()
    print(f"hevc_encode: {passed} passed, {failures} failed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    binary, only = sys.argv[1], sys.argv[2:]
    assert os.path.isabs(binary), "pass the absolute path of the bmpeg binary"
    main()
