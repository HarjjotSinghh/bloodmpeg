"""Copies of sound files and films into MKV, MKA and WebM, whole and cut, compared with real FFmpeg.

Usage: python3 tests/mkv_sound.py /absolute/path/to/bmpeg [part of a test name]

FFmpeg makes the fixtures and runs every command too. Copies must have the same tracks, configurations,
packets, times, flags and tags. Sound that is encoded must have the same codec, length and level. bmpeg
runs with an empty PATH.
"""
import array
import functools
import json
import math
import os
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

ENV = {**os.environ, "PATH": "/nonexistent"}
SOUNDS = {"wav": "pcm_s16le", "m4a": "aac", "mp3": "libmp3lame", "flac": "flac", "opus": "libopus", "aac": "aac"}
FIELDS = ("codec_name", "profile", "width", "height", "sample_aspect_ratio", "display_aspect_ratio", "sample_rate", "channels",
          "bits_per_raw_sample", "extradata_hash", "start_time", "initial_padding", "disposition")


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


def probe(path):
    data = json.loads(command("ffprobe", "-v", "error", "-of", "json", "-show_data_hash", "md5", "-show_format", "-show_streams",
                              "-show_chapters", "-show_packets", path))
    own = {"encoder", "duration", "creation_time", "major_brand", "minor_version", "compatible_brands"}
    tags = lambda d: {k.lower(): v for k, v in d.get("tags", {}).items() if k.lower() not in own}
    streams = [{**{k: s.get(k) for k in FIELDS}, "tags": tags(s)} for s in data["streams"]]
    packets = [[] for _ in streams]
    for p in data["packets"]:
        packets[p["stream_index"]].append((p.get("pts_time"), p.get("dts_time"), p.get("duration_time"), p["size"], p["flags"],
                                           p["data_hash"], str(p.get("side_data_list", ""))))
    chapters = [(c["start_time"], c["end_time"], tags(c)) for c in data["chapters"]]
    return data["format"]["format_name"], tags(data["format"]), chapters, streams, packets


def same(ours, theirs, what):
    a, b = probe(ours), probe(theirs)
    for name, x, y in zip(("format", "tags", "chapters", "streams"), a, b):
        if name == "streams" and len(x) == len(y):
            x, y = ([{k: a.get(k) for k in {*a, *b} if a.get(k) != b.get(k)} for a, b in zip(m, n)] for m, n in ((x, y), (y, x)))
        assert x == y, (what, name, x, y)
    for i, (x, y) in enumerate(zip(a[4], b[4])):
        n = next((k for k, (u, v) in enumerate(zip(x, y)) if u != v), min(len(x), len(y)))
        assert x == y, (what, "packets", i, len(x), len(y), n, x[n:n + 1], y[n:n + 1])


def both(tmp, line):
    """Runs one command with both programs in the folder of the fixtures."""
    words = line.split()
    args = [str(tmp / a) if (tmp / a).is_file() else a for a in words[:-1]] + words[-1:]
    ours, theirs = tmp / f"ours-{args[-1]}", tmp / f"theirs-{args[-1]}"
    for p in (ours, theirs):
        p.unlink(missing_ok=True)
    ffmpeg(*args[:-1], theirs)
    bmpeg(*args[:-1], ours)
    return ours, theirs


def copies(tmp, *lines):
    for line in lines:
        same(*both(tmp, line), line)


@functools.cache
def files(tmp):
    tone = "aevalsrc=0.3*sin(2*PI*440*t)|0.3*sin(2*PI*500*t):s=48000:d=3"
    for ext, codec in SOUNDS.items():
        ffmpeg("-f", "lavfi", "-i", tone, "-c:a", codec, tmp / f"s.{ext}")
    film = ["-f", "lavfi", "-i", "testsrc2=size=160x120:rate=25:duration=4", "-f", "lavfi", "-i", "sine=440:sample_rate=48000:duration=4"]
    x264 = ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", "25", "-bf", "2", "-c:a", "aac"]
    for ext in ("mp4", "mkv", "mov"):
        ffmpeg(*film, *x264, tmp / f"f.{ext}")
    ffmpeg(*film, "-c:v", "libvpx-vp9", "-b:v", "200k", "-g", "25", "-c:a", "libopus", tmp / "f.webm")
    ffmpeg("-i", tmp / "f.mp4", "-vn", "-c", "copy", tmp / "a.mp4")
    ffmpeg("-i", tmp / "s.opus", "-c", "copy", tmp / "ao.mp4")
    (tmp / "meta.txt").write_text(";FFMETADATA1\ntitle=Film\nartist=Someone\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=1500\ntitle=One\n"
                                  "[CHAPTER]\nTIMEBASE=1/1000\nSTART=1500\nEND=4000\ntitle=Two\n")
    ffmpeg("-i", tmp / "f.mp4", "-i", tmp / "meta.txt", "-map", "0", "-map_metadata", "1", "-map_chapters", "1", "-c", "copy",
           "-metadata:s:a:0", "language=deu", tmp / "tagged.mp4")
    return tmp


