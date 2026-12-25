"""Subtitle tracks of MP4, MOV and Matroska: made from files of subtitles, converted, copied and taken
out again, compared with real FFmpeg.

Usage: python3 tests/subs_tracks.py /absolute/path/to/bmpeg [part of a test name]

FFmpeg makes the fixtures and runs every command too. bmpeg runs with an empty PATH. The subtitle tracks
of both outputs must have the same codec, configuration, packets, times, flags and tags. Files of
subtitles must be the same byte for byte.
"""
import functools
import json
import os
import re
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

ENV = {**os.environ, "PATH": "/nonexistent"}
SRT = """1
00:00:00,500 --> 00:00:01,700
one <b>bold</b> <i>it</i> <u>un</u>

2
00:00:01,000 --> 00:00:03,000
two
<font color="#ff0000">red</font> a&b

3
00:00:03,500 --> 00:00:04,000
{\\an8}three

4
00:00:04,000 --> 00:00:05,250
Grüße, 字幕
"""
VTT = """WEBVTT

first
00:00.500 --> 00:01.700 align:start line:0
one <b>bold</b> <c.x>class</c>

00:02.040 --> 00:03.000
two &amp; more
in two lines

00:04.100 --> 00:05.250
<i>Third</i>
"""
ASS = """[Script Info]
ScriptType: v4.00+
PlayResX: 384
PlayResY: 288

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,16,&Hffffff,&Hffffff,&H0,&H0,0,0,0,0,100,100,0,0,1,1,0,2,10,10,10,1
Style: Loud,Verdana,24,&H0000ff,&Hffffff,&H0,&H0,-1,0,0,0,100,100,0,0,1,1,0,8,10,10,10,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.50,0:00:01.70,Default,Ann,0,0,0,,First{\\i1}line{\\i0}, with a comma
Dialogue: 1,0:00:02.04,0:00:03.00,Loud,,0,0,0,,Second\\Nline {\\c&H00FF00&}green
Dialogue: 0,0:00:04.10,0:00:05.25,Default,,5,5,0,,Third
"""


def command(*args):
    return subprocess.check_output([str(a) for a in args], timeout=120)


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", *args)


