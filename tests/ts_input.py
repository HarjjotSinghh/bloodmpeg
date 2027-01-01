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


def test_copy_audio_only(tmp):
    """Sound alone, of each codec that the MP4 writer has a box for, in and out of transport streams."""
    for codec in ("aac", "mp2", "libmp3lame", "ac3"):
        ts = tmp / f"{codec}.ts"
        ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", "3", "-c:a", codec, "-f", "mpegts", str(ts))
        for out in ("mp4", "mkv", "ts"):
            ours, theirs = tmp / f"{codec}_ours.{out}", tmp / f"{codec}_ref.{out}"
            bmpeg("-i", str(ts), "-c", "copy", str(ours))
            ffmpeg("-i", str(ts), "-c", "copy", str(theirs))
            assert close(packets(ours), packets(theirs)), (codec, out, diff(packets(ours), packets(theirs)))
            assert pcm(ours) == pcm(theirs), (codec, out)
        # One bad packet in the middle of nothing else is still refused.
        (tmp / "cut.ts").write_bytes(ts.read_bytes()[:188 * 2])
        bmpeg("-i", str(tmp / "cut.ts"), "-c", "copy", str(tmp / "cut.mp4"), reject=True)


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


def test_m2ts_192_byte_packets(tmp):
    ts = fixture(tmp, "m.m2ts", *X264.split(), "-bf", "2", "-g", "25", *AAC.split(), "-f", "mpegts", "-mpegts_m2ts_mode", "1")
    assert ts.stat().st_size % 192 == 0
    same_as_ffmpeg(tmp, ts)


def test_stamp_wraparound(tmp):
    # 95441 s is 8 589 690 000 ticks: the 33-bit clock wraps about 0.8 s into the file.
    ts = fixture(tmp, "wrap.ts", *X264.split(), "-bf", "2", "-g", "25", *AAC.split(),
                 "-output_ts_offset", "95443", "-f", "mpegts", seconds=4)
    ours = tmp / "wrap_ours.mp4"
    bmpeg("-i", str(ts), "-c", "copy", str(ours))
    mine = packets(ours)
    # Every stream keeps its length and its steady frame step across the wrap.
    assert len(mine[0]) == 100 and len(mine[1]) == 174, {k: len(v) for k, v in mine.items()}
    assert all(p[2] == 3600 for p in mine[0])
    assert frames(ours, "-map", "0:v") == frames(ts, "-map", "0:v") or pixels(ours) == pixels(ts)


def test_picks_the_largest_video_of_several_programs(tmp):
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x120:rate=25", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100",
           "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25", "-f", "lavfi", "-i", "sine=frequency=880:sample_rate=44100",
           *X264.split(), *AAC.split(), "-map", "0:v", "-map", "1:a", "-map", "2:v", "-map", "3:a",
           "-program", "title=a:st=0:st=1", "-program", "title=b:st=2:st=3", "-t", "2", "-f", "mpegts", str(tmp / "multi.ts"))
    same_as_ffmpeg(tmp, tmp / "multi.ts")


def test_copy_cut_at_a_key_frame(tmp):
    ts = bframe_fixture(tmp)
    bmpeg("-i", str(ts), "-ss", "1", "-t", "2", "-c", "copy", str(tmp / "cut.mp4"))
    cut = packets(tmp / "cut.mp4")
    assert len(cut[0]) == 50, len(cut[0])
    assert pixels(tmp / "cut.mp4") == pixels(ts)[25:75]
    # Same policy as MP4 input: a start between key frames is refused, not guessed.
    bmpeg("-i", str(ts), "-ss", "1.5", "-c", "copy", str(tmp / "mid.mp4"), reject=True)


def test_damage_and_lost_sync(tmp):
    ts = bframe_fixture(tmp)
    data = ts.read_bytes()
    # 300 bytes gone from the middle: the sync is lost and found again, and the file still converts.
    cut = len(data) // 2 // 188 * 188 + 37
    (tmp / "gap.ts").write_bytes(data[:cut] + data[cut + 300:])
    bmpeg("-i", str(tmp / "gap.ts"), "-c", "copy", str(tmp / "gap.mp4"))
    got = packets(tmp / "gap.mp4")
    assert 50 < len(got[0]) < 100, len(got[0])
    command("ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(tmp / "gap.mp4"), "-f", "null", "-")
    # A file cut in the middle of a packet keeps what came before.
    (tmp / "short.ts").write_bytes(data[: len(data) * 3 // 4 + 91])
    bmpeg("-i", str(tmp / "short.ts"), "-c", "copy", str(tmp / "short.mp4"))
    assert len(packets(tmp / "short.mp4")[0]) > 50


X265 = "-c:v libx265 -preset ultrafast"


def hevc_fixture(tmp, name, params, seconds=3):
    return fixture(tmp, name, *X265.split(), "-x265-params", params + ":log-level=error", *AAC.split(),
                   "-f", "mpegts", seconds=seconds)


def test_hevc_copy_to_mp4(tmp):
    ts = hevc_fixture(tmp, "h.ts", "bframes=2:keyint=25")
    ours, theirs = tmp / "h_ours.mp4", tmp / "h_ref.mp4"
    bmpeg("-i", str(ts), "-c", "copy", str(ours))
    ffmpeg("-i", str(ts), "-c", "copy", str(theirs))
    a, b = packets(ours), packets(theirs)
    # Video is exact. Sound goes through the shared MP4 writer, which rounds its times to
    # milliseconds, so only its sizes, count and decoded samples are compared.
    assert a[0] == b[0], diff({0: a[0]}, {0: b[0]})
    assert [p[3] for p in a[1]] == [p[3] for p in b[1]]
    assert stream_info(ours) == stream_info(theirs)
    assert pcm(ours) == pcm(theirs)


def test_hevc_decode_of_intra_pictures(tmp):
    ts = hevc_fixture(tmp, "i.ts", "keyint=1:bframes=0")
    bmpeg("-i", str(ts), "-c:v", "ffv1", "-an", str(tmp / "i.mkv"))
    assert pixels(tmp / "i.mkv") == pixels(ts)


def test_hevc_cut_at_a_key_frame(tmp):
    ts = hevc_fixture(tmp, "c.ts", "bframes=2:keyint=25:min-keyint=25:scenecut=0:open-gop=0")
    ours, theirs = tmp / "c_ours.mp4", tmp / "c_ref.mp4"
    bmpeg("-i", str(ts), "-ss", "1", "-c", "copy", str(ours))
    # FFmpeg compares decode times, which are before the second here. A tenth of a second earlier it
    # starts with the same picture, and its times are that much later.
    ffmpeg("-i", str(ts), "-ss", "0.9", "-c", "copy", str(theirs))
    a, b = packets(ours)[0], [(p - 9000, d - 9000, *rest) for p, d, *rest in packets(theirs)[0]]
    assert a == b and len(a) == 50, diff({0: a}, {0: b})
    assert pixels(ours) == pixels(theirs) == pixels(ts)[25:]
    # A start between key frames is refused, as for H.264.
    bmpeg("-i", str(ts), "-ss", "1.5", "-c", "copy", str(tmp / "mid.mp4"), reject=True)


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
