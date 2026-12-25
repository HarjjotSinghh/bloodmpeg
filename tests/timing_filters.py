#!/usr/bin/env python3
"""Compare the bmpeg video filters that change time (fps, setpts, trim, fade) with FFmpeg.

Usage: python3 tests/timing_filters.py /absolute/path/to/bmpeg

Fixtures are made here with FFmpeg: FFV1 Matroska files with exact millisecond timestamps
(constant and variable frame rate) and an x264 MP4 with B pictures and sound. The FFmpeg
reference runs with `-fps_mode passthrough -enc_time_base 1/1000`, so its output ticks are the
milliseconds bmpeg writes. For FFV1 Matroska output the packet times and every decoded byte must
equal FFmpeg's. For MP4 output the frame count must match and each time may differ by 1 ms.
Sound must come through untouched. Unsupported and damaged input must be refused.
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

binary = Path(sys.argv[1]).resolve()
work = Path(tempfile.mkdtemp(prefix="timing-"))
SIZE = "64x48"


def command(*args):
    return subprocess.check_output(args, timeout=120, cwd=work)


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", "-xerror", "-y", *args)


def bmpeg(*args, reject=False):
    result = subprocess.run([binary, *args], env={**os.environ, "PATH": "/nonexistent"},
                            capture_output=True, timeout=120, cwd=work)
    assert result.returncode == int(reject), (args, result.returncode, result.stderr)
    if reject:
        assert b"bmpeg:" in result.stderr, result.stderr
    return result


def packets(path, selector="v"):
    data = command("ffprobe", "-v", "error", "-select_streams", selector, "-show_entries",
                   "packet=pts_time,size,data_hash", "-show_data_hash", "sha256", "-of", "json", path)
    return json.loads(data)["packets"]


def times_ms(path):
    return [round(float(p["pts_time"]) * 1000) for p in packets(path)]


def pixels(path):
    return ffmpeg("-i", path, "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "yuv420p", "-")


def variable_mkv(name, stamps):
    """FFV1 Matroska whose frame i is shown at stamps[i] milliseconds."""
    expr = "0"
    for i in range(len(stamps) - 1, -1, -1):
        expr = f"if(eq(N,{i}),{stamps[i]},{expr})"
    path = work / name
    ffmpeg("-f", "lavfi", "-i", f"testsrc2=size={SIZE}:rate=25", "-frames:v", str(len(stamps)),
           "-vf", f"settb=1/1000,setpts='{expr}'", "-fps_mode", "passthrough", "-enc_time_base", "1/1000",
           "-c:v", "ffv1", "-pix_fmt", "yuv420p", str(path))
    return path


def reference(source, spec, name):
    target = work / name
    ffmpeg("-i", str(source), "-vf", spec, "-fps_mode", "passthrough", "-enc_time_base", "1/1000",
           "-c:v", "ffv1", "-pix_fmt", "yuv420p", str(target))
    return target


CONSTANT = [i * 40 for i in range(30)]
VARIABLE = [0, 40, 80, 120, 153, 200, 240, 300, 330, 370, 400, 460, 500, 520, 560, 600, 640, 700, 750, 800, 840, 900]
GAPPED = [0, 40, 80, 400, 440, 480, 900, 940]
INPUTS = {"constant": CONSTANT, "variable": VARIABLE, "gapped": GAPPED}

# Specs both programs accept and must treat alike, on every input above.
CASES = [
    "fps=10", "fps=50", "fps=30000/1001", "fps=29.97", "fps=7:round=zero", "fps=7:round=inf",
    "fps=12:round=down", "fps=12:round=up", "fps=25", "fps=3",
    "setpts=PTS-STARTPTS", "setpts=0.5*PTS", "setpts=2.0*PTS", "setpts=2*PTS", "setpts=PTS+0.04/TB",
    "setpts=N/FRAME_RATE/TB", "setpts=N/(25*TB)", "setpts=PTS", "setpts=1.5*PTS-STARTPTS",
    "trim=start=0.2:end=0.6", "trim=duration=0.5", "trim=start=0.1", "trim=end=0.35",
    "trim=start_frame=3:end_frame=9", "trim=start_frame=2", "trim=end_frame=5",
    "trim=start=0.1:duration=0.3", "trim=0.1:0.5", "trim=start=0.0005:end=0.3",
    "trim=start=0.2,setpts=PTS-STARTPTS", "trim=end_frame=6,fps=10", "fps=10,trim=start=0.3",
    "fade=in:st=0:d=0.4", "fade=out:st=0.6:d=0.4", "fade=t=in:s=2:n=6", "fade=out:s=10:n=8",
    "fade=in", "fade=out:st=0.2:d=0.2", "fade=in:st=0.3:d=0.3:color=black", "fade=in:n=1",
    "fade=t=in:st=0.1:d=0.5,fade=t=out:st=0.5:d=0.3",
    "hflip,fps=10,negate", "fps=10,fade=in:n=5", "trim=start=0.2,fade=in:n=4,setpts=PTS-STARTPTS",
]


def compare_mkv(source, spec, label):
    want = reference(source, spec, "want.mkv")
    target = work / "got.mkv"
    target.unlink(missing_ok=True)
    bmpeg("-i", str(source), "-vf", spec, "-c:v", "ffv1", str(target))
    want_times, got_times = times_ms(want), times_ms(target)
    assert got_times == want_times, (label, spec, "times", got_times, want_times)
    assert pixels(target) == pixels(want), (label, spec, "pixels")
    return want_times


def mkv_cases():
    done = 0
    failed = []
    compared = set()
    for name, stamps in INPUTS.items():
        source = variable_mkv(f"{name}.mkv", stamps)
        for spec in CASES:
            try:
                want = reference(source, spec, "probe.mkv")
            except subprocess.CalledProcessError:
                continue  # FFmpeg itself finds no frames or refuses this combination.
            try:
                if not packets(want):
                    continue
            except subprocess.CalledProcessError:
                continue  # FFmpeg wrote a file with no frames at all.
            try:
                compare_mkv(source, spec, name)
                done += 1
                compared.add(spec)
            except AssertionError as error:
                failed.append(str(error)[:300])
    for line in failed:
        print("FAIL", line)
    assert not failed, f"{len(failed)} chains differ from FFmpeg"
    skipped = [spec for spec in CASES if spec not in compared]
    assert not skipped, f"never compared with FFmpeg: {skipped}"
    print(f"PASS {done} filter chains give FFmpeg's packet times and pixels in FFV1 Matroska")


def mp4_cases():
    source = variable_mkv("variable.mkv", VARIABLE)
    done = 0
    for spec in ["fps=10", "fps=50", "setpts=0.5*PTS", "setpts=2.0*PTS", "trim=start=0.2:end=0.6",
                 "trim=start_frame=3:end_frame=9", "fade=in:st=0:d=0.4", "fade=out:st=0.6:d=0.4",
                 "fps=10,fade=in:n=3", "trim=start=0.2,setpts=PTS-STARTPTS"]:
        want = reference(source, spec, "want.mkv")
        stamps = times_ms(want)
        target = work / "got.mp4"
        target.unlink(missing_ok=True)
        bmpeg("-i", str(source), "-vf", spec, "-c:v", "h264", "-qp", "0", str(target))
        got = times_ms(target)
        assert len(got) == len(stamps) and all(abs(a - b) <= 1 for a, b in zip(sorted(got), stamps)), (spec, got, stamps)
        assert pixels(target) == pixels(want), (spec, "pixels")
        done += 1
    print(f"PASS {done} filter chains give FFmpeg's frames and times (within 1 ms) in MP4")


def reordered_input():
    """H.264 with B pictures: decoding order differs from display order, times stay right."""
    source = work / "b.mp4"
    ffmpeg("-f", "lavfi", "-i", f"testsrc2=size={SIZE}:rate=25:duration=2",
           "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=2", "-c:a", "aac",
           "-c:v", "libx264", "-profile:v", "high", "-x264-params", "threads=1:keyint=24:bframes=3:ref=3",
           "-movflags", "+faststart", str(source))
    original = [float(p["pts_time"]) for p in packets(source)]
    assert original != sorted(original), "fixture needs reordered pictures"
    done = 0
    for spec in ["fps=10", "fps=60", "setpts=0.5*PTS", "setpts=2.0*PTS", "trim=start=0.4:end=1.2",
                 "trim=start_frame=5:end_frame=30", "fade=in:st=0:d=0.5", "fade=out:st=1.5:d=0.5"]:
        want = reference(source, spec, "want.mkv")
        stamps = times_ms(want)
        for suffix, extra in (("mkv", ["-c:v", "ffv1"]), ("mp4", ["-c:v", "h264", "-qp", "0"])):
            target = work / f"got.{suffix}"
            target.unlink(missing_ok=True)
            bmpeg("-i", str(source), "-vf", spec, *extra, str(target))
            got = sorted(times_ms(target))
            assert len(got) == len(stamps) and all(abs(a - b) <= 1 for a, b in zip(got, stamps)), (spec, suffix, got, stamps)
            assert pixels(target) == pixels(want), (spec, suffix, "pixels")
            before, after = packets(source, "a"), packets(target, "a")
            if suffix == "mp4":
                assert before and [p["data_hash"] for p in before] == [p["data_hash"] for p in after], spec
                for a, b in zip(before, after):
                    assert abs(float(a["pts_time"]) - float(b["pts_time"])) <= .0011, (spec, a, b)
        done += 1
    print(f"PASS {done} filter chains on B-picture input, sound packets and times untouched")


def refusals():
    source = variable_mkv("variable.mkv", VARIABLE)
    out = work / "refused.mkv"
    for spec in ["fade=in:color=nosuchcolour", "fade=in:color=0xff00", "fade=in:alpha=1", "fade=in:n=0",
                 "fade=sideways", "trim=start_pts=3", "trim=end_pts=3", "trim=start=abc",
                 "trim=start=0.1234567", "fps=0", "fps=abc", "fps=25:start_time=1", "fps=25:eof_action=pass",
                 "fps=25:round=sideways", "fps=5000", "fps=25/0", "setpts=PTS-1000", "setpts=nonsense(", "setpts=9e14",
                 "setpts=PREV_INPTS"]:
        out.unlink(missing_ok=True)
        bmpeg("-i", str(source), "-vf", spec, str(out), reject=True)
    print("PASS unsupported options, colours and bad numbers are refused")


RATES = ["10", "25", "50", "30000/1001", "29.97", "ntsc", "film"]


def rate_option():
    """`-r RATE` after `-i` is a final `fps=RATE` filter.

    FFmpeg 9.1 does not build output -r that way: it syncs frames in the encoder, which hands out
    the same timestamps but may repeat a different source frame, and it pads the end with repeats of
    the last frame. So the pictures are compared with `-vf fps=RATE`, and the timestamps with
    FFmpeg's own -r up to the padding."""
    done = 0
    for name, stamps in INPUTS.items():
        source = variable_mkv(f"{name}.mkv", stamps)
        for rate, extra in [(r, None) for r in RATES] + [("10", "hflip"), ("25", "trim=start=0.2")]:
            args = ["-vf", extra] if extra else []
            spec = f"{extra},fps={rate}" if extra else f"fps={rate}"
            want = reference(source, spec, "rate-want.mkv")
            target = work / "rate-got.mkv"
            target.unlink(missing_ok=True)
            bmpeg("-i", str(source), *args, "-r", rate, "-c:v", "ffv1", str(target))
            assert times_ms(target) == times_ms(want), (name, rate, extra, "times")
            assert pixels(target) == pixels(want), (name, rate, extra, "pixels")
            if not extra:
                theirs = work / "rate-ffmpeg.mkv"
                ffmpeg("-i", str(source), "-r", rate, "-c:v", "ffv1", "-pix_fmt", "yuv420p", str(theirs))
                got, other = times_ms(target), times_ms(theirs)
                assert other[:len(got)] == got, (name, rate, "FFmpeg -r times", got, other)
            done += 1
    print(f"PASS {done} uses of -r give the fps filter's frames, and FFmpeg's -r timestamps up to its end padding")
    source = variable_mkv("variable.mkv", VARIABLE)
    out = work / "rate-refused.mkv"
    for args in [["-r", "0"], ["-r", "abc"], ["-r", "5000"], ["-r", "10", "-r", "20"], ["-r", "10", "-c:v", "copy"],
                 ["-r", "10", "-filter_complex", "[0:v]hflip[out]", "-map", "[out]"]]:
        out.unlink(missing_ok=True)
        bmpeg("-i", str(source), *args, str(out), reject=True)
    out.unlink(missing_ok=True)
    bmpeg("-r", "10", "-i", str(source), str(out), reject=True)
    print("PASS bad -r values, repeats, input -r and clashes with copy or graphs are refused")


