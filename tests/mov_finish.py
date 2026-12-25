"""What -movflags, -metadata:s and the timecode of the source do to MP4, MOV and M4A files, compared
with real FFmpeg.

Usage: python3 tests/mov_finish.py /absolute/path/to/bmpeg [part of a test name]

FFmpeg makes the fixtures and runs every command too. bmpeg runs with an empty PATH. Both outputs must
have the same streams, tags, chapters and packets, and the same number of fragments.
"""
import json
import os
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

ENV = {**os.environ, "PATH": "/nonexistent"}
FIELDS = ("codec_name", "codec_type", "codec_tag_string", "profile", "width", "height", "sample_rate", "channels", "time_base",
          "start_time", "r_frame_rate", "extradata_hash", "disposition")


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
    assert not list(Path(args[-1]).parent.glob("*.tmp.*")), "a temporary file stayed behind"
    return result.stdout


def probe(path):
    data = json.loads(command("ffprobe", "-v", "error", "-of", "json", "-show_data_hash", "md5", "-show_format", "-show_streams",
                              "-show_chapters", "-show_packets", path))
    tags = lambda d: {k: v for k, v in d.get("tags", {}).items() if k not in ("encoder", "creation_time", "vendor_id")}
    streams = [{**{k: s.get(k) for k in FIELDS}, "tags": tags(s)} for s in data["streams"]]
    # FFmpeg adds two bytes of padding to the description of a timecode.
    for s in streams:
        if s["codec_tag_string"] == "tmcd":
            del s["extradata_hash"]
    packets = [[] for _ in streams]
    for p in data["packets"]:
        packets[p["stream_index"]].append((p.get("pts"), p.get("dts"), p.get("duration"), p["size"], p["flags"], p["data_hash"]))
    chapters = [(c["start_time"], c["end_time"], tags(c)) for c in data["chapters"]]
    return tags(data["format"]), chapters, streams, packets


def same(ours, theirs, what, shown=False):
    for name, x, y in zip(("format", "chapters", "streams"), probe(ours), probe(theirs)):
        if name == "streams" and len(x) == len(y):
            x, y = ([{k: a[k] for k in a if a[k] != b[k]} for a, b in zip(m, n)] for m, n in ((x, y), (y, x)))
        assert x == y, (what, name, x, y)
    for n, (x, y) in enumerate(zip(probe(ours)[3], probe(theirs)[3])):
        if shown:
            x, y = ([p for p in m if "D" not in p[4]] for m in (x, y))
        assert x == y, (what, "packets", n, len(x), len(y), [(i, a, b) for i, (a, b) in enumerate(zip(x, y)) if a != b][:3])
    count = lambda p, kind: Path(p).read_bytes().count(kind)
    for kind in (b"moof", b"mfra", b"tfra"):
        assert count(ours, kind) == count(theirs, kind), (what, kind, count(ours, kind), count(theirs, kind))


def both(tmp, *lines, shown=False):
    """Runs command lines whose files are names inside `tmp`; the last word is the output. With `shown`
    only the packets that play count."""
    failed = []
    for line in lines:
        words = line.split()
        put = lambda out: [tmp / w if "." in w and (tmp / w).exists() else w for w in words[:-1]] + [out]
        ours, theirs = tmp / f"ours-{words[-1]}", tmp / f"ff-{words[-1]}"
        for p in (ours, theirs):
            p.unlink(missing_ok=True)
        try:
            ffmpeg(*put(theirs))
            bmpeg(*put(ours))
            same(ours, theirs, line, shown)
        except AssertionError as e:
            failed.append(str(e)[:900])
    assert not failed, "\n" + "\n".join(failed)


def film(tmp, name="src.mp4", *more):
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x120:rate=25:duration=3", "-f", "lavfi", "-i", "sine=440:sample_rate=48000:duration=3",
           "-c:v", "libx264", "-preset", "ultrafast", "-x264-params", "bframes=2:b-adapt=0", "-pix_fmt", "yuv420p", "-g", "25",
           *(more or ("-c:a", "aac")), tmp / name)
    return tmp / name


def test_fragments(tmp):
    film(tmp)
    flags = ("frag_keyframe+empty_moov", "+frag_keyframe+empty_moov+default_base_moof", "empty_moov+default_base_moof",
             "empty_moov+faststart", "default_base_moof", "faststart+default_base_moof")
    both(tmp, *(f"-i src.mp4 -c copy -movflags {f} out.mp4" for f in flags),
         "-i src.mp4 -an -c copy -movflags frag_keyframe+empty_moov out.mp4",
         "-i src.mp4 -vn -c copy -movflags frag_keyframe+empty_moov out.mp4",
         "-i src.mp4 -c copy -movflags frag_keyframe+empty_moov+default_base_moof out.mov",
         "-i src.mp4 -ss 0.5 -c copy -movflags frag_keyframe+empty_moov out.mp4",
         "-i src.mp4 -ss 1.3 -t 1.1 -c copy -movflags frag_keyframe+empty_moov out.mp4",
         "-ss 0.5 -i src.mp4 -c copy -movflags frag_keyframe+empty_moov out.mp4",
         "-ss 1.3 -i src.mp4 -c copy -metadata title=Cut -movflags frag_keyframe+empty_moov out.mp4",
         "-ss 1.3 -t 1 -i src.mp4 -c copy -movflags frag_keyframe+empty_moov+default_base_moof out.mov")