def test_sound_copies(tmp):
    d = files(tmp)
    for ext in SOUNDS:
        copies(d, f"-i s.{ext} -c copy {ext}.mkv", f"-i s.{ext} -c copy {ext}.mka")
    copies(d, "-i s.opus -c copy o.webm", "-i ao.mp4 -c copy ao.webm", "-i ao.mp4 -c copy ao.mkv", "-i a.mp4 -c copy a.mkv", "-i a.mp4 -c copy a.mka")


def test_sound_of_films(tmp):
    copies(files(tmp), "-i f.mp4 -vn -c copy g.mka", "-i f.mov -vn -c copy h.mka", "-i f.mkv -vn -c copy i.mka", "-i f.webm -vn -c copy j.webm",
           "-i f.mp4 -c copy k.mka")


def test_sound_cuts(tmp):
    copies(files(tmp), "-i s.m4a -ss 1 -t 1 -c copy a.mkv", "-i s.mp3 -t 1 -c copy b.mka", "-i s.flac -ss 0.5 -c copy c.mka",
           "-i s.wav -to 1.5 -c copy d.mkv", "-i s.opus -ss 1 -t 1 -c copy e.webm")


def test_film_cuts(tmp):
    d = files(tmp)
    for ext, out in (("mp4", "mkv"), ("mov", "mkv"), ("mkv", "mkv"), ("webm", "webm")):
        for cut in ("-frames:v 30", "-t 1.5", "-to 1", "-ss 1.3", "-ss 1.3 -t 1.5"):
            copies(d, f"-i f.{ext} -c copy {cut} out.{out}")
        # A keyframe at one second is decoded before that time where pictures are held back. Matroska has no
        # decode times: there bmpeg keeps the keyframe and FFmpeg does not (docs/parity.md).
        if ext != "mkv":
            copies(d, f"-i f.{ext} -ss 1 -c copy out.{out}")
            copies(d, f"-i f.{ext} -ss 0.96 -t 1.5 -c copy out.{out}")
        copies(d, f"-i f.{ext} -ss 0.9 -t 1.5 -c copy out.{out}")
        for cut in ("-ss 1.3", "-ss 1.3 -t 1.5", "-t 1", "-ss 1.3 -to 2"):
            copies(d, f"{cut} -i f.{ext} -c copy out.{out}")


def shown(path):
    """The times, lengths and flags of the packets of each stream, and what they decode to."""
    streams = [[p[:3] + p[4:5] for p in packets] for packets in probe(path)[4]]
    return streams, [command("ffmpeg", "-v", "error", "-i", path, "-map", f"0:{n}", "-f", "md5", "-") for n in range(len(streams))]


def close(x, y):
    """The same packet, with times up to a quarter of a millisecond apart. FFmpeg puts many AAC frames under one
    time, and a reader counts on from there. bmpeg gives each frame its own time, which it takes from the
    whole milliseconds of a Matroska file in the way that FFmpeg does for the first frame of each group."""
    return x[2:] == y[2:] and all(abs(float(a) - float(b)) <= 0.00025 for a, b in zip(x[:2], y[:2]))


def test_cuts_of_and_into_transport_streams(tmp):
    """Another program packs these streams in other ways, so only what a player sees is the same."""
    files(tmp)
    ffmpeg("-i", tmp / "f.mp4", "-c", "copy", tmp / "f.ts")
    ffmpeg("-i", tmp / "f.ts", "-vf", "scale=96:64", "-c:v", "libx264", "-bf", "0", "-g", "25", "-c:a", "mp2", tmp / "plain.ts")
    ffmpeg("-i", tmp / "plain.ts", "-vn", "-c", "copy", tmp / "alone.ts")
    ffmpeg("-i", tmp / "f.ts", "-vn", "-c", "copy", tmp / "frames.ts")
    failed = []
    for line in ("-ss 1.3 -i f.ts -c copy a.ts", "-ss 0.7 -i f.ts -c copy a.ts", "-ss 1 -i f.ts -c copy a.ts", "-ss 1.3 -i f.ts -c copy a.mkv",
                 "-ss 2.1 -t 1.2 -i f.ts -c copy a.mkv", "-ss 1 -i plain.ts -c copy a.mkv", "-ss 1.5 -i plain.ts -c copy a.ts",
                 "-i f.ts -ss 1.3 -c copy a.mkv", "-i f.ts -frames:v 30 -c copy a.mkv", "-i f.ts -t 1.5 -c copy a.ts",
                 "-ss 1.3 -i f.mp4 -c copy a.ts", "-ss 1.3 -i f.mkv -c copy a.ts", "-i f.mp4 -frames:v 30 -c copy a.ts",
                 "-i f.mp4 -ss 1.3 -c copy a.ts", "-i f.mkv -t 1.5 -c copy a.ts",
                 "-i alone.ts -c copy a.mkv", "-ss 1.3 -i alone.ts -c copy a.mkv", "-ss 1 -t 1 -i alone.ts -c copy a.mkv",
                 "-i alone.ts -ss 1 -t 1 -c copy a.mkv", "-i frames.ts -c copy a.mkv", "-ss 1.3 -t 1 -i frames.ts -c copy a.mkv"):
        ours, theirs = (shown(p) for p in both(tmp, line))
        for n, (x, y) in enumerate(zip(ours[0], theirs[0])):
            fits = close if "f.mkv" in line and n == 1 else lambda a, b: a == b
            wrong = next(((i, a, b) for i, (a, b) in enumerate(zip(x, y)) if not fits(a, b)), None)
            if wrong or len(x) != len(y):
                failed.append((line, n, len(x), len(y), wrong))
        if ours[1] != theirs[1]:
            failed.append((line, "decoded", [a == b for a, b in zip(ours[1], theirs[1])]))
    assert not failed, "\n".join(map(str, failed))