def damaged():
    source = variable_mkv("variable.mkv", VARIABLE)
    data = source.read_bytes()
    out = work / "damaged-out.mkv"
    for name, blob in (("cut", data[: len(data) // 2]), ("zeroed", data[:300] + bytes(400) + data[700:])):
        bad = work / f"{name}.mkv"
        bad.write_bytes(blob)
        out.unlink(missing_ok=True)
        result = subprocess.run([binary, "-i", str(bad), "-vf", "fps=10", str(out)],
                                env={**os.environ, "PATH": "/nonexistent"}, capture_output=True, timeout=120)
        assert result.returncode != 0 and b"bmpeg:" in result.stderr, (name, result.returncode, result.stderr)
    print("PASS damaged input with a timing filter is refused")


def audio_untouched():
    source = work / "av.mp4"
    ffmpeg("-f", "lavfi", "-i", f"testsrc2=size={SIZE}:rate=25:duration=2",
           "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono:d=2", "-c:a", "aac", "-c:v", "libx264",
           "-x264-params", "threads=1:keyint=24:bframes=0", "-movflags", "+faststart", str(source))
    before = packets(source, "a")
    for spec in ["setpts=2.0*PTS", "fps=10", "trim=end=0.5"]:
        target = work / "av-out.mp4"
        target.unlink(missing_ok=True)
        bmpeg("-i", str(source), "-vf", spec, "-c:v", "h264", "-qp", "0", str(target))
        after = packets(target, "a")
        assert [p["data_hash"] for p in before] == [p["data_hash"] for p in after], spec
        for a, b in zip(before, after):
            assert abs(float(a["pts_time"]) - float(b["pts_time"])) <= .0011, (spec, a, b)
    print("PASS sound packets and times are untouched by retiming filters")


for suite in (mkv_cases, mp4_cases, reordered_input, audio_untouched, refusals, rate_option, damaged):
    suite()
