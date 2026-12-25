"""What copies of Matroska files keep: attachments, the display size, WebVTT settings and the packets of
files whose writer did not finish, compared with real FFmpeg.

Usage: python3 tests/mkv_keep.py /absolute/path/to/bmpeg [part of a test name]

FFmpeg makes the fixtures and copies them too. bmpeg runs with an empty PATH.
"""
import functools
import json
import os
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

ENV = {**os.environ, "PATH": "/nonexistent"}


def command(*args):
    return subprocess.check_output([str(a) for a in args], timeout=120)


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", *args)


def bmpeg(*args, reject=""):
    result = subprocess.run([binary, *map(str, args)], env=ENV, stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
    if reject:
        assert result.returncode == 1 and reject.encode() in result.stderr, (list(map(str, args)), result.returncode, result.stderr[-500:])
        assert not Path(args[-1]).exists(), args
    else:
        assert result.returncode == 0, (list(map(str, args)), result.returncode, result.stderr[-2000:])


def streams(path):
    data = json.loads(command("ffprobe", "-v", "error", "-of", "json", "-show_streams", "-show_data_hash", "md5", path))["streams"]
    return [{**{k: s.get(k) for k in ("codec_type", "codec_name", "width", "height", "sample_aspect_ratio", "display_aspect_ratio", "extradata_hash")},
             "tags": {k.lower(): v for k, v in s.get("tags", {}).items() if k.lower() not in ("encoder", "duration")}} for s in data]


def packets(path, kinds="va"):
    data = json.loads(command("ffprobe", "-v", "error", "-of", "json", "-show_packets", "-show_data_hash", "md5", path)) if path.exists() else {"packets": []}
    return [(p["codec_type"], p.get("pts_time"), p["size"], p["data_hash"]) for p in data["packets"] if p["codec_type"][0] in kinds]


def film(tmp, name, *more, codec=("libx264", "-preset", "ultrafast")):
    path = tmp / name
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x120:rate=25:duration=3", "-f", "lavfi", "-i", "sine=440:sample_rate=48000:duration=3",
           "-c:v", *codec, "-pix_fmt", "yuv420p", "-g", "25", "-c:a", "aac", *more, path)
    return path


def both(tmp, source, name, *args):
    ours, theirs = tmp / f"ours-{name}", tmp / f"theirs-{name}"
    ffmpeg("-i", source, *args, theirs)
    bmpeg("-i", source, *args, ours)
    assert streams(ours) == streams(theirs), (name, streams(ours), streams(theirs))
    return ours, theirs


@functools.cache
def attached(tmp):
    """A film with a font and a cover."""
    (tmp / "font.ttf").write_bytes(b"\0\1\0\0" + bytes(range(256)) * 20)
    ffmpeg("-f", "lavfi", "-i", "color=red:size=32x32", "-frames:v", "1", tmp / "cover.png")
    path = tmp / "attached.mkv"
    ffmpeg("-i", film(tmp, "plain.mkv"), "-map", "0", "-c", "copy", "-attach", tmp / "font.ttf", "-metadata:s:t:0", "mimetype=application/x-truetype-font",
           "-attach", tmp / "cover.png", "-metadata:s:t:1", "mimetype=image/png", path)
    return path


def test_attachments(tmp):
    source = attached(tmp)
    ours, _ = both(tmp, source, "all.mkv", "-map", "0", "-c", "copy")
    both(tmp, source, "plain.mkv", "-c", "copy")
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-dump_attachment:t:0", str(tmp / "out.ttf"), "-i", str(ours)], capture_output=True)
    assert (tmp / "out.ttf").read_bytes() == (tmp / "font.ttf").read_bytes()


