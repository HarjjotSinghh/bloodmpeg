"""Compares joined inputs with FFmpeg: lists of files (-f concat) and repeated inputs (-stream_loop).

Usage: python3 tests/joins.py [path/to/bmpeg]
"""
import json
import os
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

binary = str(Path(sys.argv[1] if len(sys.argv) > 1 else "out/bmpeg").resolve())
work = tempfile.TemporaryDirectory(prefix="bmpeg-joins-")
os.chdir(work.name)
passed = 0
failed = []


def ffmpeg(*args):
    return subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", "-y", *map(str, args)], timeout=300)


def bmpeg(*args, stdin=None):
    return subprocess.run([binary, *map(str, args)], env={**os.environ, "PATH": "/nonexistent"}, input=stdin,
                          capture_output=True, timeout=300)


def ok(*args, stdin=None):
    before = set(os.listdir("."))
    run = bmpeg(*args, stdin=stdin)
    assert run.returncode == 0, run.stderr[-600:]
    left = set(os.listdir(".")) - before - {args[-1]}
    assert not left, ("left files", left)


def refuse(say, *args):
    before = set(os.listdir("."))
    run = bmpeg(*args)
    assert run.returncode == 1 and say in run.stderr.decode(), run
    assert set(os.listdir(".")) == before, "left a file"


def probe(path, what, stream):
    out = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", stream, "-show_entries", what,
                                   "-of", "json", path], timeout=300)
    return json.loads(out)


def shown(path):
    """When each picture is shown, and what it holds."""
    out = ffmpeg("-i", path, "-map", "0:v:0", "-fps_mode", "passthrough", "-enc_time_base", "1:90000", "-f", "framemd5", "-")
    rows = [line.split(",") for line in out.decode().splitlines() if not line.startswith("#")]
    return [(int(r[2]) / 90000, r[5].strip()) for r in rows]


def packets(path, stream="a:0"):
    return [(float(p["pts_time"]), int(p["size"])) for p in probe(path, "packet=pts_time,size", stream)["packets"]]


def sound(path):
    """Samples of each channel in a file, and its rate."""
    ffmpeg("-i", path, "-vn", "-c:a", "pcm_s16le", "ear.wav")
    with wave.open("ear.wav") as w:
        n = (w.getnframes(), w.getframerate())
    os.remove("ear.wav")
    return n


def near(a, b, limit, what):
    assert abs(a - b) <= limit, (what, a, b)


def same_film(ours, theirs):
    """The same pictures at the same times. FFmpeg moves a whole joined film by the start-up of its sound, about
    23 ms, and bmpeg starts the pictures at 0, so times count from the first picture of each file."""
    a, b = shown(ours), shown(theirs)
    assert len(a) == len(b), ("pictures", len(a), len(b))
    for i, (x, y) in enumerate(zip(a, b)):
        assert x[1] == y[1], ("picture", i)
        near(x[0] - a[0][0], y[0] - b[0][0], 0.0015, f"time of picture {i}")


def same_packets(ours, theirs):
    """The same sound packets, at the same times against the pictures."""
    a, b = packets(ours), packets(theirs)
    assert [p[1] for p in a] == [p[1] for p in b], ("sound packets", len(a), len(b))
    a0, b0 = shown(ours)[0][0], shown(theirs)[0][0]
    for i, (x, y) in enumerate(zip(a, b)):
        near(x[0] - a0, y[0] - b0, 0.0015, f"time of sound packet {i}")


def case(f):
    global passed
    for name in os.listdir("."):
        if name.startswith("o."):
            os.remove(name)
    try:
        f()
        passed += 1
        print("PASS", f.__name__)
    except (AssertionError, subprocess.SubprocessError) as e:
        failed.append(f.__name__)
        print("FAIL", f.__name__, repr(e)[:900])


