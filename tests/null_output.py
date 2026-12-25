"""Checks `-f null`: the reports of measuring filters match FFmpeg, and no file is left behind.

Usage: python3 tests/null_output.py [path/to/bmpeg]
"""
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

binary = str(Path(sys.argv[1] if len(sys.argv) > 1 else "out/bmpeg").resolve())
work = tempfile.TemporaryDirectory(prefix="bmpeg-null-test-")
os.chdir(work.name)
os.mkdir("tmp")
checks = 0


def ffmpeg(*args, level="error"):
    return subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-v", level, "-xerror", *map(str, args)],
                          check=True, capture_output=True, timeout=300).stderr.decode()


def bmpeg(*args, code=0):
    """Runs bmpeg and checks that it leaves nothing anywhere."""
    global checks
    before = sorted(os.listdir("."))
    run = subprocess.run([binary, *map(str, args)], env={**os.environ, "PATH": "/nonexistent", "TMPDIR": f"{work.name}/tmp"},
                         stdin=subprocess.DEVNULL, capture_output=True, timeout=300)
    assert run.returncode == code, (args, run.stderr)
    assert run.stdout == b"", args
    assert os.listdir("tmp") == [], (args, os.listdir("tmp"))
    assert sorted(os.listdir(".")) == before, (args, "left a file")
    assert stat.S_ISCHR(os.stat("/dev/null").st_mode), "/dev/null is no longer a device"
    said = run.stderr.decode()
    assert "bmpeg-null-" not in said and "wrote" not in said, (args, said)
    checks += 1
    return said


def report(text, name):
    """The lines of the filter `name`, without the address FFmpeg prints."""
    return [re.sub(r"^.*?\] ", "", line).strip() for line in text.splitlines() if name in line and "] " in line]


ffmpeg("-f", "lavfi", "-i", "testsrc2=s=160x96:r=25:d=2,format=yuv420p", "-f", "lavfi", "-i",
       "sine=440:r=48000:d=2,volume='if(between(t,0.5,1.2),0,1)':eval=frame", "-c:v", "libx264", "-c:a", "aac", "-ac", "2", "av.mp4")
ffmpeg("-i", "av.mp4", "-c", "copy", "av.mkv")
ffmpeg("-f", "lavfi", "-i", "sine=440:r=48000:d=2,volume='if(between(t,0.5,1.2),0,1)':eval=frame", "-ac", "2", "a.wav")
ffmpeg("-i", "av.mp4", "-an", "-c", "copy", "v.mp4")

# Measuring filters say the same.
for name, args in [
        ("volumedetect", ["-i", "a.wav", "-af", "volumedetect"]),
        ("silencedetect", ["-i", "a.wav", "-af", "silencedetect=n=-50dB:d=0.2"]),
        ("silencedetect", ["-i", "a.wav", "-vn", "-sn", "-af", "silencedetect=n=-50dB:d=0.2"]),
        ("showinfo", ["-i", "av.mkv", "-vf", "showinfo", "-frames:v", "5"]),
        ("showinfo", ["-i", "v.mp4", "-vf", "scale=80:48,showinfo", "-an"])]:
    ours, theirs = bmpeg(*args, "-f", "null", "-"), ffmpeg(*args, "-f", "null", "-", level="info")
    if name == "showinfo":
        pick = lambda text: re.findall(r"n: *(\d+) .*?pts_time:([\d.]+)", text)
    else:
        pick = lambda text: [x for x in report(text, name) if not x.startswith("n_samples: 0")]
    want = pick(theirs)
    if "-frames:v" in args:
        want = want[:5]  # FFmpeg may filter a few more pictures before the output says it has enough.
    assert pick(ours) == want and want, (name, args, pick(ours), want)

# With pictures and sound in the input, both are read to the end.
assert report(bmpeg("-i", "av.mp4", "-af", "volumedetect", "-f", "null", "-"), "volumedetect")
assert report(bmpeg("-i", "av.mp4", "-map", "0:a", "-af", "volumedetect", "-f", "null", "/dev/null"), "volumedetect")
bmpeg("-y", "-i", "av.mp4", "-f", "null", "/dev/null")
for args in [["-i", "av.mp4"], ["-i", "a.wav"], ["-i", "v.mp4", "-map", "0:v", "-map", "0:a?"], ["-i", "av.mkv", "-map", "0"],
             ["-i", "av.mp4", "-c", "copy"], ["-i", "av.mp4", "-c:v", "h264", "-crf", "30", "-an"],
             ["-ss", "1", "-i", "av.mp4", "-t", "0.5"], ["-f", "lavfi", "-i", "testsrc=d=1:s=64x48"],
             ["-i", "av.mp4", "-filter_complex", "[0:v]hflip[v]", "-map", "[v]"]]:
    ffmpeg(*args[:-2] if args[-1] == "0:a?" else args, "-f", "null", "-")
    bmpeg(*args, "-f", "null", "-")

# A name that is not a device is not made either.
bmpeg("-i", "av.mp4", "-f", "null", "nothing.mp4")
# The first pass of two leaves its log only.
run = subprocess.run([binary, "-i", "av.mp4", "-c:v", "h264", "-b:v", "100k", "-pass", "1", "-an", "-f", "null", "/dev/null"],
                     capture_output=True, timeout=300)
assert run.returncode == 0, run.stderr
logs = [x for x in os.listdir(".") if "2pass" in x]
assert logs, os.listdir(".")
run = subprocess.run([binary, "-i", "av.mp4", "-c:v", "h264", "-b:v", "100k", "-pass", "2", "-an", "two.mp4"], capture_output=True, timeout=300)
assert run.returncode == 0, run.stderr
ffmpeg("-i", "two.mp4", "-f", "null", "-")
checks += 1
# Beside an ordinary output.
run = subprocess.run([binary, "-i", "a.wav", "copy.wav", "-af", "volumedetect", "-f", "null", "-"], capture_output=True, timeout=300)
assert run.returncode == 0 and b"max_volume" in run.stderr and Path("copy.wav").stat().st_size > 1000, run.stderr
checks += 1
# Mistakes are still mistakes.
bmpeg("-i", "missing.mp4", "-f", "null", "-", code=1)
bmpeg("-i", "a.wav", "-af", "nosuchfilter", "-f", "null", "-", code=1)
Path("bad.mp4").write_bytes(Path("av.mp4").read_bytes()[:3000])
bmpeg("-i", "bad.mp4", "-f", "null", "-", code=1)

print(f"ok: {checks} checks of -f null")