def test_damaged_attachments(tmp):
    data = attached(tmp).read_bytes()
    at = data.index(b"font.ttf")
    for n, change in enumerate((b"\xff" * 8, b"\0" * 8)):
        # The size of the name, and then the size of the data after the type.
        bad = tmp / f"bad{n}.mkv"
        bad.write_bytes(data[:at - 1] + change + data[at + 7:])
        out = tmp / f"bad-out{n}.mkv"
        r = subprocess.run([binary, "-i", str(bad), "-map", "0", "-c", "copy", str(out)], env=ENV, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        assert r.returncode in (0, 1) and (r.returncode == 0) == out.exists(), (n, r.returncode, r.stderr[-300:])
        assert r.returncode == 0 or b"bmpeg:" in r.stderr, r.stderr[-300:]


def test_display_size(tmp):
    for name, codec in (("h264", ("libx264", "-preset", "ultrafast")), ("hevc", ("libx265", "-preset", "ultrafast", "-x265-params", "log-level=none"))):
        for ext in ("mkv", "mp4"):
            source = film(tmp, f"{name}.{ext}", "-vf", "setsar=4/3", codec=codec)
            ours, _ = both(tmp, source, f"{name}-{ext}.mkv", "-c", "copy")
            assert streams(ours)[0]["display_aspect_ratio"] == "16:9", streams(ours)[0]


def test_unfinished(tmp):
    """A file that is still being written has unknown sizes and may end anywhere."""
    live = tmp / "live.mkv"
    live.write_bytes(ffmpeg("-i", film(tmp, "whole.mkv"), "-c", "copy", "-f", "matroska", "-live", "1", "-"))
    size = live.stat().st_size
    for n, cut in enumerate((size, size - 1, size * 2 // 3, size // 2)):
        part = tmp / f"part{n}.mkv"
        part.write_bytes(live.read_bytes()[:cut])
        ours, theirs = tmp / f"ours{n}.mkv", tmp / f"theirs{n}.mkv"
        ffmpeg("-i", part, "-c", "copy", theirs)
        bmpeg("-i", part, "-c", "copy", ours)
        for kind in "va":
            a, b = packets(ours, kind), packets(theirs, kind)
            assert a == b, (n, kind, len(a), len(b), a[-3:], b[-3:])


def element(number, body):
    return bytes.fromhex(number) + (0x10000000 | len(body)).to_bytes(4, "big") + body


def with_settings(path, more):
    """A Matroska file with one WebVTT cue. Its settings and its name are in a block addition."""
    head = element("1A45DFA3", element("4282", b"matroska") + element("4287", b"\4") + element("4285", b"\2"))
    info = element("1549A966", element("2AD7B1", (1000000).to_bytes(4, "big")) + element("4D80", b"test") + element("5741", b"test"))
    track = element("1654AE6B", element("AE", element("D7", b"\1") + element("73C5", b"\1") + element("83", b"\x11") + element("86", b"S_TEXT/WEBVTT")
                                         + element("63A2", b"WEBVTT\n")))
    group = element("A0", element("A1", b"\x81\0\0\0" + b"Hello <b>you</b>") + element("9B", (1500).to_bytes(2, "big")) + more)
    path.write_bytes(head + element("18538067", info + track + element("1F43B675", element("E7", (500).to_bytes(2, "big")) + group)))


def test_webvtt_settings(tmp):
    text = b"align:start line:0\nfirst\nNOTE hidden"
    cases = {"one": element("75A1", element("A6", element("EE", b"\1") + element("A5", text))), "plain": b"",
             "other": element("75A1", element("A6", element("EE", b"\4") + element("A5", b"x")) + element("A6", element("A5", text)))}
    for name, more in cases.items():
        source, out = tmp / f"{name}.mkv", tmp / f"{name}.vtt"
        with_settings(source, more)
        bmpeg("-i", source, out)
        head = "" if name == "plain" else "first\n"
        tail = "" if name == "plain" else " align:start line:0"
        assert out.read_text() == f"WEBVTT\n\n{head}00:00.500 --> 00:02.000{tail}\nHello <b>you</b>\n", (name, out.read_text())


def test_damaged_settings(tmp):
    good = element("75A1", element("A6", element("EE", b"\1") + element("A5", b"line:0\nid")))
    for n, more in enumerate((good[:-4], good[:6] + b"\xff" * 6 + good[12:], element("75A1", b"\xa6"), element("75A1", element("A6", element("A5", b"\xff\xfe"))))):
        source, out = tmp / f"d{n}.mkv", tmp / f"d{n}.vtt"
        with_settings(source, more)
        r = subprocess.run([binary, "-i", str(source), str(out)], env=ENV, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        assert r.returncode in (0, 1) and (r.returncode == 0) == out.exists(), (n, r.returncode, r.stderr[-300:])
        assert r.returncode == 0 or b"bmpeg:" in r.stderr, r.stderr[-300:]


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