def film(path, lasts, *more, size="160x120", tone=440):
    ffmpeg("-f", "lavfi", "-i", f"testsrc2=s={size}:r=25:d={lasts}", "-f", "lavfi", "-i",
           f"sine=f={tone}:r=44100:d={lasts}", "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-threads", "1", *more, path)


film("a.mp4", 2)
film("b.mp4", 1, tone=880)
film("wide.mp4", 1, size="192x120")
film("a.ts", 2)
film("b.ts", 1, tone=880)
film("a.mkv", 2)
film("b.mkv", 1, tone=880)
ffmpeg("-i", "a.mp4", "-an", "-c", "copy", "mute.mp4")
for name, tone, lasts in [("a", 440, 1.5), ("b", 660, 1)]:
    for end in ["wav", "mp3", "flac"]:
        ffmpeg("-f", "lavfi", "-i", f"sine=f={tone}:r=44100:d={lasts}", "-ac", "2", f"{name}.{end}")
os.mkdir("in side")
Path("in side/it's.mp4").write_bytes(Path("b.mp4").read_bytes())
Path("list.txt").write_text("ffconcat version 1.0\n# two films\nfile a.mp4\r\n\nfile 'b.mp4'\n")
for end in ["ts", "mkv", "wav", "mp3", "flac"]:
    Path(f"{end}.txt").write_text(f"file 'a.{end}'\nfile 'b.{end}'\nfile 'a.{end}'\n")
LIST = ["-f", "concat", "-safe", "0", "-i", "list.txt"]


def copied_list():
    ok(*LIST, "-c", "copy", "o.mp4")
    ffmpeg(*LIST, "-c", "copy", "o.ff.mp4")
    same_film("o.mp4", "o.ff.mp4")
    same_packets("o.mp4", "o.ff.mp4")


def copied_list_other_containers():
    for end in ["mkv", "ts", "mov"]:
        ok(*LIST, "-c", "copy", f"o.{end}")
        ffmpeg(*LIST, "-c", "copy", f"o.ff.{end}")
        a, b = shown(f"o.{end}"), shown(f"o.ff.{end}")
        assert [x[1] for x in a] == [x[1] for x in b], (end, len(a), len(b))
        for x, y in zip(a, b):
            near(x[0] - a[0][0], y[0] - b[0][0], 0.0015, end)


def lists_of_other_containers():
    for end in ["ts", "mkv"]:
        read = ["-f", "concat", "-i", f"{end}.txt"]
        # The list uses two distinct files. A third numbered file is unrelated.
        neighbour = Path(f"o.{end}.mp4.0.tmp.f2.mp4")
        neighbour.write_bytes(b"keep")
        ok(*read, "-c", "copy", f"o.{end}.mp4")
        assert neighbour.read_bytes() == b"keep"
        ffmpeg(*read, "-c", "copy", f"o.ff.{end}.mp4")
        a, b = shown(f"o.{end}.mp4"), shown(f"o.ff.{end}.mp4")
        assert [x[1] for x in a] == [x[1] for x in b], (end, len(a), len(b))
        near(a[-1][0], b[-1][0], 0.045, end)


def encoded_list():
    ok(*LIST, "-c:v", "libx264", "-crf", "18", "-c:a", "aac", "o.mp4")
    times = [t for t, _ in shown("o.mp4")]
    assert len(times) == 75, len(times)
    for i, t in enumerate(times):
        near(t, i / 25, 0.0015, f"time of picture {i}")
    n, rate = sound("o.mp4")
    near(n / rate, 3, 0.06, "sound")


def pictures_copied_sound_encoded():
    ok(*LIST, "-c:v", "copy", "-c:a", "aac", "o.mkv")
    ffmpeg(*LIST, "-c:v", "copy", "-an", "o.ff.mkv")
    assert [x[1] for x in shown("o.mkv")] == [x[1] for x in shown("o.ff.mkv")]
    near(sound("o.mkv")[0] / 44100, len(shown("o.mkv")) / 25, 0.06, "sound")