def bmpeg(*args, reject=""):
    result = subprocess.run([binary, *map(str, args)], env=ENV, stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
    if reject:
        assert result.returncode == 1 and b"bmpeg:" in result.stderr, (args, result.returncode, result.stderr)
        assert reject.encode() in result.stderr, (reject, result.stderr)
        assert not Path(args[-1]).exists(), args
    else:
        assert result.returncode == 0, (list(map(str, args)), result.returncode, result.stderr[-2000:])


def configs(path):
    """The configuration of each subtitle track, without the comment that names the program."""
    out = []
    for s in json.loads(command("ffprobe", "-v", "error", "-of", "json", "-select_streams", "s", "-show_streams", "-show_data", path))["streams"]:
        # Each line has an offset, up to eight groups of hexadecimal digits, two spaces and the text.
        lines = [line.partition(": ")[2].partition("  ")[0] for line in s.get("extradata", "").splitlines()]
        config = re.sub(rb"(?m)^;.*\n", b"", bytes.fromhex("".join(lines)))
        # A copy by FFmpeg has the box with the bit rate twice: the one of the source and a new one.
        first = config.find(b"\0\0\0\x14btrt")
        if first >= 0 and config[first + 20:first + 28] == b"\0\0\0\x14btrt":
            config = config[:first] + config[first + 20:]
        out.append(config)
    return out


def probe(path):
    data = json.loads(command("ffprobe", "-v", "error", "-of", "json", "-show_data_hash", "sha256", "-show_entries",
                              "stream=index,codec_name,codec_tag_string,codec_type,time_base:stream_disposition=default,forced:"
                              "stream_tags:packet=stream_index,pts_time,duration_time,size,data_hash", path))
    own = {"encoder", "duration", "creation_time"}
    streams, known = [], configs(path)
    for s in data["streams"]:
        text = s["codec_type"] == "subtitle"
        one = {"type": s["codec_type"], "codec": s["codec_name"], "marks": s["disposition"], "packets": []}
        if text:
            one["config"], one["tag"], one["base"] = known.pop(0), s["codec_tag_string"], s["time_base"]
            one["tags"] = {k.lower(): v for k, v in s.get("tags", {}).items() if k.lower() not in own}
        streams.append(one)
    for p in data["packets"]:
        s = streams[p["stream_index"]]
        if s["type"] == "subtitle":
            s["packets"].append((round(float(p["pts_time"]) * 1000000), round(float(p.get("duration_time", 0)) * 1000000), int(p["size"]), p["data_hash"]))
        else:
            s["packets"].append(p["data_hash"])
    return streams


def same(ours, theirs, but=()):
    a, b = probe(ours), probe(theirs)
    assert [s["codec"] for s in a] == [s["codec"] for s in b], ([s["codec"] for s in a], [s["codec"] for s in b])
    for i, (x, y) in enumerate(zip(a, b)):
        for key in x:
            if key not in but:
                assert x[key] == y[key], (i, key, x[key], y[key])


def both(tmp, name, *args, but=()):
    """Runs a command with both programs. `name` is the output."""
    ours, theirs = tmp / f"ours-{name}", tmp / f"theirs-{name}"
    ffmpeg(*args, theirs)
    bmpeg(*args, ours)
    if ours.suffix in (".srt", ".vtt", ".ass"):
        # The comment in the head of an ASS file names the program.
        plain = lambda p: re.sub(rb"(?m)^;.*\n", b"", p.read_bytes()) if p.suffix == ".ass" else p.read_bytes()
        assert plain(ours) == plain(theirs), (ours.read_text(), theirs.read_text())
    else:
        same(ours, theirs, but)
    return ours


@functools.cache
def files(tmp):
    """A film without subtitles and files of subtitles."""
    for name, text in (("a.srt", SRT), ("a.vtt", VTT), ("a.ass", ASS)):
        (tmp / name).write_text(text)
    for ext in ("mp4", "mkv"):
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x120:rate=25:duration=6", "-f", "lavfi", "-i", "sine=440:sample_rate=48000:duration=6",
               "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", "25", "-bf", "2", "-c:a", "aac", tmp / f"film.{ext}")
    return tmp


@functools.cache
def with_subs(tmp, ext):
    """A film with two subtitle tracks that have languages, names and flags."""
    files(tmp)
    codec = ["mov_text"] if ext != "mkv" else ["ass", "srt"]
    path = tmp / f"subs.{ext}"
    ffmpeg("-i", tmp / "film.mp4", "-i", tmp / "a.ass", "-i", tmp / "a.srt", "-map", "0", "-map", "1", "-map", "2", "-c", "copy",
           "-c:s:0", codec[0], "-c:s:1", codec[-1], "-metadata:s:s:0", "language=ger", "-metadata:s:s:1", "language=jpn",
           "-metadata:s:s:1", "title=Signs", "-disposition:s:0", "0", "-disposition:s:1", "default+forced", path)
    return path


# ---------------------------------------------------------------- from files of subtitles

def test_file_into_mp4(tmp):
    d = files(tmp)
    for kind in ("srt", "vtt", "ass"):
        both(d, f"{kind}.mp4", "-i", d / "film.mp4", "-i", d / f"a.{kind}", "-c", "copy", "-c:s", "mov_text")


def test_file_into_mov(tmp):
    d = files(tmp)
    for kind in ("srt", "ass"):
        both(d, f"{kind}.mov", "-i", d / "film.mp4", "-i", d / f"a.{kind}", "-c", "copy", "-c:s", "mov_text")


def test_file_into_mkv(tmp):
    d = files(tmp)
    for kind in ("srt", "vtt", "ass"):
        for codec in ("srt", "ass", "webvtt", "copy"):
            both(d, f"{kind}-{codec}.mkv", "-i", d / "film.mkv", "-i", d / f"a.{kind}", "-c", "copy", "-c:s", codec)


