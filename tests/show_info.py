"""Compare what showinfo prints about every picture with FFmpeg.

Usage: python3 tests/show_info.py /absolute/path/to/bmpeg
The number, time, format, size, checksums, means and deviations must be equal. FFmpeg also prints
time stamps, durations and what the decoder knows, which bmpeg leaves out.
"""
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import graphs
from graphs import base, i

FIELDS = (r"n: *(\d+).* pts_time:(\S+) .*fmt:(\S+) .*s:(\d+x\d+)(?:.* checksum:(\S+) plane_checksum:\[(.*?)\]"
          r" mean:\[(.*?)\] stdev:\[(.*?)\])?")


def lines(text):
    found = [re.search(FIELDS, line) for line in text.decode().splitlines() if "showinfo" in line and " n:" in line]
    assert found and all(found), text[-600:]
    return [match.groups() for match in found]


def printed():
    cases = [("plain", "-vf", "showinfo"), ("scaled", "-vf", "scale=98:54,showinfo"), ("bare", "-vf", "showinfo=checksum=0"),
             ("rate", "-vf", "fps=10,showinfo"), ("faded", "-vf", "format=yuva420p,fade=d=0.5:alpha=1,showinfo"),
             ("graph", "-filter_complex", "[0:v]split[a][b];[b]showinfo,hflip[c];[a][c]hstack")]
    for name, option, spec in cases:
        want = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", *i("a.mp4"), option, spec, "-an", "-c:v", "ffv1",
                               "-pix_fmt", "yuv420p", f"ref_{name}.mkv"], check=True, capture_output=True, timeout=300).stderr
        got = base.bmpeg(*i("a.mp4"), option, spec, "-an", f"out_{name}.mkv")
        assert got.returncode == 0, (name, got.stderr)
        ours, theirs = lines(got.stderr), lines(want)
        assert len(ours) == len(theirs), (name, len(ours), len(theirs))
        for a, b in zip(ours, theirs):
            assert a == b, (name, "ours", a, "FFmpeg", b)
        base.same_video(name, f"out_{name}.mkv", f"ref_{name}.mkv")
    print(f"PASS {len(cases)} reports of showinfo", flush=True)


def refusals():
    for spec in ["showinfo=checksum=2", "showinfo=bogus=1"]:
        base.refuse(*i("a.mp4"), "-vf", spec, "bad.mkv", output="bad.mkv")
    print("PASS 2 wrong options are refused", flush=True)


if __name__ == "__main__":
    graphs.main((printed, refusals))
