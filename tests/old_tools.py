"""Helpers of the checks for the older video formats (avi.py, mjpeg.py, mpeg2.py, mpeg4.py, prores.py).

FFmpeg makes the fixtures and the reference pictures. bmpeg runs with an empty PATH, so it cannot
call FFmpeg or any other program.
"""
import json
import os
import platform
import re
import resource
import signal
import subprocess
import sys
import tempfile
import threading
import traceback
import wave
from fractions import Fraction
from pathlib import Path

binary = ""
TONE = ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1.2"]


def picture(size="160x96", rate="25", seconds="1.2"):
    """A moving picture with fine detail, so that vectors, residuals and rounding all matter."""
    return ["-f", "lavfi", "-i", f"testsrc2=size={size}:rate={rate}:duration={seconds},"
            "noise=alls=16:allf=t:all_seed=7,rotate=0.05*t"]


def command(*args):
    return subprocess.check_output([str(a) for a in args], stdin=subprocess.DEVNULL, timeout=240)


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", "-xerror", "-y", *args)


def bmpeg(*args, reject=None):
    """Run the tool. With `reject` it has to exit with 1 and a message that holds that text."""
    env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
    result = subprocess.run([binary, *map(str, args)], env={**env, "PATH": "/nonexistent"},
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=240)
    text = result.stderr.decode(errors="replace")
    if reject is None:
        assert result.returncode == 0, (args, result.returncode, text)
    else:
        assert result.returncode == 1 and "bmpeg:" in text, (args, result.returncode, text)
        assert reject in text, (args, "expected", reject, "got", text)
    return text


def small_memory(limit, *args):
    """Run the tool and fail when it needs more than `limit` bytes of memory of its own.

    Pages of a mapped input file do not count. Linux enforces the limit. macOS refuses to set one, so
    there `time` reports the peak footprint, which leaves mapped files out too (`ru_maxrss` does not).
    """
    mac = sys.platform == "darwin"
    with tempfile.TemporaryFile() as errors:
        child = subprocess.Popen([*(["/usr/bin/time", "-l"] if mac else []), binary, *map(str, args)],
                                 env={"PATH": "/nonexistent"}, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=errors, start_new_session=True,
                                 preexec_fn=None if mac else lambda: resource.setrlimit(resource.RLIMIT_DATA, (limit, limit)))
        limit_time = threading.Timer(600, os.killpg, (child.pid, signal.SIGKILL))
        limit_time.start()
        code = child.wait()
        limit_time.cancel()
        errors.seek(0)
        text = errors.read().decode(errors="replace")
    assert code == 0, (args, code, text[-300:])
    if mac:
        peak = re.search(r"(\d+)\s+peak memory footprint", text)
        assert peak, ("no footprint in the report of time", text[-2000:])
        assert int(peak[1]) < limit, (args, int(peak[1]))