def test_webvtt_names_and_settings(tmp):
    d = files(tmp)
    ours = both(d, "names.mkv", "-i", d / "a.vtt", "-c", "copy")
    for path in (ours, d / "theirs-names.mkv"):
        data = path.read_bytes()
        assert b"first\nalign:start line:0\none" in data and b"\n\ntwo &amp; more" in data, path
    both(d, "again.mkv", "-i", ours, "-c", "copy")
    assert b"first\nalign:start line:0\none" in (d / "ours-again.mkv").read_bytes()
    # Without a codec FFmpeg writes the cues anew and drops their names and settings, which we keep.
    both(d, "names.vtt", "-i", ours, "-c:s", "copy")


def test_maps_languages_and_flags(tmp):
    d = files(tmp)
    two = ["-i", d / "film.mp4", "-i", d / "a.srt", "-i", d / "a.vtt", "-map", "0:v", "-map", "0:a", "-map", "2", "-map", "1:0", "-c:v", "copy", "-c:a", "copy"]
    names = ["-metadata:s:s:0", "language=fre", "-metadata:s:s:1", "language=ger", "-metadata:s:s:1", "title=Deutsch"]
    both(d, "two.mp4", *two, "-c:s", "mov_text", *names)
    both(d, "two.mkv", *two, "-c:s", "srt", *names, "-metadata:s:s:1", "note=kept")
    both(d, "marks.mp4", *two, "-c:s", "mov_text", *names, "-disposition:s:1", "default")
    both(d, "marks.mkv", *two, "-c:s", "ass", *names, "-disposition:s:1", "default+forced")
    both(d, "forced.mkv", "-i", d / "a.srt", "-c:s", "srt", "-disposition:s:0", "forced")


def test_only_subtitles(tmp):
    d = files(tmp)
    both(d, "only.mp4", "-i", d / "a.srt", "-c:s", "mov_text")
    both(d, "only.mkv", "-i", d / "a.srt")
    both(d, "only.mov", "-i", d / "a.vtt", "-c:s", "mov_text", "-metadata:s:s:0", "language=eng")


def test_windows(tmp):
    d = files(tmp)
    both(d, "window.mkv", "-i", d / "a.srt", "-ss", "1", "-t", "2.6", "-c:s", "srt")
    both(d, "window.mp4", "-i", d / "a.srt", "-ss", "1", "-t", "2.6", "-c:s", "mov_text")
    both(d, "window.srt", "-i", with_subs(d, "mkv"), "-map", "0:s:1", "-ss", "1", "-to", "3.6", "-c:s", "srt")


# ---------------------------------------------------------------- from films

def test_copy_between_mp4_and_mov(tmp):
    d = files(tmp)
    for a, b in (("mp4", "mp4"), ("mp4", "mov"), ("mov", "mov"), ("mov", "mp4")):
        both(d, f"{a}-{b}.{b}", "-i", with_subs(d, a), "-map", "0", "-c", "copy")
        both(d, f"{a}-{b}-one.{b}", "-i", with_subs(d, a), "-map", "0:v", "-map", "0:s:1", "-c", "copy")
        both(d, f"{a}-{b}-none.{b}", "-i", with_subs(d, a), "-c", "copy")


def test_mp4_into_mkv(tmp):
    d = files(tmp)
    for codec in ("srt", "ass", "webvtt"):
        both(d, f"from-mp4-{codec}.mkv", "-i", with_subs(d, "mp4"), "-map", "0", "-c", "copy", "-c:s", codec, but=("tags",))


def test_mkv_into_mp4(tmp):
    d = files(tmp)
    for ext in ("mp4", "mov"):
        both(d, f"from-mkv.{ext}", "-i", with_subs(d, "mkv"), "-map", "0", "-c", "copy", "-c:s", "mov_text")


def test_mkv_changes_codec(tmp):
    d = files(tmp)
    both(d, "changed.mkv", "-i", with_subs(d, "mkv"), "-map", "0", "-c", "copy", "-c:s:0", "srt", "-c:s:1", "webvtt", "-metadata:s:s:0", "title=New")


def test_out_of_films(tmp):
    d = files(tmp)
    for source in ("mp4", "mov", "mkv"):
        for n in (0, 1):
            for ext in ("srt", "vtt", "ass"):
                both(d, f"{source}-{n}.{ext}", "-i", with_subs(d, source), "-map", f"0:s:{n}")
    both(d, "first.srt", "-i", with_subs(d, "mp4"))


