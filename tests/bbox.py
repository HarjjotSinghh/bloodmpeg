"""Compare bbox reports, timestamps and unchanged frames against FFmpeg."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


def fixture():
    # Encode once. Both tools measure the same decoded luma, including any
    # rounding introduced by H.264 at the threshold.
    points = [[], [(1, 2, 17), (23, 21, 64)], [(0, 0, 65), (31, 23, 255)], [(7, 9, 255)], []]
    with open("in.y4m", "wb") as f:
        f.write(b"YUV4MPEG2 W32 H24 F25:1 Ip A1:1 C420jpeg\n")
        for frame in points:
            y = bytearray([16] * 768)
            for x, row, value in frame:
                y[row * 32 + x] = value
            f.write(b"FRAME\n" + y + bytes([128] * 384))
    subprocess.run(["ffmpeg", "-v", "error", "-i", "in.y4m", "-c:v", "libx264", "-threads", "1",
                    "-qp", "1", "-bf", "0", "in.mkv"], check=True, timeout=30)


def pixels(path):
    return subprocess.check_output(["ffmpeg", "-v", "error", "-threads", "1", "-i", path,
                                    "-fps_mode", "passthrough", "-f", "rawvideo", "-"], timeout=30)


def metadata(path):
    fields = "stream=codec_name,width,height,pix_fmt,r_frame_rate,avg_frame_rate,time_base:packet=pts,duration"
    return json.loads(subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", fields, "-of", "json", path], timeout=30))


def run(binary, args, out):
    cmd = [binary] if binary else ["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-threads", "1", "-filter_threads", "1"]
    return subprocess.run([*cmd, "-i", "in.mkv", *args, "-an", "-c:v", "ffv1", out],
                          env={**os.environ, "PATH": ""} if binary else None, capture_output=True, timeout=30)


def reports(result):
    assert result.returncode == 0, result.stderr[-600:]
    return re.findall(r"^\[(?:Parsed_)?bbox(?:_\d+)?(?: @ \w+)?\] (.*)$", result.stderr.decode(), re.M)


def check(binary):
    fixture()
    original = pixels("in.mkv")
    assert len(original) == 5 * 1152
    for i, args in enumerate([["-vf", "bbox"], ["-vf", "bbox=min_val=64"], ["-vf", "bbox=256"],
                              ["-filter_complex", "[0:v]bbox=enable='between(n,1,3)'[v]", "-map", "[v]"]]):
        ref, out = f"ref{i}.mkv", f"out{i}.mkv"
        expected = reports(run(None, args, ref))
        assert len(expected) == (3 if i == 3 else 5), expected
        if i == 0:
            assert expected[0] == "n:0 pts:0 pts_time:0" and expected[-1] == "n:4 pts:160 pts_time:0.16"
            assert "x1:0 x2:31 y1:0 y2:23 w:32 h:24" in expected[2]
            assert "crop=1:1:7:9 drawbox=7:9:1:1" in expected[3]
        if i == 2:
            assert all("x1:" not in line for line in expected)
        actual = reports(run(binary, args, out))
        assert actual == expected, (args, actual, expected)
        assert pixels(out) == pixels(ref) == original, args
        assert metadata(out) == metadata(ref), args
    for i, spec in enumerate(("bbox=-1", "bbox=min_val=65536", "bbox=bogus=1")):
        assert run(None, ["-vf", spec], f"bad-ref{i}.mkv").returncode != 0, spec
        result = run(binary, ["-vf", spec], "bad.mkv")
        assert result.returncode == 1 and result.stderr and not Path("bad.mkv").exists(), (spec, result)
    print("PASS bbox reports, timestamps and pixels for 4 cases and 3 invalid options")


if __name__ == "__main__":
    executable = Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory() as folder:
        os.chdir(folder)
        check(executable)
