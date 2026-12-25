"""Compares files of sound copied to their own kind with FFmpeg, whole and cut.

Usage: python3 tests/sound_copies.py [path/to/bmpeg]
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

binary = str(Path(sys.argv[1] if len(sys.argv) > 1 else "out/bmpeg").resolve())
work = tempfile.TemporaryDirectory(prefix="bmpeg-sound-copies-")
os.chdir(work.name)
failed = []

KINDS = {
    "mp3": ["-c:a", "libmp3lame", "-metadata", "title=A song"],
    "flac": ["-c:a", "flac"],
    "opus": ["-c:a", "libopus", "-ar", "48000"],
    "ogg": ["-c:a", "libvorbis"],
    "ac3": ["-c:a", "ac3"],
    "wav": ["-c:a", "pcm_s16le"],
}


def ffmpeg(*args):
    return subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", "-y", *args], timeout=300)


def bmpeg(*args):
    return subprocess.run([binary, *args], env={**os.environ, "PATH": "/nonexistent"}, capture_output=True, timeout=300)


def packets(path):
    out = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "packet=size,data_hash", "-show_data_hash",
                                   "md5", "-of", "json", path], timeout=300)
    return [p["data_hash"] for p in json.loads(out)["packets"]]


def samples(path):
    return ffmpeg("-i", path, "-f", "s16le", "-c:a", "pcm_s16le", "-")


def inside(ours, theirs, spare):
    """Whether the shorter list is a run of the longer one, with at most `spare` packets more at each end."""
    short, long = sorted([ours, theirs], key=len)
    for at in range(len(long) - len(short) + 1):
        if long[at:at + len(short)] == short:
            return at <= spare and len(long) - len(short) - at <= spare
    return False


def case(name, f, *args):
    try:
        f(*args)
        print("PASS", name)
    except Exception as e:
        failed.append(name)
        print("FAIL", name, type(e).__name__ + str(e)[:400])


def run(kind, *options):
    output = f"o.{kind}"
    Path(output).unlink(missing_ok=True)
    got = bmpeg("-i", f"in.{kind}", *options, output)
    assert got.returncode == 0, got.stderr[-400:]
    ffmpeg("-i", f"in.{kind}", *options, f"ff.{kind}")
    return output, f"ff.{kind}"


def whole(kind):
    ours, theirs = run(kind, "-c", "copy")
    # The copy plays exactly like its source. FFmpeg 9.1 drops the cut at the end of an Ogg file, so its
    # own copy of Vorbis can play a little longer.
    assert samples(ours) == samples(f"in.{kind}")
    assert samples(theirs).startswith(samples(ours))
    if kind != "wav":
        assert packets(ours) == packets(theirs)


def cut(kind, *options):
    ours, theirs = run(kind, *options, "-c:a", "copy")
    if kind == "wav":
        # FFmpeg cuts at its packets, 4096 bytes before version 9 and 4096 samples now, and bmpeg at the
        # sample.
        a, b = len(samples(ours)), len(samples(theirs))
        packet = int(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "packet=size", "-of", "csv=p=0",
                                              "in.wav"], timeout=300).split()[0])
        assert abs(a - b) <= 2 * packet, (a, b)
        return
    a, b = packets(ours), packets(theirs)
    assert a and inside(a, b, 1), (len(a), len(b))
    assert samples(ours)


def refused(kind, say, *options):
    Path(f"o.{kind}").unlink(missing_ok=True)
    got = bmpeg("-i", f"in.{kind}", *options, f"o.{kind}")
    assert got.returncode == 1 and say in got.stderr.decode(), got
    assert not os.path.exists(f"o.{kind}"), "left a file"


for kind, options in KINDS.items():
    ffmpeg("-f", "lavfi", "-i", "sine=440:r=44100:d=4,volume='0.2+0.2*t':eval=frame", "-ac", "2", *options, f"in.{kind}")
    case(f"{kind} whole", whole, kind)
    if kind == "ogg":
        continue
    case(f"{kind} start", cut, kind, "-t", "1.5")
    case(f"{kind} middle", cut, kind, "-ss", "1", "-t", "1.5")
    case(f"{kind} end", cut, kind, "-ss", "2.5")
case("Vorbis cut", refused, "ogg", "Vorbis", "-ss", "1", "-c", "copy")

if failed:
    sys.exit(f"{len(failed)} sound copies failed: {', '.join(failed)}")
print("sound copies match FFmpeg")