def test_sn(tmp):
    d = files(tmp)
    both(d, "sn.mp4", "-i", d / "film.mp4", "-i", d / "a.srt", "-c", "copy", "-sn")
    both(d, "sn.mkv", "-i", with_subs(d, "mkv"), "-c", "copy", "-sn")


def test_round_trip(tmp):
    d = files(tmp)
    bmpeg("-i", d / "film.mp4", "-i", d / "a.srt", "-c", "copy", "-c:s", "mov_text", d / "trip.mp4")
    bmpeg("-i", d / "trip.mp4", d / "trip.srt")
    ffmpeg("-i", d / "trip.mp4", d / "trip-ffmpeg.srt")
    assert (d / "trip.srt").read_bytes() == (d / "trip-ffmpeg.srt").read_bytes()


# ---------------------------------------------------------------- refusals

def test_refusals(tmp):
    d = files(tmp)
    film, srt = ["-i", d / "film.mp4"], ["-i", d / "a.srt"]
    bmpeg(*film, *srt, "-c", "copy", "-c:s", "nonsense", d / "x.mp4", reject="unknown subtitle codec")
    bmpeg(*film, *srt, "-c", "copy", "-c:s", "srt", d / "x.mp4", reject="does not fit")
    bmpeg(*film, *srt, "-map", "0", "-map", "1", "-c", "copy", d / "x.mp4", reject="does not fit")
    bmpeg("-i", with_subs(d, "mp4"), "-map", "0", "-c", "copy", d / "x.mkv", reject="does not fit")
    bmpeg("-i", with_subs(d, "mp4"), "-map", "0:s:5", "-c:s", "srt", d / "x.srt", reject="matches no subtitle")
    bmpeg("-i", with_subs(d, "mp4"), "-map", "0:s", d / "x.srt", reject="one track")
    bmpeg(*film, d / "x.srt", reject="no subtitle track")
    bmpeg(*film, *srt, "-c:v", "copy", "-c:a", "copy", "-c:s", "mov_text", "-disposition:s:0", "dub", d / "x.mp4", reject="disposition")
    bmpeg(*film, *srt, "-c", "copy", "-c:s", "mov_text", "-movflags", "+empty_moov+frag_every_frame", d / "x.mp4", reject="fragmented")
    bmpeg(*film, *srt, "-c", "copy", "-c:s", "mov_text", "-metadata:s:s:0", "language=Klingon", d / "x.mp4", reject="language")
    assert not list(d.glob("*.tmp.*")), list(d.glob("*.tmp.*"))


def test_damaged_input(tmp):
    d = files(tmp)
    for ext, out in (("mp4", "srt"), ("mp4", "mkv"), ("mkv", "mp4"), ("mov", "ass")):
        data = with_subs(d, ext).read_bytes()
        # The boxes that describe the tracks are at the end of an MP4 and near the start of Matroska.
        first = data.rfind(b"moov") if ext != "mkv" else 40
        span = len(data) - first if ext != "mkv" else 2500
        for i in range(60):
            at = first + i * 127 % span
            (d / f"bad.{ext}").write_bytes(data[:at] + bytes([data[at] ^ (1 << i % 8)]) + data[at + 1:])
            made = d / f"bad-{ext}-{i}.{out}"
            codec = [] if out in ("srt", "ass") else ["-map", "0", "-c", "copy", "-c:s", "mov_text" if out == "mp4" else "srt"]
            result = subprocess.run([binary, "-i", d / f"bad.{ext}", *codec, made], env=ENV, capture_output=True, timeout=60)
            assert result.returncode in (0, 1), (ext, at, result.returncode, result.stderr[-500:])
            assert made.exists() == (result.returncode == 0), (ext, at)
    for text in ("", "garbage", "1\n00:00:09,000 --> bad\nx\n", "WEBVTT\n\nbad --> worse\nx\n"):
        (d / "bad.srt").write_text(text)
        result = subprocess.run([binary, "-i", d / "film.mp4", "-i", d / "bad.srt", "-c", "copy", "-c:s", "mov_text", d / "bad-text.mp4"], env=ENV, capture_output=True)
        assert result.returncode in (0, 1), (text, result.stderr)
        (d / "bad-text.mp4").unlink(missing_ok=True)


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
