"""Check HEVC and AV1 encoding through the installed CLI, using silent synthetic clips.

Usage: python3 tests/encode_next.py /absolute/path/to/bmpeg

FFmpeg builds the Y4M sources and acts as the independent decoder. bmpeg runs with an empty PATH, so
it cannot call FFmpeg. Every case runs even if an earlier one fails, and any failure exits with 1.
"""
import json
import math
import os
import struct
import subprocess
import sys
import tempfile
import traceback
from fractions import Fraction
from pathlib import Path

if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
    sys.exit("usage: encode_next.py /absolute/path/to/bmpeg")
BINARY = Path(sys.argv[1])
if not BINARY.is_file() or not os.access(BINARY, os.X_OK):
    sys.exit(f"not an executable: {BINARY}")

# WebM rounds times to milliseconds.
TIME_SLACK = .0011
# Low floors that catch damaged, shifted or swapped planes. They do not rank encoder quality.
MIN_LUMA_PSNR = 25.0
MIN_CHROMA_PSNR = 22.0

# Name: width, height, rate, frames. The cropped size is not a multiple of 8. The fractional clips
# are long enough for a rate rounded to a whole number to drift past TIME_SLACK.
CLIPS = {
    "even": (160, 96, "25", 24),
    "cropped": (318, 174, "30000/1001", 48),
    "film": (160, 96, "24000/1001", 96),
    "ntsc": (160, 96, "30000/1001", 96),
    "fast": (160, 96, "60000/1001", 96),
}
FRACTIONAL = ("film", "ntsc", "fast")


def tool(*args):
    result = subprocess.run([str(a) for a in args], stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=120)
    if result.returncode:
        raise RuntimeError(f"{' '.join(map(str, args))}\n"
                           f"{result.stderr.decode(errors='replace')[-2000:]}")
    return result.stdout


def ffmpeg(*args):
    return tool("ffmpeg", "-nostdin", "-v", "error", "-xerror", *args)


def bmpeg(work, *args):
    return subprocess.run([str(BINARY), *map(str, args)], cwd=work, stdin=subprocess.DEVNULL,
                          env={**os.environ, "PATH": "/nonexistent"},
                          capture_output=True, timeout=180)


def encode(work, clip, codec, name, *options):
    target = work / name
    assert not target.exists(), f"test bug: {target} already exists"
    result = bmpeg(work, "-i", f"{clip}.y4m", "-c:v", codec, *options, name)
    assert result.returncode == 0, (
        f"bmpeg exited {result.returncode}: {result.stderr.decode(errors='replace')[-1000:]}")
    assert target.is_file() and target.stat().st_size, f"bmpeg wrote no {name}"
    return target


# Checks

def split(data, clip):
    width, height, _, count = CLIPS[clip]
    size = width * height * 3 // 2
    assert len(data) == size * count, f"{len(data)} bytes decoded, expected {size * count}"
    return [data[i:i + size] for i in range(0, len(data), size)]


def pixels(path, clip):
    return split(ffmpeg("-i", path, "-map", "0:v:0", "-fps_mode", "passthrough",
                        "-pix_fmt", "yuv420p", "-f", "rawvideo", "-"), clip)


def check_stream(path, codec, clip):
    """Check what ffprobe reports, and return the packets."""
    width, height, _, count = CLIPS[clip]
    info = json.loads(tool(
        "ffprobe", "-v", "error", "-count_frames", "-of", "json", "-show_entries",
        "format=format_name:stream=codec_type,codec_name,width,height,pix_fmt,nb_read_frames:"
        "packet=pts_time,flags", path))
    assert len(info["streams"]) == 1, f"expected one stream, got {info['streams']}"
    stream, packets = info["streams"][0], info["packets"]
    actual = (stream["codec_type"], stream["codec_name"], stream["width"], stream["height"],
              stream["pix_fmt"], int(stream["nb_read_frames"]))
    expected = ("video", codec, width, height, "yuv420p", count)
    assert actual == expected, f"ffprobe: {actual} != {expected}"
    kind = path.suffix[1:]
    assert kind in info["format"]["format_name"].split(","), f"container is {info['format']}"
    assert len(packets) == count, f"{len(packets)} packets, expected {count}"
    keys = ["K" in p["flags"] for p in packets]
    assert keys[0], "first packet is not a keyframe"
    assert not all(keys), "every packet is a keyframe, so nothing is predicted"
    if kind == "webm":
        # ffprobe reports Matroska and WebM alike. The EBML DocType tells them apart.
        assert b"\x42\x82\x84webm" in path.read_bytes()[:128], "DocType is not webm"
    return packets


def check_times(times, clip, label):
    _, _, rate, count = CLIPS[clip]
    assert len(times) == count, f"{label}: {len(times)} timestamps, expected {count}"
    for i, time in enumerate(times):
        ideal = float(i / Fraction(rate))
        assert abs(time - ideal) <= TIME_SLACK, f"{label}: frame {i} is at {time}, not {ideal:.6f}"


