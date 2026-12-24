"""Subtitles, chapters, tags and languages of Matroska files, compared with real FFmpeg.

Usage: python3 tests/mkv_subtitles.py /absolute/path/to/bmpeg [part of a test name]

FFmpeg makes the fixtures and the reference files with its own stream copy. bmpeg runs with an empty
PATH. Subtitle files must be the same byte for byte, apart from what a comment below says.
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
SRT = """1
00:00:00,500 --> 00:00:01,700
First line
<i>second</i> line, with a comma

2
00:00:02,040 --> 00:00:03,000
Grüße, 字幕

3
00:00:04,100 --> 00:00:05,250
{\\an8}Last & done
"""
VTT = """WEBVTT

intro
00:00.500 --> 00:01.700 align:left position:10%
First <b>cue</b>

00:02.040 --> 00:03.000
Second cue
in two lines

00:04.100 --> 00:05.250
Third
"""
ASS = """[Script Info]
ScriptType: v4.00+
PlayResX: 320
PlayResY: 240

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,16,&Hffffff,&Hffffff,&H0,&H0,0,0,0,0,100,100,0,0,1,1,0,2,10,10,10,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.50,0:00:01.70,Default,Ann,0,0,0,,First{\\i1}line{\\i0}, with a comma
Dialogue: 1,0:00:02.04,0:00:03.00,Default,,0,0,0,,Second\\Nline
Dialogue: 0,0:00:04.10,0:00:05.25,Default,,5,5,0,,Third
"""
CHAPTERS = """;FFMETADATA1
title=The whole film
artist=Somebody
[CHAPTER]
TIMEBASE=1/1000
START=0
END=2000
title=Opening
[CHAPTER]
TIMEBASE=1/1000
START=2000
END=6000
title=Ending; ünicode
"""


def command(*args):
    return subprocess.check_output([str(a) for a in args], timeout=120)


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", "-xerror", *args)


def bmpeg(*args, reject=""):
    result = subprocess.run([binary, *map(str, args)], env=ENV, stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
    if reject:
        assert result.returncode == 1 and b"bmpeg:" in result.stderr, (args, result.returncode, result.stderr)
        assert reject.encode() in result.stderr, (reject, result.stderr)
        assert not Path(args[-1]).exists(), args
    else:
        assert result.returncode == 0, (args, result.returncode, result.stderr[-2000:])


def probe(path):
    """Streams with their tags and packets, chapters and file tags, without what each writer adds."""
    data = json.loads(command("ffprobe", "-v", "error", "-of", "json", "-show_data_hash", "sha256", "-show_chapters", "-show_entries",
                              "format_tags:stream=index,codec_name,codec_type,extradata_hash:stream_disposition=default,forced:"
                              "stream_tags:packet=stream_index,pts_time,duration_time,size,flags,data_hash", path))
    own = {"encoder", "duration", "creation_time"}
    clean = lambda tags: {k.lower(): v for k, v in tags.items() if k.lower() not in own}
    streams = [{"codec": s["codec_name"], "type": s["codec_type"], "config": s.get("extradata_hash"), "marks": s["disposition"],
                "tags": clean(s.get("tags", {})), "packets": []} for s in data["streams"]]
    for p in data["packets"]:
        streams[p["stream_index"]]["packets"].append(
            (round(float(p["pts_time"]) * 1000), round(float(p.get("duration_time", 0)) * 1000), int(p["size"]), p["flags"][0], p["data_hash"]))
    chapters = [(c["start_time"], c["end_time"], c.get("tags", {})) for c in data["chapters"]]
    return streams, chapters, clean(data["format"].get("tags", {}))


def same(ours, theirs):
    (a, chapters_a, tags_a), (b, chapters_b, tags_b) = probe(ours), probe(theirs)
    assert len(a) == len(b), ([s["codec"] for s in a], [s["codec"] for s in b])
    for i, (x, y) in enumerate(zip(a, b)):
        # The durations of the last sound frames are not compared: Matroska stores few of them.
        for s in (x, y):
            if s["type"] != "subtitle":
                s["packets"] = [(p[0], *p[2:]) for p in s["packets"]]
        assert {k: v for k, v in x.items() if k != "packets"} == {k: v for k, v in y.items() if k != "packets"}, (i, x, y)
        bad = [(p, q) for p, q in zip(x["packets"], y["packets"]) if abs(p[0] - q[0]) > (x["type"] == "audio") or p[1:] != q[1:]]
        assert len(x["packets"]) == len(y["packets"]) and not bad, (i, len(x["packets"]), len(y["packets"]), bad[:3])
    assert chapters_a == chapters_b, (chapters_a, chapters_b)
    assert tags_a == tags_b, (tags_a, tags_b)


@functools.cache
def film(tmp):
    """Video, two sound tracks and three subtitle tracks with names, languages, chapters and tags."""
    for name, text in (("a.srt", SRT), ("a.vtt", VTT), ("a.ass", ASS), ("a.txt", CHAPTERS)):
        (tmp / name).write_text(text)
    path = tmp / "film.mkv"
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=6", "-f", "lavfi", "-i", "sine=440:sample_rate=48000:duration=6",
           "-i", tmp / "a.srt", "-i", tmp / "a.vtt", "-i", tmp / "a.ass", "-i", tmp / "a.txt", "-map", "0", "-map", "1", "-map", "1",
           "-map", "2", "-map", "3", "-map", "4", "-map_metadata", "5", "-map_chapters", "5", "-c:v", "libx264", "-preset", "ultrafast",
           "-pix_fmt", "yuv420p", "-g", "25", "-bf", "2", "-c:a:0", "ac3", "-c:a:1", "mp2", "-c:s", "copy",
           "-metadata:s:a:0", "language=ger", "-metadata:s:a:1", "language=fre", "-metadata:s:a:1", "title=Commentary",
           "-metadata:s:s:0", "language=eng", "-metadata:s:s:1", "language=jpn", "-metadata:s:s:2", "title=Styled",
           "-disposition:s:1", "forced", "-disposition:a:0", "default", path)
    return path


# ---------------------------------------------------------------- tests

def test_copy_keeps_everything(tmp):
    for name, flags in (("all", ["-map", "0"]), ("default", []), ("chosen", ["-map", "0:v", "-map", "0:a:1", "-map", "0:s:2", "-map", "0:s:0"]),
                        ("none", ["-map", "0:v", "-map", "0:s?"]), ("silent", ["-sn"])):
        ours, theirs = tmp / f"{name}-ours.mkv", tmp / f"{name}-theirs.mkv"
        bmpeg("-i", film(tmp), *flags, "-c", "copy", ours)
        ffmpeg("-i", film(tmp), *flags, "-c", "copy", theirs)
        same(ours, theirs)


def test_cut_moves_subtitles_and_chapters(tmp):
    ours, theirs = tmp / "cut-ours.mkv", tmp / "cut-theirs.mkv"
    bmpeg("-i", film(tmp), "-map", "0", "-ss", "2", "-t", "3", "-c", "copy", ours)
    ffmpeg("-ss", "2", "-i", film(tmp), "-map", "0", "-t", "3", "-c", "copy", theirs)
    a, b = probe(ours), probe(theirs)
    texts = [[[p[4] for p in s["packets"]] for s in side[0] if s["type"] == "subtitle"] for side in (a, b)]
    assert texts[0] == texts[1] and all(len(t) == 2 for t in texts[0]), texts
    assert [s["packets"][0][0] for s in a[0] if s["type"] == "subtitle"] == [40, 40, 40], a[0]
    assert a[1] == b[1] and a[1][-1][2] == {"title": "Ending; ünicode"}, (a[1], b[1])


def test_extract(tmp):
    for number, ext in ((0, "srt"), (1, "vtt"), (2, "ass")):
        ours, theirs = tmp / f"ours.{ext}", tmp / f"theirs.{ext}"
        bmpeg("-i", film(tmp), "-map", f"0:s:{number}", "-c", "copy", ours)
        ffmpeg("-i", film(tmp), "-map", f"0:s:{number}", "-c", "copy", theirs)
        a, b = ours.read_bytes(), theirs.read_bytes()
        if ext == "vtt":
            # FFmpeg leaves out the hours when they are zero; both forms are WebVTT.
            a = a.replace(b"00:00:0", b"00:0")
        assert a.split() == b.split() if ext == "vtt" else a == b, (ext, a, b)
    # The first subtitle track is the default, and SubRip and WebVTT turn into each other.
    bmpeg("-i", film(tmp), tmp / "first.srt")
    assert (tmp / "first.srt").read_bytes() == (tmp / "ours.srt").read_bytes()
    bmpeg("-i", film(tmp), "-map", "0:s:1", tmp / "turned.srt")
    assert "00:00:02,040 --> 00:00:03,000\nSecond cue\nin two lines" in (tmp / "turned.srt").read_text().replace("\r", "")


def test_refusals(tmp):
    bmpeg("-i", film(tmp), "-map", "0:s:7", "-c", "copy", tmp / "x.srt", reject="bmpeg")
    bmpeg("-i", film(tmp), "-map", "0:s:2", "-c", "copy", tmp / "x.vtt", reject="bmpeg")
    bmpeg("-i", film(tmp), "-map", "0", "-c", "copy", tmp / "x.ts", reject="bmpeg")
    data = film(tmp).read_bytes()
    for i in range(80):
        at = 40 + i * 53 % 4000
        (tmp / "bad.mkv").write_bytes(data[:at] + bytes([data[at] ^ (1 << i % 8)]) + data[at + 1:])
        out = tmp / f"bad-{i}.mkv"
        result = subprocess.run([binary, "-i", tmp / "bad.mkv", "-map", "0", "-c", "copy", out], env=ENV, capture_output=True, timeout=60)
        assert result.returncode in (0, 1), (at, result.returncode, result.stderr[-500:])
        assert out.exists() == (result.returncode == 0), at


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
