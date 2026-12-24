"""Check VP9, AV1 and HEVC through the installed CLI, using silent synthetic clips.

Usage: python3 tests/new_video.py path/to/bmpeg

FFmpeg builds the fixtures and acts as the reference decoder. bmpeg runs with an empty PATH, so it
cannot call FFmpeg. Every case runs even if an earlier one fails, and any failure exits with 1.
"""
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import traceback
from fractions import Fraction
from pathlib import Path

if len(sys.argv) != 2:
    sys.exit("usage: new_video.py BMPEG")
binary = Path(sys.argv[1]).resolve()
if not os.access(binary, os.X_OK):
    sys.exit(f"not an executable: {binary}")

FRAMES = 24
MIN_PSNR = 25.0
# The second size is not a multiple of 8, so decoders must crop their coded picture.
CLIPS = {"even": (160, 96, "25"), "cropped": (318, 174, "30000/1001")}


def command(*args):
    result = subprocess.run([str(a) for a in args], stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=120)
    if result.returncode:
        raise RuntimeError(f"{' '.join(map(str, args))}\n{result.stderr.decode(errors='replace')[-2000:]}")
    return result.stdout


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", "-xerror", *args)


def convert(*args):
    target = Path(args[-1])
    assert not target.exists(), f"test bug: {target} already exists"
    result = subprocess.run([str(binary), *map(str, args)], stdin=subprocess.DEVNULL,
                            env={**os.environ, "PATH": "/nonexistent"},
                            capture_output=True, timeout=180)
    assert result.returncode == 0, (
        f"bmpeg {' '.join(map(str, args))} exited {result.returncode}: "
        f"{result.stderr.decode(errors='replace')[-1000:]}")
    assert target.is_file() and target.stat().st_size, f"bmpeg wrote no {target}"


def pixels(path):
    return ffmpeg("-i", path, "-map", "0:v:0", "-fps_mode", "passthrough",
                  "-pix_fmt", "yuv420p", "-f", "rawvideo", "-")


def inspect(path):
    info = json.loads(command(
        "ffprobe", "-v", "error", "-count_frames", "-show_data_hash", "sha256", "-of", "json",
        "-show_entries", "format=format_name:stream=codec_type,codec_name,width,height,pix_fmt,"
        "nb_read_frames:packet=pts_time,flags,data_hash", path))
    assert len(info["streams"]) == 1, f"{path}: expected one stream, got {info['streams']}"
    return info["streams"][0], info["packets"], info["format"]["format_name"]


def check_stream(path, codec, clip):
    width, height, _ = CLIPS[clip]
    stream, packets, container = inspect(path)
    actual = (stream["codec_type"], stream["codec_name"], stream["width"], stream["height"],
              stream["pix_fmt"], int(stream["nb_read_frames"]))
    expected = ("video", codec, width, height, "yuv420p", FRAMES)
    assert actual == expected, f"{path}: {actual} != {expected}"
    kind = {".webm": "webm", ".ivf": "ivf", ".hevc": "hevc", ".mp4": "mp4"}[Path(path).suffix]
    assert kind in container.split(","), f"{path}: container is {container}"
    if kind == "webm":
        # FFprobe reports Matroska and WebM alike. The EBML DocType tells them apart.
        assert b"\x42\x82\x84webm" in Path(path).read_bytes()[:128], f"{path}: DocType is not webm"
    if kind == "ivf":
        check_ivf(path, codec, width, height, len(packets))
    return packets


def check_ivf(path, codec, width, height, count):
    data = Path(path).read_bytes()
    magic, version, header, fourcc, w, h = struct.unpack_from("<4sHH4sHH", data)
    expected = (b"DKIF", 0, 32, {"vp9": b"VP90", "av1": b"AV01"}[codec], width, height)
    assert (magic, version, header, fourcc, w, h) == expected, f"{path}: bad IVF header"
    offset, found = 32, 0
    while offset < len(data):
        assert offset + 12 <= len(data), f"{path}: truncated IVF frame header"
        offset += 12 + struct.unpack_from("<I", data, offset)[0]
        found += 1
    assert offset == len(data) and found == count, f"{path}: {found} IVF frames, expected {count}"


def check_times(path, packets, clip):
    # WebM rounds to milliseconds, so allow one millisecond either way.
    rate = Fraction(CLIPS[clip][2])
    times = [float(p["pts_time"]) for p in packets]
    assert len(times) == FRAMES, f"{path}: {len(times)} packets"
    for i, time in enumerate(times):
        assert abs(time - times[0] - float(i / rate)) <= .0011, f"{path}: frame {i} is at {time}"
    assert abs(times[0]) <= .0011, f"{path}: starts at {times[0]}"