def nothing_is_heard_where_files_meet():
    ok(*LIST, "o.wav")
    with wave.open("o.wav") as w:
        near(w.getnframes() / w.getframerate(), 3, 0.05, "length")
        data = w.readframes(w.getnframes())
        channels = w.getnchannels()
    samples = memoryview(data).cast("h")[::channels]
    # Each tone keeps its loudness up to the place where they meet, within 3 ms of it.
    loud = max(samples[22050:44100])
    for at in range(86000, 90000, 200):
        if abs(at - 88200) > 132:
            assert max(samples[at:at + 200]) > loud * 0.8, at


def sounds_in_a_list():
    for end in ["wav", "flac", "mp3"]:
        ok("-f", "concat", "-i", f"{end}.txt", f"o.{end}.wav")
        ffmpeg("-f", "concat", "-i", f"{end}.txt", f"o.ff.{end}.wav")
        a, b = sound(f"o.{end}.wav"), sound(f"o.ff.{end}.wav")
        assert a[1] == b[1]
        near(a[0], b[0], 0 if end != "mp3" else 3 * 2304, end)
        if end != "mp3":
            with wave.open(f"o.{end}.wav") as x, wave.open(f"o.ff.{end}.wav") as y:
                assert x.readframes(a[0]) == y.readframes(a[0]), end


def copied_sounds():
    ok("-f", "concat", "-i", "mp3.txt", "-c", "copy", "o.mp3")
    ffmpeg("-f", "concat", "-i", "mp3.txt", "-c", "copy", "o.ff.mp3")
    assert [p[1] for p in packets("o.mp3")] == [p[1] for p in packets("o.ff.mp3")]
    # Without the frame that names the padding of the encoder, a player starts up to two frames earlier.
    near(sound("o.mp3")[0], sound("o.ff.mp3")[0], 2 * 1152, "MP3")
    ok("-f", "concat", "-i", "wav.txt", "-c", "copy", "o.wav")
    near(sound("o.wav")[0], 4 * 44100, 0, "WAV")


def repeated_copy():
    ok("-stream_loop", "3", "-i", "b.mp4", "-c", "copy", "o.mp4")
    ffmpeg("-stream_loop", "3", "-i", "b.mp4", "-c", "copy", "o.ff.mp4")
    same_film("o.mp4", "o.ff.mp4")
    same_packets("o.mp4", "o.ff.mp4")


def repeated_encode():
    ok("-stream_loop", "2", "-i", "b.mp4", "-vf", "scale=80:60", "o.mp4")
    assert len(shown("o.mp4")) == 75
    ok("-stream_loop", "0", "-i", "b.mp4", "-c", "copy", "o.one.mp4")
    assert len(shown("o.one.mp4")) == 25


def repeated_until():
    ok("-stream_loop", "-1", "-i", "b.mp4", "-t", "3.4", "-c:v", "libx264", "-c:a", "aac", "o.mp4")
    assert len(shown("o.mp4")) == 85
    near(sound("o.mp4")[0] / 44100, 3.4, 0.05, "sound")


def music_under_a_film():
    for name in ["b.wav", "b.mp3"]:
        ok("-i", "a.mp4", "-stream_loop", "-1", "-i", name, "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac",
           "-shortest", f"o.{name}.mp4")
        assert len(shown(f"o.{name}.mp4")) == 50
        near(sound(f"o.{name}.mp4")[0] / 44100, 2, 0.06, name)


def film_under_music():
    ok("-stream_loop", "-1", "-i", "b.mp4", "-i", "a.wav", "-map", "0:v", "-map", "1:a", "-c:v", "libx264", "-c:a", "aac",
       "-shortest", "o.mp4")
    near(len(shown("o.mp4")), 38, 1, "pictures")