def test_fragment_for_every_frame(tmp):
    """FFmpeg gives two sound packets in a row the same time here, so only the pictures have to match."""
    film(tmp)
    words = ("-i", tmp / "src.mp4", "-c", "copy", "-movflags", "frag_every_frame+empty_moov+default_base_moof")
    ffmpeg(*words, tmp / "ff.mp4")
    bmpeg(*words, tmp / "ours.mp4")
    ours, theirs = probe(tmp / "ours.mp4"), probe(tmp / "ff.mp4")
    assert ours[:3] == theirs[:3] and ours[3][0] == theirs[3][0], (ours[:3], theirs[:3])
    assert [x[3:] for x in ours[3][1]] == [(x[3], x[4].replace("D", "_"), x[5]) for x in theirs[3][1]]
    times = [x[0] for x in ours[3][1]][1:]
    assert all(b - a == 1024 for a, b in zip(times, times[1:])), times


def test_fragments_of_other_sound(tmp):
    film(tmp, "pcm.mov", "-c:a", "pcm_s16le")
    film(tmp, "opus.mp4", "-c:a", "libopus")
    film(tmp, "none.mp4", "-an", "-metadata", "title=Fragments")
    both(tmp, "-i pcm.mov -c copy -movflags frag_keyframe+empty_moov out.mov",
         "-i opus.mp4 -c copy -movflags frag_keyframe+empty_moov out.mp4",
         "-i none.mp4 -c copy -movflags frag_keyframe+empty_moov out.mp4")


def test_fragments_of_a_coarse_clock(tmp):
    """The sound starts before zero, which must not move the pictures by a whole frame."""
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x120:rate=10:duration=2", "-f", "lavfi", "-i", "sine=duration=2", "-c:v", "libx264",
           "-g", "5", "-bf", "0", "-pix_fmt", "yuv420p", "-c:a", "aac", "-video_track_timescale", "10", tmp / "src.mp4")
    both(tmp, "-i src.mp4 -c copy -movflags frag_keyframe+empty_moov out.mp4",
         "-i src.mp4 -c copy -movflags frag_keyframe+empty_moov+default_base_moof out.mov")


def test_fragments_of_encoded_pictures(tmp):
    """Same packets as the plain file, at the times that FFmpeg gives them."""
    film(tmp)
    for codec, end in (("prores", "mov"), ("mpeg4", "mp4")):
        words = ("-i", tmp / "src.mp4", "-c:v", codec, *(("-g", "12", "-bf", "0") if codec == "mpeg4" else ()))
        flags = ("-movflags", "frag_keyframe+empty_moov")
        bmpeg(*words, tmp / f"plain.{end}")
        bmpeg(*words, *flags, tmp / f"parts.{end}")
        ffmpeg(*words, *flags, tmp / f"ff.{end}")
        plain, parts, theirs = (probe(tmp / f"{n}.{end}")[3][0] for n in ("plain", "parts", "ff"))
        assert b"moof" in (tmp / f"parts.{end}").read_bytes()
        assert [p[3:] for p in parts] == [p[3:] for p in plain], codec
        assert [p[:3] for p in parts] == [p[:3] for p in theirs], (codec, parts[:3], theirs[:3])


def test_fragments_without_empty_header(tmp):
    """FFmpeg puts the first fragment into the header here. The packets must be the same all the same."""
    film(tmp)
    ffmpeg("-i", tmp / "src.mp4", "-c", "copy", "-movflags", "frag_keyframe", tmp / "ff.mp4")
    bmpeg("-i", tmp / "src.mp4", "-c", "copy", "-movflags", "frag_keyframe", tmp / "ours.mp4")
    content = lambda p: [[(x[3], x[4], x[5]) for x in s] for s in probe(p)[3]]
    assert content(tmp / "ours.mp4") == content(tmp / "ff.mp4")


def test_fragments_read_back(tmp):
    film(tmp)
    bmpeg("-i", tmp / "src.mp4", "-c", "copy", "-movflags", "frag_keyframe+empty_moov", tmp / "parts.mp4")
    bmpeg("-i", tmp / "parts.mp4", "-c", "copy", tmp / "again.mp4")
    content = lambda p: [[(x[3], x[4][0], x[5]) for x in s] for s in probe(p)[3]]
    assert content(tmp / "again.mp4") == content(tmp / "src.mp4")