def ivf_times(path, clip):
    """Read the IVF file directly, so its header and clock are checked without FFmpeg."""
    width, height, _, _ = CLIPS[clip]
    data = path.read_bytes()
    assert len(data) >= 32, "truncated IVF header"
    header = struct.unpack_from("<4sHH4sHH", data)
    assert header == (b"DKIF", 0, 32, b"AV01", width, height), f"bad IVF header {header}"
    rate, scale = struct.unpack_from("<II", data, 16)
    assert rate and scale, f"bad IVF time base {rate}/{scale}"
    times, offset = [], 32
    while offset < len(data):
        assert offset + 12 <= len(data), "truncated IVF frame header"
        size, pts = struct.unpack_from("<IQ", data, offset)
        offset += 12 + size
        assert size and offset <= len(data), "empty or truncated IVF frame"
        times.append(pts * scale / rate)
    return times


def error(a, b):
    return sum((x - y) ** 2 for x, y in zip(a, b)) / len(a)


def check_quality(actual, source, clip):
    """Each frame must resemble its own source frame in every plane, more than a neighbour."""
    luma = CLIPS[clip][0] * CLIPS[clip][1]
    planes = [("Y", slice(0, luma), MIN_LUMA_PSNR),
              ("U", slice(luma, luma * 5 // 4), MIN_CHROMA_PSNR),
              ("V", slice(luma * 5 // 4, None), MIN_CHROMA_PSNR)]
    worst = math.inf
    for i, frame in enumerate(actual):
        for name, plane, floor in planes:
            mse = error(frame[plane], source[i][plane])
            psnr = 10 * math.log10(255 ** 2 / mse) if mse else math.inf
            assert psnr >= floor, f"frame {i} plane {name} is {psnr:.1f} dB, below {floor}"
            worst = min(worst, psnr)
        own = error(frame[:luma], source[i][:luma])
        for j in (i - 1, i + 1):
            if 0 <= j < len(source):
                assert own < error(frame[:luma], source[j][:luma]), f"frame {i} looks like {j}"
    return f"worst plane {worst:.1f} dB"


# Fixtures

def fixtures(work):
    sources = {}
    for clip, (width, height, rate, count) in CLIPS.items():
        path = work / f"{clip}.y4m"
        ffmpeg("-f", "lavfi", "-i", f"testsrc2=size={width}x{height}:rate={rate},format=yuv420p",
               "-frames:v", count, path)
        header = path.read_bytes().split(b"\n", 1)[0].decode("ascii").split(" ")
        fps = str(Fraction(rate).numerator) + ":" + str(Fraction(rate).denominator)
        assert {f"W{width}", f"H{height}", f"F{fps}"} <= set(header), f"{clip}: header {header}"
        sources[clip] = pixels(path, clip)
        assert len(set(sources[clip])) == count, f"{clip}: source frames must all differ"
    for clip in FRACTIONAL:
        rate, last = Fraction(CLIPS[clip][2]), CLIPS[clip][3] - 1
        assert last / rate - Fraction(last, round(rate)) > TIME_SLACK, f"{clip}: clip is too short"
    ffmpeg("-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono", "-t", "1", "-c:a", "pcm_s16le",
           work / "tone.wav")
    (work / "truncated.y4m").write_bytes((work / "even.y4m").read_bytes()[:-1])
    return sources


# Cases

def hevc(work, sources, clip):
    path = encode(work, clip, "hevc", f"{clip}.hevc", "-b:v", "500k")
    # A raw HEVC stream has no container clock, so there are no timestamps to check.
    check_stream(path, "hevc", clip)
    data = path.read_bytes()
    assert data.startswith((b"\0\0\1", b"\0\0\0\1")), "not an Annex B stream"
    return check_quality(pixels(path, clip), sources[clip], clip)


def av1(work, sources, clip, suffix, *options):
    label = "-".join(o.strip("-").replace(":", "") for o in options) or "default"
    path = encode(work, clip, "av1", f"{clip}-{label}{suffix}", *options)
    packets = check_stream(path, "av1", clip)
    check_times([float(p["pts_time"]) for p in packets], clip, "ffprobe")
    if suffix == ".ivf":
        check_times(ivf_times(path, clip), clip, "IVF")
    return check_quality(pixels(path, clip), sources[clip], clip)


def bitrate(work, sources, codec, suffix):
    """The target must change the output size. Short clips allow only a loose upper bound."""
    clip = "cropped"
    _, _, rate, count = CLIPS[clip]
    sizes = {}
    for target in (100, 500):
        path = encode(work, clip, codec, f"rate-{codec}-{target}{suffix}", "-b:v", f"{target}k")
        check_stream(path, codec, clip)
        pixels(path, clip)
        sizes[target] = path.stat().st_size * 8 / float(count / Fraction(rate)) / 1000
    assert sizes[100] < sizes[500], f"-b:v has no effect: {sizes}"
    assert sizes[500] <= 1000, f"500k target produced {sizes[500]:.0f}k"
    return ", ".join(f"{target}k gave {actual:.0f}k" for target, actual in sizes.items())


def rejects(work, sources, target, *args):
    path = work / target
    assert not path.exists(), f"test bug: {path} already exists"
    result = bmpeg(work, *args, target)
    message = result.stderr.decode(errors="replace").strip()
    assert not path.exists(), f"left {target} behind, exit {result.returncode}"
    assert result.returncode == 1, f"exited {result.returncode}: {message[-500:]}"
    assert message.startswith("bmpeg: "), f"no bmpeg error message: {message[-500:]!r}"
    return message.splitlines()[0]


def keeps_existing(work, sources, codec, suffix):
    path = work / f"existing-{codec}{suffix}"
    path.write_bytes(b"keep me")
    result = bmpeg(work, "-i", "even.y4m", "-c:v", codec, "-b:v", "500k", path.name)
    assert result.returncode == 1, f"exited {result.returncode}"
    assert path.read_bytes() == b"keep me", "overwrote an existing file"
    return "existing file is unchanged"


def negatives():
    y4m = ("-i", "even.y4m")
    to_hevc = (*y4m, "-c:v", "hevc", "-b:v", "500k")
    to_av1 = (*y4m, "-c:v", "av1")
    return [
        ("HEVC into IVF", "bad.ivf", to_hevc),
        ("HEVC into WebM", "bad.webm", to_hevc),
        ("HEVC into Y4M", "bad.y4m", to_hevc),
        ("AV1 into .hevc", "bad.hevc", to_av1),
        ("AV1 into Y4M", "bad.y4m", to_av1),
        ("VP9 into .hevc", "bad.hevc", (*y4m, "-c:v", "libvpx-vp9")),
        ("H.264 into .hevc", "bad.hevc", (*y4m, "-c:v", "h264")),
        ("H.264 into IVF", "bad.ivf", (*y4m, "-c:v", "h264")),
        ("copy Y4M into .hevc", "bad.hevc", (*y4m, "-c:v", "copy")),
        ("unknown codec", "bad.ivf", (*y4m, "-c:v", "av2")),
        ("HEVC with -qp", "bad.hevc", (*to_hevc, "-qp", "23")),
        ("AV1 with -qp", "bad.ivf", (*to_av1, "-qp", "23")),
        ("HEVC with zero bitrate", "bad.hevc", (*y4m, "-c:v", "hevc", "-b:v", "0")),
        ("AV1 with malformed bitrate", "bad.ivf", (*to_av1, "-b:v", "fast")),
        ("HEVC with repeated bitrate", "bad.hevc", (*to_hevc, "-b:v", "600k")),
        ("AV1 with repeated codec", "bad.ivf", (*to_av1, "-c:v", "av1")),
        ("HEVC with hardware decoding", "bad.hevc", (*to_hevc, "-hwaccel", "videotoolbox")),
        ("HEVC with -vn", "bad.hevc", (*to_hevc, "-vn")),
        ("AV1 with -vn", "bad.ivf", (*to_av1, "-vn")),
        ("HEVC with audio codec", "bad.hevc", (*to_hevc, "-c:a", "aac")),
        ("AV1 IVF with audio input", "bad.ivf", (*y4m, "-i", "tone.wav", "-c:v", "av1")),
        ("HEVC with audio input", "bad.hevc",
         (*y4m, "-i", "tone.wav", "-c:v", "hevc", "-b:v", "500k")),
        ("HEVC from truncated Y4M", "bad.hevc",
         ("-i", "truncated.y4m", "-c:v", "hevc", "-b:v", "500k")),
        ("AV1 from truncated Y4M", "bad.ivf", ("-i", "truncated.y4m", "-c:v", "av1")),
    ]


def main(work):
    sources = fixtures(work)
    cases = []
    for clip in ("even", "cropped"):
        cases.append((f"HEVC encode {clip} at 500k", hevc, (clip,)))
    for clip in CLIPS:
        for suffix in (".ivf", ".webm"):
            cases.append((f"AV1 encode {clip} to {suffix[1:]} at 500k", av1,
                          (clip, suffix, "-b:v", "500k")))
    for suffix in (".ivf", ".webm"):
        cases.append((f"AV1 encode even to {suffix[1:]} without -b:v", av1, ("even", suffix)))
    cases.append(("HEVC bitrate", bitrate, ("hevc", ".hevc")))
    cases.append(("AV1 bitrate", bitrate, ("av1", ".ivf")))
    cases.append(("HEVC keeps existing output", keeps_existing, ("hevc", ".hevc")))
    cases.append(("AV1 keeps existing output", keeps_existing, ("av1", ".ivf")))
    for name, target, args in negatives():
        cases.append((f"reject {name}", rejects, (target, *args)))

    failures = 0
    for name, case, args in cases:
        try:
            print(f"PASS {name}: {case(work, sources, *args)}", flush=True)
        except AssertionError as problem:
            failures += 1
            print(f"FAIL {name}: {problem}", flush=True)
        except Exception:
            failures += 1
            print(f"FAIL {name}:\n{traceback.format_exc()}", flush=True)
        finally:
            # One leaked file must not fail the next rejection case too.
            for leftover in work.glob("bad.*"):
                leftover.unlink()
    print(f"{len(cases) - failures} of {len(cases)} cases passed")
    return int(failures > 0)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        status = main(Path(directory))
    sys.exit(status)