def names_and_folders():
    Path("in side/l.txt").write_text("file 'it'\\''s.mp4'\nfile it\\'s.mp4\n")
    ok("-f", "concat", "-safe", "0", "-i", "in side/l.txt", "-c", "copy", "o.mp4")
    assert len(shown("o.mp4")) == 50
    Path("abs.txt").write_text(f"file '{os.getcwd()}/b.mp4'\n")
    ok("-f", "concat", "-safe", "0", "-i", "abs.txt", "-c", "copy", "o.abs.mp4")
    assert len(shown("o.abs.mp4")) == 25
    refuse("Unsafe file name", "-f", "concat", "-i", "abs.txt", "-c", "copy", "o.no.mp4")
    ok("-f", "concat", "-safe", "0", "-i", "-", "-c", "copy", "o.pipe.mp4", stdin=b"file b.mp4\nfile b.mp4\n")
    assert len(shown("o.pipe.mp4")) == 50


def lengths_from_the_list():
    Path("len.txt").write_text("file b.mp4\nduration 2\nfile b.mp4\n")
    ok("-f", "concat", "-i", "len.txt", "-an", "-c", "copy", "o.mp4")
    ffmpeg("-f", "concat", "-i", "len.txt", "-an", "-c", "copy", "o.ff.mp4")
    same_film("o.mp4", "o.ff.mp4")


def silence_for_a_mute_film():
    Path("mute.txt").write_text("file b.mp4\nfile mute.mp4\nfile b.mp4\n")
    ok("-f", "concat", "-i", "mute.txt", "o.mp4")
    assert len(shown("o.mp4")) == 100
    near(sound("o.mp4")[0] / 44100, 4, 0.06, "sound")


def cut_list():
    # A closed GOP every second lets the seek land before the requested start.
    film("gop.mp4", 3, "-g", "25", "-bf", "0", "-sc_threshold", "0")
    for k, text in enumerate(["file gop.mp4\ninpoint 00:00:01.500\noutpoint 2.0\n",
                              "file gop.mp4\noutpoint 0.8\nfile gop.mp4\ninpoint 1\noutpoint 1.6\n",
                              "file b.mp4\ninpoint 0.5\n"]):
        Path("in.txt").write_text(text)
        args = ["-f", "concat", "-i", "in.txt"]
        ours, theirs = f"o.{k}.mp4", f"o.ff.{k}.mp4"
        ok(*args, "-c", "copy", ours)
        ffmpeg(*args, "-c", "copy", theirs)
        same_film(ours, theirs)
        same_packets(ours, theirs)
        # Compare DTS as well as decoded frame PTS. The muxers round edits to
        # milliseconds, so allow one millisecond plus half a rounding step.
        def decode_times(path):
            return [float(p["dts_time"]) for p in probe(path, "packet=dts_time", "v")["packets"]]
        a, b = decode_times(ours), decode_times(theirs)
        assert len(a) == len(b), (k, len(a), len(b))
        for x, y in zip(a, b):
            near(x - a[0], y - b[0], 0.0015, "cut DTS")
        ok(*args, "-c:v", "libx264", "-an", "o.enc%d.mp4" % k)
        ffmpeg(*args, "-c:v", "libx264", "-an", "o.ff.enc%d.mp4" % k)
        assert [x[0] for x in shown("o.enc%d.mp4" % k)] == [x[0] for x in shown("o.ff.enc%d.mp4" % k)]


def protocol():
    for ext in ("ts", "mp3"):
        # Split inside a packet, so parsing each member independently cannot pass.
        data = Path("a." + ext).read_bytes()
        middle = len(data) // 2 + 3
        Path("left." + ext).write_bytes(data[:middle])
        Path("right." + ext).write_bytes(data[middle:])
        args = ["-i", f"concat:left.{ext}|right.{ext}"]
        target = "mp4" if ext == "ts" else "mp3"
        ours, theirs = "o." + target, "o.ff." + target
        ok(*args, "-c", "copy", ours)
        ffmpeg(*args, "-c", "copy", theirs)
        if ext == "ts":
            same_film(ours, theirs)
            same_packets(ours, theirs)
            ok(*args, "-an", "-c:v", "libx264", "o.enc.mp4")
            assert len(shown("o.enc.mp4")) == len(shown(theirs))
        else:
            assert [p[1] for p in packets(ours)] == [p[1] for p in packets(theirs)]
            ok(*args, "o.enc.wav")
            near(sound("o.enc.wav")[0], sound("a.mp3")[0], 0, "MP3 samples")