def test_fragments_encoded(tmp):
    film(tmp)
    for name in ("out.mp4", "out.mov"):
        bmpeg("-i", tmp / "src.mp4", "-movflags", "frag_keyframe+empty_moov+default_base_moof", "-metadata:s:a", "language=ger", tmp / name)
        streams = probe(tmp / name)[2]
        assert [s["codec_name"] for s in streams] == ["h264", "aac"] and streams[1]["tags"]["language"] == "ger", streams
        assert (tmp / name).read_bytes().count(b"moof") >= 1
        ffmpeg("-xerror", "-i", tmp / name, "-f", "null", "-")
    data = bmpeg("-i", tmp / "src.mp4", "-movflags", "frag_keyframe+empty_moov", "-f", "mp4", "-")
    (tmp / "pipe.mp4").write_bytes(data)
    assert len(probe(tmp / "pipe.mp4")[3][0]) == 75


def test_stream_tags(tmp):
    film(tmp)
    ffmpeg("-i", tmp / "src.mp4", "-vn", "-c", "copy", tmp / "song.m4a")
    both(tmp, "-i src.mp4 -c copy -metadata:s:v:0 title=Pic -metadata:s:a:0 language=deu -metadata:s:a:0 title=Son -metadata:s:v handler_name=HH out.mp4",
         "-i src.mp4 -c copy -metadata:s:v:0 title=Pic -metadata:s:a:0 language=ger -metadata:s:1 handler_name=HH -metadata:s:1 foo=bar out.mov",
         "-i src.mp4 -c copy -metadata:s language=fra -metadata:s:a:3 title=none out.mp4",
         "-i src.mp4 -c copy -metadata:s:a language=fra -movflags empty_moov out.mp4",
         "-i song.m4a -c copy -metadata:s:a:0 language=fra -metadata:s:a:0 title=Son out.m4a")
    # FFmpeg keeps two more packets of sound before the cut, which do not play.
    both(tmp, "-ss 1 -i src.mp4 -c copy -metadata title=Film -metadata:s:a language=fra out.mp4", shown=True)


def test_mov_comment(tmp):
    film(tmp)
    both(tmp, "-i src.mp4 -c copy -metadata comment=Hello -metadata title=T out.mov")
    (tmp / "ff-out.mov").rename(tmp / "tagged.mov")
    both(tmp, "-i tagged.mov -c copy again.mov", "-i tagged.mov -c copy again.mp4")


def timed(tmp):
    film(tmp)
    ffmpeg("-i", tmp / "src.mp4", "-c", "copy", "-timecode", "01:02:03:04", tmp / "tc.mov")


def test_timecode(tmp):
    timed(tmp)
    both(tmp, "-i tc.mov -c copy a.mov", "-i tc.mov -c copy b.mp4",
         "-i tc.mov -c copy -metadata:s:a language=ger e.mov", "-i tc.mov -vn -c copy f.mov")
    both(tmp, "-ss 1 -i tc.mov -c copy d.mov", shown=True)


def test_damaged_timecode(tmp):
    """A timecode without a clock, or whose sample is outside the file, is left out."""
    timed(tmp)
    data = bytearray((tmp / "tc.mov").read_bytes())
    entry = data.index(b"tmcd", data.index(b"stsd", data.index(b"mhlrtmcd")))
    data[entry + 20:entry + 24] = bytes(4)
    (tmp / "clock.mov").write_bytes(data)
    data = bytearray((tmp / "tc.mov").read_bytes())
    place = data.index(b"stco", data.index(b"mhlrtmcd"))
    data[place + 12:place + 16] = b"\x7f\xff\xff\xf0"
    (tmp / "place.mov").write_bytes(data)
    for name in ("clock", "place"):
        bmpeg("-i", tmp / f"{name}.mov", "-c", "copy", tmp / f"out-{name}.mov")
        assert [s["codec_type"] for s in probe(tmp / f"out-{name}.mov")[2]] == ["video", "audio"]


def test_refused(tmp):
    film(tmp)
    src, out = tmp / "src.mp4", tmp / "out.mp4"
    bmpeg("-i", src, "-c", "copy", "-movflags", "rtphint", out, reject="unsupported or repeated option -movflags rtphint")
    bmpeg("-i", src, "-c", "copy", "-metadata:s:v", "title", out, reject="unsupported or repeated option")
    cut = tmp / "cut.mp4"
    data = src.read_bytes()
    cut.write_bytes(data[:len(data) // 3])
    bmpeg("-i", cut, "-c", "copy", "-movflags", "frag_keyframe", out, reject="bmpeg:")
    out.write_bytes(b"mine")
    result = subprocess.run([binary, "-n", "-i", src, "-c", "copy", "-movflags", "frag_keyframe", out], env=ENV, capture_output=True, timeout=120)
    assert result.returncode == 1 and out.read_bytes() == b"mine", result


TESTS = [v for k, v in list(globals().items()) if k.startswith("test_")]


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
