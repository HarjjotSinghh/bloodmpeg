"""Compare what showinfo prints about every picture with FFmpeg.

Usage: python3 tests/show_info.py /absolute/path/to/bmpeg
The number, time, format, size, checksums, means and deviations must be equal. FFmpeg also prints
time stamps, durations and what the decoder knows, which bmpeg leaves out.
On processors other than x86 FFmpeg scales to samples that are 1 away (see SCALED in graphs.py), and its
checksums are then others. There the checksums of the scaled pictures must be those of bmpeg's own samples.
"""
import re
import subprocess
import sys
import zlib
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


def own_checksums(name, ours, path):
    """Whether the printed checksums belong to the pictures that bmpeg wrote."""
    width, height = base.size(path)
    luma, data = width * height, base.pixels(path)
    planes = [(0, luma), (luma, luma // 4), (luma + luma // 4, luma // 4)]
    for at, line in zip(range(0, len(data), luma * 3 // 2), ours, strict=True):
        parts = [data[at + start:at + start + size] for start, size in planes]
        want = f"{zlib.adler32(b''.join(parts), 0):08X}", " ".join(f"{zlib.adler32(part, 0):08X}" for part in parts)
        assert line[4:6] == want, (name, "printed", line[4:6], "the picture has", want)


def near_numbers(ours, theirs):
    """Means at most 1 and deviations at most 0.1 apart: one step of what is printed."""
    return all(abs(float(x) - float(y)) < step + 0.01 for a, b, step in zip(ours, theirs, (1, 0.1), strict=True)
               for x, y in zip(a.split(), b.split(), strict=True))


def printed():
    cases = [("plain", "-vf", "showinfo"), ("scaled", "-vf", "scale=98:54,showinfo"), ("bare", "-vf", "showinfo=checksum=0"),
             ("rate", "-vf", "fps=10,showinfo"), ("faded", "-vf", "format=yuva420p,fade=d=0.5:alpha=1,showinfo"),
             ("graph", "-filter_complex", "[0:v]split[a][b];[b]showinfo,hflip[c];[a][c]hstack")]
    for name, option, spec in cases:
        want = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", *i("a.mp4"), option, spec, "-an", "-c:v", "ffv1",
                               "-pix_fmt", "yuv420p", f"ref_{name}.mkv"], check=True, capture_output=True, timeout=300).stderr
        got = base.bmpeg(*i("a.mp4"), option, spec, "-an", "-c:v", "ffv1", f"out_{name}.mkv")
        assert got.returncode == 0, (name, got.stderr)
        ours, theirs = lines(got.stderr), lines(want)
        assert len(ours) == len(theirs), (name, len(ours), len(theirs))
        rounded = name == "scaled" and not graphs.SAME_ROUNDING
        for a, b in zip(ours, theirs):
            same = a[:4] == b[:4] and near_numbers(a[6:], b[6:]) if rounded else a == b
            assert same, (name, "ours", a, "FFmpeg", b)
        if rounded:
            own_checksums(name, ours, f"out_{name}.mkv")
            graphs.near_chroma(name, f"out_{name}.mkv", f"ref_{name}.mkv", 0)
        else:
            base.same_video(name, f"out_{name}.mkv", f"ref_{name}.mkv")
    print(f"PASS {len(cases)} reports of showinfo", flush=True)


def refusals():
    for spec in ["showinfo=checksum=2", "showinfo=bogus=1"]:
        base.refuse(*i("a.mp4"), "-vf", spec, "bad.mkv", output="bad.mkv")
    print("PASS 2 wrong options are refused", flush=True)


if __name__ == "__main__":
    graphs.main((printed, refusals))