def read_y4m(path):
    data = Path(path).read_bytes()
    header, _, body = data.partition(b"\n")
    tokens = header.decode("ascii").split(" ")
    assert tokens[0] == "YUV4MPEG2", f"{path}: not Y4M"
    tags = {t[0]: t[1:] for t in tokens[1:] if t}
    assert tags.get("C", "420") in ("420", "420jpeg", "420mpeg2", "420paldv"), f"{path}: {header}"
    width, height = int(tags["W"]), int(tags["H"])
    size = width * height + 2 * ((width + 1) // 2) * ((height + 1) // 2)
    frames, offset = [], 0
    while offset < len(body):
        end = body.index(b"\n", offset)
        assert body[offset:end].split(b" ")[0] == b"FRAME", f"{path}: bad frame marker"
        frames.append(body[end + 1:end + 1 + size])
        assert len(frames[-1]) == size, f"{path}: truncated frame"
        offset = end + 1 + size
    return width, height, Fraction(tags["F"].replace(":", "/")), frames


def split(data, clip):
    width, height, _ = CLIPS[clip]
    size = width * height * 3 // 2
    assert len(data) == size * FRAMES, f"{len(data)} bytes decoded, expected {size * FRAMES}"
    return [data[i:i + size] for i in range(0, len(data), size)]


def same_frames(actual, expected, label):
    assert len(actual) == len(expected), f"{label}: {len(actual)} frames, expected {len(expected)}"
    for i, (a, b) in enumerate(zip(actual, expected)):
        if a != b:
            at = next((n for n, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
            raise AssertionError(f"{label}: frame {i} first differs at byte {at}")


def error(a, b):
    return sum((x - y) ** 2 for x, y in zip(a, b)) / len(a)


def close_frames(actual, source, clip, label):
    """Lossy output must resemble its own source frame in each plane, more than a neighbour."""
    luma = CLIPS[clip][0] * CLIPS[clip][1]
    planes = [slice(0, luma), slice(luma, luma * 5 // 4), slice(luma * 5 // 4, None)]
    worst = math.inf
    for i, frame in enumerate(actual):
        for name, plane in zip("YUV", planes):
            mse = error(frame[plane], source[i][plane])
            psnr = 10 * math.log10(255 ** 2 / mse) if mse else math.inf
            assert psnr >= MIN_PSNR, f"{label}: frame {i} plane {name} is {psnr:.1f} dB"
            worst = min(worst, psnr)
        own = error(frame[:luma], source[i][:luma])
        for j in (i - 1, i + 1):
            if 0 <= j < len(source):
                assert own < error(frame[:luma], source[j][:luma]), f"{label}: frame {i} looks like {j}"
    return worst


# Fixtures

def first_working(label, target, attempts):
    """Run encoders in order of preference. An encoder can be listed but still fail to open."""
    reasons = []
    for name, tool, run in attempts:
        Path(target).unlink(missing_ok=True)
        if not shutil.which(tool):
            reasons.append(f"{name}: {tool} not installed")
            continue
        try:
            run()
            return name
        except (RuntimeError, subprocess.TimeoutExpired) as problem:
            reasons.append(f"{name}: {str(problem).strip().splitlines()[-1]}")
    raise RuntimeError(f"no {label} fixture encoder works\n  " + "\n  ".join(reasons))


def encode(source, target, *options):
    return lambda: ffmpeg("-i", source, "-an", *options, target)


def make_vp9(source, target):
    def vpxenc():
        command("vpxenc", "--codec=vp9", "--ivf", "--end-usage=q", "--cq-level=30",
                "--kf-max-dist=12", "-o", "raw-" + target, source)
        ffmpeg("-i", "raw-" + target, "-c", "copy", target)
    return first_working("VP9", target, [
        ("libvpx-vp9", "ffmpeg", encode(source, target, "-c:v", "libvpx-vp9", "-crf", "30",
                                        "-b:v", "0", "-g", "12", "-threads", "1")),
        ("vpxenc", "vpxenc", vpxenc),
    ])


def make_av1(source, target):
    return first_working("AV1", target, [
        ("libsvtav1", "ffmpeg", encode(source, target, "-c:v", "libsvtav1", "-preset", "10",
                                       "-crf", "35", "-g", "12")),
        ("libaom-av1", "ffmpeg", encode(source, target, "-c:v", "libaom-av1", "-cpu-used", "8",
                                        "-crf", "35", "-b:v", "0", "-g", "12")),
        ("librav1e", "ffmpeg", encode(source, target, "-c:v", "librav1e", "-speed", "10",
                                      "-qp", "100", "-g", "12")),
        ("SvtAv1EncApp", "SvtAv1EncApp", lambda: command(
            "SvtAv1EncApp", "-i", source, "--preset", "10", "--crf", "35", "--keyint", "12",
            "-b", target)),
        ("aomenc", "aomenc", lambda: command(
            "aomenc", "--ivf", "--cpu-used=8", "--end-usage=q", "--cq-level=35",
            "--kf-max-dist=12", "-o", target, source)),
    ])


def make_hevc(source, target):
    # bmpeg does not support HEVC B pictures. Repeated headers put VPS, SPS and PPS at each IRAP.
    params = "bframes=0:repeat-headers=1:keyint=12:min-keyint=12:scenecut=0:open-gop=0"
    flags = ["--bframes", "0", "--repeat-headers", "--keyint", "12", "--min-keyint", "12",
             "--no-scenecut", "--no-open-gop"]
    return first_working("HEVC", target, [
        ("libx265", "ffmpeg", encode(source, target, "-c:v", "libx265", "-preset", "fast",
                                     "-crf", "28", "-x265-params", params + ":log-level=error")),
        ("x265", "x265", lambda: command("x265", "--y4m", "--input", source, "--preset", "fast",
                                         "--crf", "28", *flags, "-o", target)),
        ("hevc_videotoolbox", "ffmpeg", encode(source, target, "-c:v", "hevc_videotoolbox",
                                               "-bf", "0", "-g", "12", "-b:v", "1M")),
    ])


def nal_types(path):
    data, types, at = Path(path).read_bytes(), [], 0
    while (at := data.find(b"\0\0\1", at)) >= 0 and at + 3 < len(data):
        types.append(data[at + 3] >> 1 & 63)
        at += 3
    return types


def fixtures():
    sources, encoders = {}, {}
    for clip, (width, height, rate) in CLIPS.items():
        y4m = f"{clip}.y4m"
        ffmpeg("-f", "lavfi", "-i", f"testsrc2=size={width}x{height}:rate={rate},format=yuv420p",
               "-frames:v", FRAMES, y4m)
        w, h, fps, frames = read_y4m(y4m)
        assert (w, h, fps, len(frames)) == (width, height, Fraction(rate), FRAMES)
        assert len(set(frames)) == FRAMES, "source frames must all differ"
        same_frames(frames, split(pixels(y4m), clip), y4m)
        sources[clip] = frames

        encoders["VP9"] = make_vp9(y4m, f"{clip}-vp9.ivf")
        encoders["AV1"] = make_av1(y4m, f"{clip}-av1.ivf")
        encoders["HEVC"] = make_hevc(y4m, f"{clip}.hevc")
        ffmpeg("-i", f"{clip}-vp9.ivf", "-c", "copy", f"{clip}-vp9.webm")
        ffmpeg("-i", f"{clip}-av1.ivf", "-c", "copy", f"{clip}-av1.webm")
        # Raw HEVC has no container clock, so state the rate when wrapping it.
        ffmpeg("-r", rate, "-i", f"{clip}.hevc", "-c", "copy", "-tag:v", "hvc1", f"{clip}-hevc.mp4")

        for path, codec in [(f"{clip}-vp9.ivf", "vp9"), (f"{clip}-vp9.webm", "vp9"),
                            (f"{clip}-av1.ivf", "av1"), (f"{clip}.hevc", "hevc"),
                            (f"{clip}-hevc.mp4", "hevc")]:
            packets = check_stream(path, codec, clip)
            if not path.endswith(".hevc"):
                check_times(path, packets, clip)
            keys = sum("K" in p["flags"] for p in packets)
            assert 1 <= keys < FRAMES, f"{path}: needs key and inter frames, has {keys} key"
            close_frames(split(pixels(path), clip), frames, clip, path)
        assert pixels(f"{clip}-vp9.ivf") == pixels(f"{clip}-vp9.webm")
        assert pixels(f"{clip}.hevc") == pixels(f"{clip}-hevc.mp4")

        pictures = command("ffprobe", "-v", "error", "-show_entries", "frame=pict_type",
                           "-of", "csv=p=0", f"{clip}.hevc").decode().split()
        kinds = {p.strip(",") for p in pictures}
        assert kinds == {"I", "P"}, f"HEVC fixture has {kinds} pictures"
        types = nal_types(f"{clip}.hevc")
        irap = sum(16 <= t <= 23 for t in types)
        assert irap >= 2, "HEVC fixture needs a second random access point"
        for header in (32, 33, 34):
            assert types.count(header) >= irap, f"HEVC NAL type {header} is not repeated"
    print("fixtures: " + ", ".join(f"{k} from {v}" for k, v in encoders.items()), flush=True)
    return sources


# Cases

def encode_vp9(sources, clip, suffix):
    target = f"out-{clip}-encoded{suffix}"
    convert("-i", f"{clip}.y4m", "-c:v", "libvpx-vp9", target)
    check_times(target, check_stream(target, "vp9", clip), clip)
    worst = close_frames(split(pixels(target), clip), sources[clip], clip, target)
    return f"worst plane {worst:.1f} dB"


def copy_vp9(sources, clip, before, after):
    source, target = f"{clip}-vp9{before}", f"out-{clip}-copied{after}"
    convert("-i", source, "-c", "copy", target)
    old, new = inspect(source)[1], check_stream(target, "vp9", clip)
    assert [p["data_hash"] for p in old] == [p["data_hash"] for p in new], "packet data changed"
    assert ["K" in p["flags"] for p in old] == ["K" in p["flags"] for p in new], "key flags changed"
    check_times(target, new, clip)
    same_frames(split(pixels(target), clip), split(pixels(source), clip), target)
    return "packets, times and pixels match"


def decode(sources, clip, source):
    target = "out-" + source.replace(".", "-") + ".y4m"
    convert("-i", source, target)
    width, height, rate, frames = read_y4m(target)
    assert (width, height) == CLIPS[clip][:2], f"{target}: {width}x{height}"
    same_frames(frames, split(pixels(source), clip), target)
    # A raw HEVC stream need not carry a rate.
    if not source.endswith(".hevc"):
        expected = Fraction(CLIPS[clip][2])
        assert abs(rate / expected - 1) < Fraction(1, 1000), f"{target}: rate {rate}, not {expected}"
    return "every plane matches"


def copy_checks(sources):
    ffmpeg("-i", "even-vp9.ivf", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono:d=0.96",
           "-c:v", "copy", "-c:a", "libopus", "with-audio.webm")
    Path("damaged.ivf").write_bytes(Path("even-vp9.ivf").read_bytes()[:-1])
    for name in ("damaged.ivf", "with-audio.webm"):
        result = subprocess.run([binary, "-i", name, "-c", "copy", "bad.ivf"], capture_output=True,
                                env={**os.environ, "PATH": "/nonexistent"}, timeout=45)
        assert result.returncode == 1 and not Path("bad.ivf").exists(), (name, result.stderr)
    convert("-i", "with-audio.webm", "-an", "-c", "copy", "only-video.ivf")
    assert pixels("only-video.ivf") == pixels("even-vp9.ivf")
    return "explicit audio removal and truncated input checks"


def main():
    sources = fixtures()
    cases = [("WebM and IVF copy safeguards", copy_checks, ())]
    for clip in CLIPS:
        for suffix in (".webm", ".ivf"):
            cases.append((f"VP9 encode {clip} Y4M to {suffix[1:]}", encode_vp9, (clip, suffix)))
        for before, after in ((".webm", ".ivf"), (".ivf", ".webm")):
            cases.append((f"VP9 copy {clip} {before[1:]} to {after[1:]}", copy_vp9, (clip, before, after)))
        for label, source in (("VP9 IVF", f"{clip}-vp9.ivf"), ("AV1 IVF", f"{clip}-av1.ivf"),
                              ("AV1 WebM", f"{clip}-av1.webm"), ("VP9 WebM", f"{clip}-vp9.webm"),
                              ("HEVC Annex B", f"{clip}.hevc"), ("HEVC MP4", f"{clip}-hevc.mp4")):
            cases.append((f"{label} decode {clip}", decode, (clip, source)))
    failures = 0
    for name, case, args in cases:
        try:
            print(f"PASS {name}: {case(sources, *args)}", flush=True)
        except AssertionError as problem:
            failures += 1
            print(f"FAIL {name}: {problem}", flush=True)
        except Exception:
            failures += 1
            print(f"FAIL {name}:\n{traceback.format_exc()}", flush=True)
    print(f"{len(cases) - failures} of {len(cases)} cases passed, {FRAMES} frames each")
    return int(failures > 0)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        os.chdir(directory)
        try:
            status = main()
        finally:
            os.chdir("/")
    sys.exit(status)
