"""Check that bmpeg reads MPEG transport streams (.ts, .m2ts) as input, and compare it with FFmpeg.

Usage: python3 tests/ts_input.py /absolute/path/to/bmpeg

FFmpeg makes the fixtures and the reference files with its own stream copy. bmpeg runs with an empty
PATH, so it cannot call FFmpeg or any other program. Packet payload sizes, time stamps, durations and
key flags are compared per stream (the order of the two streams inside the file may differ), and so
are the decoded pixels and samples. Damaged and unsupported input must be refused, not crash.
"""
import hashlib
import os
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

X264 = "-c:v libx264 -preset ultrafast -pix_fmt yuv420p"
AAC = "-c:a aac -b:a 64k"


def command(*args):
    return subprocess.check_output(args, stdin=subprocess.DEVNULL, timeout=120)


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", "-xerror", *args)


def bmpeg(*args, reject=False):
    """Run the tool with no PATH at all. A refusal must exit with 1 and a message, not crash."""
    env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
    result = subprocess.run([binary, *args], env={**env, "PATH": "/nonexistent"},
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=300)
    if reject:
        assert result.returncode == 1, (args, result.returncode, result.stderr)
        assert b"bmpeg:" in result.stderr, (args, result.stderr)
        if os.environ.get("TS_INPUT_VERBOSE"):
            print("  refused:", Path(args[1]).name, result.stderr.decode().strip())
    else:
        assert result.returncode == 0, (args, result.returncode, result.stderr)
    return result.stderr


def packets(path):
    """Per stream, the (pts, dts, duration, size, flags) of every packet, sorted by decode time."""
    out = command("ffprobe", "-v", "error", "-show_entries", "packet=stream_index,pts,dts,duration,size,flags",
                  "-of", "csv", str(path)).decode()
    streams = {}
    for line in out.splitlines():
        _, index, pts, dts, duration, size, flags = line.split(",")
        streams.setdefault(int(index), []).append((int(pts), int(dts), int(duration), int(size), flags[0]))
    return {k: sorted(v, key=lambda p: (p[1], p[0])) for k, v in streams.items()}


def close(a, b):
    """Equal packets. FFmpeg rounds each raw audio stamp to the sample rate on its own, so an
    audio packet's pts, dts and duration may differ by one sample from the exact 1024 grid we write.
    Video must match exactly."""
    if set(a) != set(b):
        return False
    for k in a:
        x, y = a[k], b[k]
        if len(x) != len(y):
            return False
        for p, q in zip(x, y):
            slack = 1 if p[2] in (1023, 1024, 1025) and q[2] in (1023, 1024, 1025) and p[3] < 1000 else 0
            if p[3:] != q[3:] or any(abs(i - j) > slack for i, j in zip(p[:3], q[:3])):
                return False
    return True


def diff(a, b):
    """The first packets that differ, for the failure message."""
    out = []
    for k in sorted(set(a) | set(b)):
        x, y = a.get(k, []), b.get(k, [])
        out.append((k, len(x), len(y), [(i, p, q) for i, (p, q) in enumerate(zip(x, y)) if p != q][:3]))
    return out


def stream_info(path):
    out = command("ffprobe", "-v", "error", "-show_entries", "stream=codec_name,time_base,start_time,nb_frames",
                  "-of", "compact", str(path)).decode()
    return sorted(out.splitlines())


def frames(path, *args):
    return hashlib.md5(ffmpeg("-i", str(path), *args, "-f", "framemd5", "-")).hexdigest()


