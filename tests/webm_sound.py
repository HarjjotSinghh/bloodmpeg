"""Sound of MP4 and MOV films encoded as Opus for WebM, compared with real FFmpeg.

Usage: python3 tests/webm_sound.py /absolute/path/to/bmpeg [part of a test name]

FFmpeg makes the films and encodes them too. The sound of both outputs is decoded by FFmpeg and must have
the same length and level, channel by channel. bmpeg runs with an empty PATH.
"""
import array
import functools
import math
import os
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

ENV = {**os.environ, "PATH": "/nonexistent"}
KINDS = {"mp3": ("mp4", "libmp3lame"), "opus": ("mp4", "libopus"), "flac": ("mp4", "flac"), "flac24": ("mp4", "flac"), "f32": ("mov", "pcm_f32le"),
         "s24": ("mov", "pcm_s24le"), "aac": ("mp4", "aac"), "s16": ("mov", "pcm_s16le")}


def command(*args):
    return subprocess.check_output([str(a) for a in args], timeout=120)


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", *args)


def bmpeg(*args, reject=""):
    result = subprocess.run([binary, *map(str, args)], env=ENV, stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
    if reject:
        assert result.returncode == 1 and reject.encode() in result.stderr, (args, result.returncode, result.stderr)
        assert not Path(args[-1]).exists(), args
    else:
        assert result.returncode == 0, (list(map(str, args)), result.returncode, result.stderr[-2000:])


def sound(path):
    """The channels of a file, decoded to floats."""
    count = int(command("ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=channels", "-of", "csv=p=0", path).split()[0])
    data = array.array("f", ffmpeg("-i", path, "-map", "0:a:0", "-ar", "48000", "-f", "f32le", "-"))
    return [data[c::count] for c in range(count)]


def level(samples):
    return 10 * math.log10(sum(v * v for v in samples) / len(samples) + 1e-12)


def same_sound(ours, theirs):
    a, b = sound(ours), sound(theirs)
    assert len(a) == len(b), (len(a), len(b))
    for x, y in zip(a, b):
        # The packets are 20 ms long.
        assert abs(len(x) - len(y)) <= 960, (len(x), len(y))
        assert abs(level(x) - level(y)) < 0.15, (level(x), level(y))


@functools.cache
def film(tmp, kind):
    ext, codec = KINDS[kind]
    path = tmp / f"{kind}.{ext}"
    # FFmpeg writes 24 bits from s32; with "-strict -2" it would write 32, which nothing here reads.
    more = ["-sample_fmt", "s32"] if kind == "flac24" else []
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=96x64:rate=10:duration=2", "-f", "lavfi", "-i",
           "aevalsrc=0.5*sin(2*PI*440*t)|0.5*sin(2*PI*440*t+0.4):s=48000:d=2", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", codec, *more, path)
    return path


def both(tmp, kind, name, *args):
    ours, theirs = tmp / f"ours-{kind}-{name}", tmp / f"theirs-{kind}-{name}"
    bmpeg("-i", film(tmp, kind), *args, ours)
    ffmpeg("-i", film(tmp, kind), *args, theirs)
    same_sound(ours, theirs)
    return ours


def test_every_codec(tmp):
    for kind in KINDS:
        ours = both(tmp, kind, "plain.webm", "-c:v", "vp9", "-b:v", "200k", "-c:a", "libopus")
        kinds = command("ffprobe", "-v", "error", "-show_entries", "stream=codec_name", "-of", "csv=p=0", ours).split()
        assert kinds == [b"vp9", b"opus"], (kind, kinds)


def test_cut(tmp):
    for kind in ("mp3", "flac", "f32"):
        both(tmp, kind, "cut.webm", "-ss", "0.5", "-t", "1", "-c:v", "vp9", "-b:v", "200k", "-c:a", "libopus")


def test_opus_copy(tmp):
    ours = both(tmp, "opus", "copy.webm", "-c:v", "vp9", "-b:v", "200k", "-c:a", "copy")
    a, b = [command("ffprobe", "-v", "error", "-select_streams", "a", "-show_data_hash", "md5", "-show_entries", "packet=data_hash", "-of", "csv=p=0", p)
            for p in (ours, film(tmp, "opus"))]
    assert a == b
    bmpeg("-i", film(tmp, "mp3"), "-c:v", "vp9", "-c:a", "copy", tmp / "x.webm", reject="WebM audio copy requires Opus")


def test_mixed_to_mono(tmp):
    """FFmpeg mixes floats and samples of more than 16 bits 3 dB louder than 16-bit ones."""
    for kind in KINDS:
        both(tmp, kind, "mono.webm", "-c:v", "vp9", "-b:v", "200k", "-c:a", "libopus", "-ac", "1")
        both(tmp, kind, "mono.opus", "-vn", "-c:a", "libopus", "-ac", "1")


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_")]


def main():
    global binary
    binary = str(Path(sys.argv[1]).resolve())
    only = sys.argv[2] if len(sys.argv) > 2 else ""
    failed = 0
    chosen = [t for t in TESTS if only in t.__name__]
    for test in chosen:
        with tempfile.TemporaryDirectory() as t:
            try:
                test(Path(t))
                print("ok  ", test.__name__)
            except Exception:
                failed += 1
                print("FAIL", test.__name__)
                traceback.print_exc()
    print(f"{len(chosen) - failed} passed, {failed} failed")
    sys.exit(1 if failed or not chosen else 0)


if __name__ == "__main__":
    main()