def survives(path, out, *options):
    """A damaged file is converted or refused, but never crashes the program or keeps it running."""
    out.unlink(missing_ok=True)
    result = subprocess.run([binary, "-i", str(path), *options, str(out)], env={"PATH": "/nonexistent"},
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    out.unlink(missing_ok=True)
    text = result.stderr.decode(errors="replace")
    assert result.returncode in (0, 1), (path, result.returncode, text[-300:])
    assert result.returncode == 0 or "bmpeg:" in text, (path, text[-300:])
    return result.returncode


def frames(path, *flags, video="null", exact=False):
    """[(milliseconds, md5)] of the decoded pictures in 4:2:0, in display order. Flags go to the decoder,
    `video` is a filter. FFmpeg rounds the times to whole frame periods unless they are to be `exact`."""
    clock = ["-enc_time_base", "1/90000"] if exact else []
    text = ffmpeg(*flags, "-i", path, "-map", "0:v:0", "-vf", video, "-fps_mode", "passthrough", *clock,
                  "-pix_fmt", "yuv420p", "-f", "framemd5", "-").decode()
    base, rows = Fraction(1), []
    for line in text.splitlines():
        if line.startswith("#tb 0:"):
            base = Fraction(line.split(":")[1].strip())
        elif line and not line.startswith("#"):
            cells = [c.strip() for c in line.split(",")]
            rows.append((float(int(cells[2]) * base * 1000), cells[5]))
    return rows


def raw(path, *flags, video="null"):
    return ffmpeg(*flags, "-i", path, "-map", "0:v:0", "-vf", video, "-fps_mode", "passthrough", "-pix_fmt", "yuv420p",
                  "-f", "rawvideo", "-")


def same_frames(got, want, name, times=True):
    """The pictures are identical and their times agree to a millisecond, the clock of bmpeg.

    FFmpeg shows the first picture of an AVI file with B pictures one or two pictures late. bmpeg shows
    it from the start, and all others at the same times as FFmpeg, so that the sound fits. Where FFmpeg
    gives the last picture the time of the one before it, bmpeg shows it after that one.
    """
    assert len(want) > 1, (name, "the fixture has no pictures")
    assert len(got) == len(want), (name, "frames", len(got), len(want))
    for i, (a, b) in enumerate(zip(got, want)):
        assert a[1] == b[1], (name, "picture", i, "differs")
        double = i == len(want) - 1 and b[0] == want[i - 1][0] and a[0] > b[0]
        assert not times or abs(a[0] - b[0]) <= 1.01 or i == 0 == a[0] or double, (name, "time of picture", i, a[0], b[0])


def planes(path, pixels, *flags):
    """All decoded samples in the layout `pixels`, with every coded picture once."""
    return ffmpeg(*flags, "-i", path, "-map", "0:v:0", "-fps_mode", "passthrough", "-pix_fmt", pixels, "-f", "rawvideo", "-")


def rgb601(yuv, w, h, alpha=False):
    """BT.601 limited-range 4:2:0 with FFmpeg's x86 integer rounding.

    The SIMD path truncates each contribution before adding them. Derive
    the source from FFmpeg's decoded planes, never from the program under test.
    Check the result against the SIMD path on x86 and the C path elsewhere.
    """
    area, stride = w * h, (w + 1) // 2
    quarter = stride * ((h + 1) // 2)
    size = area + 2 * quarter + (area if alpha else 0)
    assert yuv and len(yuv) % size == 0
    out = bytearray()
    for start in range(0, len(yuv), size):
        for i in range(area):
            at = start + area + (i // w // 2) * stride + (i % w // 2)
            y = ((yuv[start + i] - 16) * 9539) >> 13
            u, v = yuv[at] - 128, yuv[at + quarter] - 128
            r = y + ((13075 * v) >> 13)
            g = y + ((-3209 * u) >> 13) + ((-6660 * v) >> 13)
            b = y + ((16525 * u) >> 13)
            out.extend(max(0, min(255, channel)) for channel in (r, g, b))
            if alpha:
                out.append(yuv[start + area + 2 * quarter + i])
    return bytes(out)


def check_rgb601(expected, native, alpha=False):
    """Bound the reference conversion separately from the exact codec check."""
    assert len(expected) == len(native) > 0
    if alpha:
        assert expected[3::4] == native[3::4]
    if platform.machine() in ("x86_64", "AMD64"):
        assert expected == native, difference(expected, native)
    else:
        worst, _ = difference(expected, native)
        assert worst <= 3, worst


def header(path):
    """The words of the first line of a Y4M file."""
    with open(path, "rb") as f:
        return f.readline().decode().split()


def difference(a, b):
    """(largest difference, mean square error) of two byte strings of the same length."""
    assert len(a) == len(b) and a, ("sizes", len(a), len(b))
    counts = {}
    for x, y in zip(a, b):
        d = x - y if x > y else y - x
        counts[d] = counts.get(d, 0) + 1
    return max(counts), sum(d * d * n for d, n in counts.items()) / len(a)


def streams(path):
    info = json.loads(command("ffprobe", "-v", "error", "-of", "json", "-show_streams", path))
    return info["streams"]


def samples(path):
    """(rate, channels, 16-bit samples) of a WAV file."""
    with wave.open(str(path)) as w:
        assert w.getsampwidth() == 2, path
        data = w.readframes(w.getnframes())
        return w.getframerate(), w.getnchannels(), memoryview(data).cast("h").tolist()


def ffmpeg_samples(path, folder, *flags):
    out = folder / "reference.wav"
    ffmpeg(*flags, "-i", path, "-map", "0:a:0", "-c:a", "pcm_s16le", out)
    return samples(out)


def same_samples(got, want, tolerance, name):
    assert got[:2] == want[:2], (name, got[:2], want[:2])
    assert len(got[2]) == len(want[2]) and want[2], (name, "samples", len(got[2]), len(want[2]))
    worst = max(abs(a - b) for a, b in zip(got[2], want[2]))
    assert worst <= tolerance, (name, "samples differ by", worst)


def damage(path, out, count, seed, first=0, last=None):
    """Yields copies of a file with one byte changed, spread evenly between `first` and `last`."""
    data = path.read_bytes()
    last = len(data) if last is None else min(last, len(data))
    for i in range(count):
        at = first + (last - first) * i // count
        bad = bytearray(data)
        bad[at] ^= (seed * 37 + i * 91) % 255 + 1
        out.write_bytes(bad)
        yield at


def main(checks, usage):
    global binary
    if len(sys.argv) < 2:
        sys.exit(usage)
    binary = os.path.abspath(sys.argv[1])
    chosen = [c for c in checks if len(sys.argv) < 3 or sys.argv[2] in c.__name__]
    failed = 0
    for check in chosen:
        with tempfile.TemporaryDirectory() as name:
            try:
                check(Path(name))
                print(f"ok   {check.__name__}", flush=True)
            except Exception:
                failed += 1
                print(f"FAIL {check.__name__}\n{traceback.format_exc()[-1800:]}", flush=True)
    print(f"{len(chosen) - failed} passed, {failed} failed")
    sys.exit(1 if failed or not chosen else 0)