def protocol_files():
    args = ["-i", "concat:a.ts|b.ts"]
    ok(*args, "-c", "copy", "o.ts")
    ffmpeg(*args, "-c", "copy", "o.ff.ts")
    assert [x[1] for x in shown("o.ts")] == [x[1] for x in shown("o.ff.ts")]
    ok(*args, "-an", "-c:v", "libx264", "o.both.mp4")
    assert len(shown("o.both.mp4")) == len(shown("o.ff.ts"))


def protocol_mp3():
    args = ["-i", "concat:a.mp3|b.mp3"]
    ok(*args, "-c", "copy", "o.mp3")
    ffmpeg(*args, "-c", "copy", "o.ff.mp3")
    a, b = packets("o.mp3"), packets("o.ff.mp3")
    assert [p[1] for p in a] == [p[1] for p in b], (len(a), len(b), a[56:63], b[56:63])
    ok(*args, "o.wav")
    ffmpeg(*args, "o.ff.wav")
    # The MP3 decoder may discard the interior Xing frame as invalid.
    near(sound("o.wav")[0], sound("o.ff.wav")[0], 1152, "MP3 samples")


def protocol_refusals():
    for text, reason in [("a.mp4|b.mp4", "-f concat"), ("a.mkv|b.mkv", "-f concat"),
                         ("a.ts|missing.ts", "missing.ts"), ("https://example.invalid/a.ts", "local")]:
        refuse(reason, "-i", "concat:" + text, "-c", "copy", "o.mp4")
    os.mkdir("dir.ts")
    refuse("regular file", "-i", "concat:a.ts|dir.ts", "-c", "copy", "o.mp4")
    refuse("same file", "-y", "-i", "concat:a.ts|b.ts", "-c", "copy", "b.ts")
    refuse("already exists", "-i", "concat:a.ts|b.ts", "-c", "copy", "a.ts")


def refusals():
    Path("wide.txt").write_text("file a.mp4\nfile wide.mp4\n")
    refuse("encoded differently", "-f", "concat", "-i", "wide.txt", "-c", "copy", "o.mp4")
    refuse("-t or -shortest", "-stream_loop", "-1", "-i", "b.mp4", "-c", "copy", "o.mp4")
    Path("none.txt").write_text("file none.mp4\n")
    refuse("none.mp4", "-f", "concat", "-i", "none.txt", "-c", "copy", "o.mp4")
    Path("empty.txt").write_text("# nothing\n")
    refuse("no files", "-f", "concat", "-i", "empty.txt", "-c", "copy", "o.mp4")
    Path("in.txt").write_text("file b.mp4\ninpoint 0.5\noutpoint 0.2\n")
    refuse("inpoint", "-f", "concat", "-i", "in.txt", "-c", "copy", "o.mp4")
    refuse("already exists", *LIST, "-c", "copy", "a.mp4")


for f in [copied_list, copied_list_other_containers, lists_of_other_containers, encoded_list, pictures_copied_sound_encoded,
          nothing_is_heard_where_files_meet, sounds_in_a_list, copied_sounds, repeated_copy, repeated_encode, repeated_until,
          music_under_a_film, film_under_music, names_and_folders, lengths_from_the_list, silence_for_a_mute_film, cut_list, protocol, protocol_files, protocol_mp3, protocol_refusals, refusals]:
    case(f)
print(f"{passed} of {passed + len(failed)} cases passed")
sys.exit(1 if failed else 0)