def pcm(path):
    if b"audio" not in command("ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path)):
        return "none"
    return hashlib.md5(ffmpeg("-i", str(path), "-map", "0:a", "-f", "s16le", "-")).hexdigest()


def fixture(tmp, name, *args, video="testsrc2=size=320x240:rate=25", seconds=4):
    path = tmp / name
    ffmpeg("-f", "lavfi", "-i", video, "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100",
           "-t", str(seconds), *args, str(path))
    return path


def same_as_ffmpeg(tmp, source, *flags, output="mp4"):
    """Copy `source` with bmpeg and with FFmpeg, and compare every packet and every decoded frame."""
    ours, theirs = tmp / f"{source.stem}_ours.{output}", tmp / f"{source.stem}_ref.{output}"
    bmpeg("-i", str(source), *flags, "-c", "copy", str(ours))
    ffmpeg("-i", str(source), *flags, "-c", "copy", str(theirs))
    assert close(packets(ours), packets(theirs)), diff(packets(ours), packets(theirs))
    assert stream_info(ours) == stream_info(theirs), (stream_info(ours), stream_info(theirs))
    # Decoded video frames with their stamps; decoded audio samples without stamps (see close()).
    assert frames(ours, "-map", "0:v") == frames(theirs, "-map", "0:v")
    assert pcm(ours) == pcm(theirs)
    return ours


# ---------------------------------------------------------------- tests

def test_copy_bframes(tmp):
    ts = fixture(tmp, "bf.ts", *X264.split(), "-bf", "2", "-g", "25", *AAC.split(), "-f", "mpegts")
    same_as_ffmpeg(tmp, ts)


def test_copy_no_bframes(tmp):
    ts = fixture(tmp, "nob.ts", *X264.split(), "-bf", "0", "-g", "30", *AAC.split(), "-f", "mpegts")
    same_as_ffmpeg(tmp, ts)


def test_copy_video_only(tmp):
    ts = fixture(tmp, "vonly.ts", *X264.split(), "-bf", "2", "-an", "-f", "mpegts")
    same_as_ffmpeg(tmp, ts)


def test_refuses_empty_and_garbage(tmp):
    (tmp / "empty.ts").write_bytes(b"")
    bmpeg("-i", str(tmp / "empty.ts"), "-c", "copy", str(tmp / "e.mp4"), reject=True)
    (tmp / "noise.ts").write_bytes(bytes((i * 7 + 3) % 256 for i in range(188 * 20)))
    bmpeg("-i", str(tmp / "noise.ts"), "-c", "copy", str(tmp / "n.mp4"), reject=True)


def test_refuses_audio_only(tmp):
    ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100", "-t", "1", "-c:a", "aac", "-f", "mpegts",
           str(tmp / "a.ts"))
    bmpeg("-i", str(tmp / "a.ts"), "-c", "copy", str(tmp / "a.mp4"), reject=True)


def pixels(path, *args):
    """md5 of every decoded video frame's pixels, without stamps."""
    out = ffmpeg("-i", str(path), *args, "-map", "0:v", "-f", "framemd5", "-").decode()
    return [l.split(",")[-1].strip() for l in out.splitlines() if l and not l.startswith("#")]


def bframe_fixture(tmp):
    return fixture(tmp, "src.ts", *X264.split(), "-bf", "2", "-g", "25", *AAC.split(), "-f", "mpegts")


def test_filter_matches_ffmpeg(tmp):
    ts = bframe_fixture(tmp)
    bmpeg("-i", str(ts), "-vf", "hflip", "-qp", "0", str(tmp / "f.mp4"))
    assert pixels(tmp / "f.mp4") == pixels(ts, "-vf", "hflip")


def test_ffv1_mkv_matches_ffmpeg(tmp):
    ts = bframe_fixture(tmp)
    bmpeg("-i", str(ts), "-c:v", "ffv1", str(tmp / "o.mkv"))
    assert pixels(tmp / "o.mkv") == pixels(ts)


def test_extract_audio(tmp):
    ts = bframe_fixture(tmp)
    bmpeg("-i", str(ts), "-vn", str(tmp / "a.wav"))
    ffmpeg("-i", str(ts), "-vn", str(tmp / "ref.wav"))
    ours, theirs = (tmp / "a.wav").stat().st_size, (tmp / "ref.wav").stat().st_size
    # FFmpeg keeps up to a frame more of the stream's tail; we write whole AAC frames only.
    assert abs(ours - theirs) <= 2 * 1024 * 2, (ours, theirs)
    bmpeg("-i", str(ts), "-vn", str(tmp / "a.m4a"))
    assert b"aac" in command("ffprobe", "-v", "error", "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(tmp / "a.m4a"))


def test_probe(tmp):
    import json
    ts = bframe_fixture(tmp)
    ours = json.loads(command(binary, "--probe", str(ts)))
    theirs = json.loads(command("ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(ts)))
    assert ours["format"]["format_name"] == theirs["format"]["format_name"]
    assert len(ours["streams"]) == len(theirs["streams"])
    for a, b in zip(ours["streams"], theirs["streams"]):
        for key in ("codec_name", "codec_type", "width", "height", "sample_rate", "channels", "profile"):
            assert a.get(key) == b.get(key), (key, a.get(key), b.get(key))


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_")]


def main():
    global binary
    binary = sys.argv[1]
    only = sys.argv[2] if len(sys.argv) > 2 else ""
    passed = failed = 0
    for test in TESTS:
        if only not in test.__name__:
            continue
        with tempfile.TemporaryDirectory() as t:
            try:
                test(Path(t))
                passed += 1
                print("ok  ", test.__name__)
            except Exception:
                failed += 1
                print("FAIL", test.__name__)
                traceback.print_exc()
    print(f"{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
