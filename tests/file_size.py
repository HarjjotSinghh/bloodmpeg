"""Packet boundaries for FFmpeg's soft file size limit on MP4 and MOV stream copies."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

binary = str(Path(sys.argv[1]).resolve())
work = tempfile.TemporaryDirectory(prefix="bmpeg-size-")
os.chdir(work.name)
cases = 0


def ff(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-y", *args], check=True, timeout=30)


def packets(path):
    data = subprocess.check_output(["ffprobe", "-v", "error", "-show_packets", "-show_data_hash",
                                    "sha256", "-of", "json", path], timeout=30)
    return [(p["codec_type"], p["pts_time"], p["dts_time"], int(p["size"]), p["data_hash"], p["stream_index"])
            for p in json.loads(data).get("packets", [])]


def compare(ext, cap, *opts):
    global cases
    args = ["-i", "in.mp4", *opts, "-c", "copy", "-fs", cap]
    ref, out = "ref." + ext, "out." + ext
    ff(*args, ref)
    subprocess.run([binary, "-y", *args, out], check=True, env={**os.environ, "PATH": "/nonexistent"},
                   timeout=30)
    want, got = packets(ref), packets(out)
    assert got == want and (got or cap in ("1", "48")), (args, ext, len(want), len(got), next(((a, b) for a, b in zip(want, got) if a != b), None))
    payload = sum(p[3] for p in want)
    for path in (ref, out):
        assert payload < Path(path).stat().st_size, path
        if got:
            ff("-i", path, "-f", "null", "-")
        if cap == "32k" and "-vn" not in opts:
            assert 262144 <= payload < 300000, (path, payload)
        if cap == "300000":
            assert 524288 <= payload < 570000, (path, payload)
    cases += 1


def tiny_progress(ext, *opts):
    global cases
    # FFmpeg reports the decode end of a submitted packet, even when none
    # reached the file. Its mux thread can stop the producer at different
    # packets on identical runs. Derive the exact clocks from ffprobe.
    ends = {}
    for kind in ("v", "a"):
        if ("-an" if kind == "a" else "-vn") in opts:
            continue
        data = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", kind,
                                        "-read_intervals", "%+#8", "-show_entries", "packet=dts_time,duration_time",
                                        "-of", "json", "in.mp4"], timeout=10)
        ends[kind] = [round((float(p["dts_time"]) + float(p["duration_time"])) * 1_000_000)
                      for p in json.loads(data)["packets"]]
    expected = max(0, *(values[0] for values in ends.values()))
    if "-vn" in opts and ends["a"][0] == 0:
        expected = ends["a"][1]
    reports = []
    for exe, stem in (("ffmpeg", "ref"), (binary, "out")):
        path = f"{stem}.{ext}"
        args = [exe, "-y", "-progress", "-", "-i", "in.mp4", *opts, "-c", "copy", "-fs", "1", path]
        result = subprocess.run(args, check=True, capture_output=True, text=True, timeout=30)
        status = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
        assert status["progress"] == "end" and not packets(path), (args, status)
        assert int(status["total_size"]) == Path(path).stat().st_size, (args, status)
        us = int(status["out_time_us"])
        assert status["out_time_ms"] == str(us), (args, status)
        sign = "-" if us < 0 else ""
        assert status["out_time"] == f"{sign}00:00:00.{abs(us):06d}", (args, status)
        if exe == binary:
            assert us == expected, (args, status, ends)
        else:
            assert any(us in values for values in ends.values()), (args, status, ends)
        if us == 0:
            assert status["bitrate"] == "N/A", (args, status)
        reports.append({k: v for k, v in status.items() if k == "frame" or k.endswith("_q")})
    assert reports[0] == reports[1], (opts, reports)
    cases += 1


def source(bframes):
    ff("-f", "lavfi", "-i", "testsrc2=size=480x320:rate=25:duration=5",
       "-f", "lavfi", "-i", "sine=duration=5", "-c:v", "libx264", "-preset", "ultrafast",
       "-bf", str(bframes), "-c:a", "aac", "in.mp4")


failures = []
source(0)
for ext in ("mp4", "mov"):
    audio_first = ["-map", "0:a:0", "-map", "0:v:0"]
    for selection in ([], ["-vn"], ["-an"], audio_first):
        tiny_progress(ext, *selection)
    for cap, opts in [("100Ki", audio_first), ("100Ki", ["-map", "0:v:0", "-map", "0:a:0"]),
                      ("1", []), ("48", []), ("49", []), ("32k", []), ("256Ki", []), ("262145", []), ("262193", []),
                      ("300000", []), ("0.5M", []), ("32k", ["-an"]), ("32k", ["-vn"]),
                      ("2M", [])]:
        try:
            compare(ext, cap, *opts)
        except (AssertionError, subprocess.CalledProcessError) as error:
            failures.append((ext, cap, opts, str(error)))

for opts in (["-c:v", "libx264", "-fs", "32k", "encode.mp4"],
             ["-c", "copy", "-fs", "32k", "other.mkv"],
             ["-c", "copy", "-fs", "bad", "bad.mp4"],
             ["-t", "1", "-c", "copy", "-fs", "32k", "cut.mp4"]):
    result = subprocess.run([binary, "-i", "in.mp4", *opts], capture_output=True, timeout=30)
    assert result.returncode and b"-fs" in result.stderr and not Path(opts[-1]).exists(), (opts, result.stderr)
    cases += 1

source(2)
for ext in ("mp4", "mov"):
    for selection in ([], ["-vn"], ["-an"], audio_first):
        tiny_progress(ext, *selection)
    try:
        compare(ext, "100Ki")
    except (AssertionError, subprocess.CalledProcessError) as error:
        failures.append((ext, str(error)))
assert not failures, failures
print(f"{cases} cases passed")
