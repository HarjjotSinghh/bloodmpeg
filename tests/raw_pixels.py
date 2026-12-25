"""Raw pictures and image pipes, compared to the local FFmpeg oracle."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

bmpeg = str(Path(sys.argv[1]).resolve())
formats = "rgb24 bgr24 rgba bgra gray yuv420p yuv422p yuv444p nv12".split()
cases = 0


def run(*args, data=None, bad=False):
    p = subprocess.run(args, input=data, capture_output=True, timeout=45)
    assert bool(p.returncode) == bad, (args, p.returncode, p.stderr)
    if bad:
        assert p.stderr and not p.stdout, args
    return p.stdout


def ff(*args, **kw):
    return run("ffmpeg", "-v", "error", *args, **kw)


def check(ok, label):
    global cases
    assert ok, label
    cases += 1


def compare(got, want, label, limit=0):
    assert len(got) == len(want) > 0, (label, len(got), len(want))
    diff = max(abs(a - b) for a, b in zip(got, want))
    check(diff <= limit, (label, diff, limit))


def outputs():
    ff("-f", "lavfi", "-i", "testsrc2=size=96x64:rate=10:duration=1",
       "-c:v", "libx264", "-pix_fmt", "yuv420p", "film.mp4")
    src = ["-i", "film.mp4"]
    raw = ["-f", "rawvideo"]
    plain = ff(*src, *raw, "-")
    run(bmpeg, *src, "plain.yuv")
    compare(Path("plain.yuv").read_bytes(), plain, "unscaled")
    run(bmpeg, *src, "plain.yuv", bad=True)
    run(bmpeg, "-y", *src, "-frames:v", "1", "plain.yuv")
    compare(Path("plain.yuv").read_bytes(), plain[:96*64*3//2], "replace")
    for name in formats:
        args = [*src, "-an", "-c:v", "rawvideo", *raw, "-pix_fmt", name]
        want = ff(*args, "-")
        limit = 0 if name in ("yuv420p", "nv12") else 4
        compare(run(bmpeg, *args, "pipe:1"), want, name, limit)
        run(bmpeg, *args, name + ".bin")
        compare(Path(name + ".bin").read_bytes(), want, name, limit)
    run(bmpeg, *src, "-pix_fmt", "rgb24", "inferred.rgb")
    compare(Path("inferred.rgb").read_bytes(), Path("rgb24.bin").read_bytes(), "rgb suffix")
    for opts in (["-vf", "format=gray"], ["-vf", "hflip,format=bgr24"],
                 ["-ss", "0.2", "-t", "0.4", "-vf", "vflip"], ["-s", "48x32"],
                 ["-frames:v", "3", "-pix_fmt", "nv12"]):
        args = [*src, *opts, *raw, "-"]
        compare(run(bmpeg, *args), ff(*args), opts, 4 if "format=" in str(opts) else 0)
    args = [*src, "-r", "20", *raw, "-"]
    compare(run(bmpeg, *args), ff(*args), "double rate")
    run(bmpeg, *src, "-pix_fmt", "unknown", *raw, "-", bad=True)


with tempfile.TemporaryDirectory() as folder:
    os.chdir(folder)
    outputs()
print(f"{cases} cases passed")