def test_shortest(tmp):
    copies(files(tmp), "-i f.mkv -i s.m4a -map 0:v -map 1:a -c copy -shortest a.mkv", "-i f.mp4 -i s.m4a -map 0:v -map 1:a -c copy -shortest b.mkv",
           "-i f.webm -i s.opus -map 0:v -map 1:a -c copy -shortest c.webm")


def test_tags_and_chapters(tmp):
    copies(files(tmp), "-i tagged.mp4 -c copy a.mkv", "-i tagged.mp4 -c copy -ss 1 b.mkv", "-i s.mp3 -metadata title=Song -c copy c.mka",
           "-i a.mp4 -metadata:s:a:0 language=fre -metadata:s:a:0 title=Voix -c copy d.mka")


def level(path):
    data = array.array("f", ffmpeg("-i", path, "-map", "0:a:0", "-ac", "2", "-ar", "48000", "-f", "f32le", "-"))
    return len(data) // 2, 10 * math.log10(sum(v * v for v in data) / len(data) + 1e-12)


def test_encoded_sound(tmp):
    d = files(tmp)
    lines = ["-i s.wav a.webm", "-i s.m4a b.webm", "-i a.mp4 c.webm", "-i s.opus d.webm", "-i f.mp4 -vn -c:a libopus e.webm", "-i s.wav -c:a aac f.mkv",
             "-i s.wav -c:a flac g.mkv", "-i s.wav -c:a libopus h.mka", "-i s.mp3 -c:a libopus i.webm", "-i s.flac -c:a libopus -b:a 96k j.webm",
             "-i s.aac -c:a flac k.mka", "-i a.mp4 -c:a libmp3lame l.mkv", "-i s.wav -ss 1 -t 1 -c:a libopus m.webm"]
    for line in lines:
        ours, theirs = both(d, line)
        a, b = probe(ours), probe(theirs)
        assert a[0] == b[0] and [s["codec_name"] for s in a[3]] == [s["codec_name"] for s in b[3]], (line, a[:4], b[:4])
        assert [s["tags"] for s in a[3]] == [s["tags"] for s in b[3]], (line, a[3], b[3])
        (n, x), (m, y) = level(ours), level(theirs)
        assert abs(n - m) <= 1152 and abs(x - y) < 0.2, (line, n, m, x, y)


def test_refused(tmp):
    d = files(tmp)
    for ext in ("wav", "m4a", "mp3", "flac", "aac"):
        bmpeg("-i", d / f"s.{ext}", "-c", "copy", d / "no.webm", reject="WebM holds only")
    bmpeg("-i", d / "f.mp4", "-map", "0:a:3", "-vn", "-c", "copy", d / "no.mka", reject="-map")
    bmpeg("-i", d / "f.mkv", "-ss", "20", "-c", "copy", d / "no.mkv", reject="no video frames")


def test_damaged(tmp):
    """Cut and overwritten files are refused or copied, but never crash the program."""
    d = files(tmp)
    for ext in SOUNDS:
        whole = (d / f"s.{ext}").read_bytes()
        for n, data in enumerate((b"", whole[:7], whole[:60], whole[:len(whole) // 2], whole[:20] + b"\xff" * 40 + whole[60:])):
            bad, out = d / f"bad{n}.{ext}", d / f"bad{n}-{ext}.mkv"
            bad.write_bytes(data)
            r = subprocess.run([binary, "-i", str(bad), "-c", "copy", str(out)], env=ENV, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
            assert r.returncode in (0, 1) and (r.returncode == 0) == out.exists(), (ext, n, r.returncode, r.stderr[-300:])
            assert r.returncode == 0 or b"bmpeg:" in r.stderr, (ext, n, r.stderr[-300:])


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
