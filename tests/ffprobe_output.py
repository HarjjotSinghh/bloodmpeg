"""Compares `bmpeg -show_streams -show_format -show_packets` with ffprobe: every key, value and their order.

Usage: python3 tests/ffprobe_output.py [path/to/bmpeg]
"""
import json
import os
import random
import subprocess
import sys
import tempfile
from pathlib import Path

binary = str(Path(sys.argv[1] if len(sys.argv) > 1 else "out/bmpeg").resolve())
work = tempfile.TemporaryDirectory(prefix="bmpeg-ffprobe-")
os.chdir(work.name)
checks = 0
ALL = ["-show_streams", "-show_format", "-show_packets"]
TESTSRC = ["-f", "lavfi", "-i", "testsrc2=size=160x90:rate=25:duration=3"]
SOUND = ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3"]
SLOW = ["-f", "lavfi", "-i", "sine=440:r=44100:d=3"]
QUIET = ["-x265-params", "log-level=none"]


def ffmpeg(*args):
    subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", *map(str, args)], timeout=300)


def ffprobe(*args):
    return subprocess.check_output(["ffprobe", "-v", "error", *map(str, args)], timeout=300)


def bmpeg(*args, timeout=120):
    return subprocess.run([binary, *map(str, args)], env={**os.environ, "PATH": "/nonexistent"},
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)


def shown(*args):
    run = bmpeg(*args)
    assert run.returncode == 0, (args, run.stderr)
    return run.stdout


def refuse(*args, say=b""):
    global checks
    run = bmpeg(*args)
    assert run.returncode == 1, (args, run)
    assert b"bmpeg:" in run.stderr and say in run.stderr, (args, run.stderr)
    assert run.stdout == b"", args
    checks += 1


def known_differences(name, probe):
    """Takes out of FFmpeg's report the only fields bmpeg leaves out on purpose."""
    if name.endswith(".ivf"):
        # ffprobe adds lengths only to the packets it read after guessing the frame rate.
        for packet in probe["packets"]:
            packet.pop("duration", None)
            packet.pop("duration_time", None)
    return probe


def same(name):
    """Every key and value, and the order of the keys, against ffprobe's JSON."""
    global checks
    want = known_differences(name, json.loads(ffprobe(*ALL, "-of", "json", name)))
    got = json.loads(shown("-v", "error", *ALL, "-of", "json", name))
    assert len(got["packets"]) == len(want["packets"]), (name, len(got["packets"]), len(want["packets"]))
    for kind in ["packets", "streams"]:
        for i, (a, b) in enumerate(zip(got[kind], want[kind], strict=True)):
            assert a == b, (name, kind, i, sorted(set(map(str, a.items())) ^ set(map(str, b.items()))))
            assert list(a) == list(b), (name, kind, i, list(a), list(b))
    assert got == want, (name, got["format"], want["format"])
    assert list(got["format"]) == list(want["format"]), name
    checks += 1


def same_text(name, *args):
    """The same bytes as ffprobe. Differences are kept in `failed`, so one run shows all of them."""
    global checks
    want, got = ffprobe(*args, name), shown("-v", "error", *args, name)
    checks += 1
    if got != want:
        lines = [(a, b) for a, b in zip(got.splitlines(), want.splitlines()) if a != b]
        failed.append(f"{name} {args}: {len(got)} and {len(want)} bytes, {lines[:1]}"[:900])


# ---- Files with picture and sound

av = [*TESTSRC, *SOUND, "-c:v", "libx264", "-g", "25"]
Path("a.srt").write_text("1\n00:00:01,000 --> 00:00:02,500\nhi\n\n2\n00:00:03,000 --> 00:00:04,000\nyo\n")
for name in ["av.mp4", "av.mkv", "av.mov", "av.ts"]:
    ffmpeg(*av, "-c:a", "aac", name)
hevc = [*TESTSRC, *SOUND, "-c:v", "libx265", *QUIET]
ffmpeg(*hevc, "-tag:v", "hvc1", "-c:a", "aac", "hevc.mp4")
ffmpeg(*hevc, "-c:a", "libopus", "opus.mkv")
ffmpeg(*av, "-c:a", "libmp3lame", "mp3.mkv")
ffmpeg(*av, "-c:a", "flac", "flac.mkv")
ffmpeg(*TESTSRC, *SOUND, "-c:v", "libvpx-vp9", "-b:v", "200k", "-c:a", "libopus", "vp9.webm")
ffmpeg("-i", "vp9.webm", "-an", "-c", "copy", "vp9.ivf")
ffmpeg("-i", "hevc.mp4", "-c", "copy", "hevc.ts")
ffmpeg("-i", "av.mp4", "-c", "copy", "av.m2ts")
ffmpeg("-i", "av.mp4", "-c", "copy", "-movflags", "frag_keyframe+empty_moov", "frag.mp4")
ffmpeg("-display_rotation", "90", "-i", "av.mp4", "-c", "copy", "rot.mp4")
for name in ["pcm.mov", "pcm.mkv"]:
    ffmpeg("-i", "av.mp4", "-c:v", "copy", "-c:a", "pcm_s16le", name)
ffmpeg("-i", "av.mp4", "-i", "a.srt", "-map", "0", "-map", "1", "-c", "copy", "-c:s", "srt", "-metadata", "title=Film",
       "-metadata:s:a:0", "language=fre", "-metadata:s:a:0", "title=Son", "-disposition:a:0", "0", "sub.mkv")
ffmpeg("-i", "av.mp4", "-i", "a.srt", "-map", "0", "-map", "1", "-c", "copy", "-c:s", "mov_text", "sub.mp4")
ffmpeg("-f", "lavfi", "-i", "testsrc2=s=160x90:r=30000/1001:d=2", "-c:v", "libx264", "-bf", "2", "-profile:v", "main", "ntsc.ts")
for name in ["ntsc.mkv", "ntsc.mp4", "ntsc.h264"]:
    ffmpeg("-i", "ntsc.ts", "-c", "copy", name)

# ---- Sound alone

for name, codec in [("a.mp3", "libmp3lame"), ("a.opus", "libopus"), ("a.flac", "flac"), ("a.wav", "pcm_s16le"),
                    ("a24.wav", "pcm_s24le"), ("af.wav", "pcm_f32le"), ("a.aac", "aac"), ("a.m4a", "aac")]:
    ffmpeg(*SOUND, "-c:a", codec, name)
ffmpeg("-i", "a.m4a", "-c", "copy", "sound.ts")
ffmpeg("-i", "a24.wav", "-c:a", "pcm_s24le", "p24.mkv")
ffmpeg("-i", "a.aac", "-t", "1", "-c", "copy", "short.aac")
ffmpeg(*SLOW, "-ac", "2", "-b:a", "128k", "st.mp3")
ffmpeg(*SLOW, "-ac", "2", "-q:a", "4", "vbr.mp3")
ffmpeg(*SLOW, "-ac", "2", "-write_xing", "0", "-id3v2_version", "0", "cbr.mp3")
ffmpeg(*SLOW, "-ac", "1", "-metadata", "title=Ça va", "-metadata", "artist=Me", "-metadata", "mood=blue",
       "-metadata", "comment=note", "-id3v2_version", "3", "tags.mp3")
ffmpeg(*SLOW, "-ac", "2", "-metadata", "title=Hi", "-metadata", "artist=Me", "st.opus")
ffmpeg(*SLOW, "-ac", "2", "-metadata", "title=Hi", "-metadata", "track=3", "tags.flac")
ffmpeg(*SLOW, "-ac", "2", "-metadata", "title=Hi", "tags.wav")
ffmpeg(*SLOW, "-ac", "2", "-c:a", "aac", "slow.ts")
for name in ["six.wav", "six.flac", "six.m4a", "six.opus"]:
    ffmpeg(*SLOW, "-ac", "6", name)
for name, codec in [("u8.wav", "pcm_u8"), ("f64.wav", "pcm_f64le"), ("s32.wav", "pcm_s32le")]:
    ffmpeg(*SLOW, "-c:a", codec, name)
ffmpeg(*SLOW, "-sample_fmt", "s32", "-bits_per_raw_sample", "24", "f24.flac")

# ---- Raw pictures, still images and subtitles

ffmpeg("-i", "av.mp4", "-an", "-c", "copy", "a.h264")
ffmpeg("-i", "hevc.mp4", "-an", "-c", "copy", "a.hevc")
ffmpeg("-i", "av.mp4", "-an", "-t", "0.6", "-c:v", "libx264", "-x264-params", "bframes=0:slices=4", "slices.h264")
ffmpeg("-i", "av.mp4", "-an", "a.y4m")
for name in ["a.png", "a.jpg", "a.bmp", "a.ppm", "a.pgm"]:
    ffmpeg("-i", "av.mp4", "-frames:v", "1", name)
for shape in ["gray", "rgba", "pal8", "rgb48be"]:
    ffmpeg("-i", "av.mp4", "-frames:v", "1", "-pix_fmt", shape, f"{shape}.png")
for shape in ["gray", "yuvj422p", "yuvj444p"]:
    ffmpeg("-i", "av.mp4", "-frames:v", "1", "-pix_fmt", shape, f"{shape}.jpg")
ffmpeg("-i", "av.mp4", "-frames:v", "1", "-pix_fmt", "bgra", "bgra.bmp")
ffmpeg("-i", "a.srt", "a.vtt")

files = sorted(p.name for p in Path(".").iterdir())
failed = []
for name in files:
    try:
        same(name)
    except AssertionError as problem:
        failed.append(str(problem)[:900])
assert not failed, "\n".join(failed)

# ---- The other ways to print, byte for byte

for name in ["av.mp4", "sub.mkv", "vp9.webm", "av.ts", "tags.mp3", "a.opus", "a.wav", "a.png"]:
    for form in ["json", "csv", "default", "csv=p=0", "default=nw=1:nk=1", "default=noprint_wrappers=1:nokey=0", "csv=nk=0"]:
        same_text(name, *ALL, "-of", form)
    same_text(name, "-show_streams")
    same_text(name, "-show_format", "-print_format", "json")
for want in ["v", "a", "v:0", "a:0", "0", "1", "v:3", "s"]:
    same_text("sub.mkv", "-select_streams", want, "-show_streams", "-show_packets", "-of", "json")
for entries in ["format=duration", "stream=codec_name,width", "packet=pts_time,flags", "stream=index:format=size",
                "stream_tags=language", "format_tags", "stream=codec_name:stream_tags=language", "format=duration,size:format_tags=title",
                "stream_disposition=default", "format", "stream"]:
    for form in ["json", "csv=p=0", "default=nw=1:nk=1"]:
        same_text("sub.mkv", "-show_entries", entries, "-of", form)
same_text("av.mp4", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=s=x:p=0")
assert not failed, "\n".join(failed)
assert shown("-show_format", "-of", "json", "-i", "av.mp4") == shown("-of", "json", "-show_format", "av.mp4")
checks += 1

# The limit applies across selected streams, not to every stream separately.
for selection in ([], ["-select_streams", "a"], ["-select_streams", "v:0"]):
    for n in (0, 1, 5, 1000):
        interval = ["-read_intervals", f"%+#{n}", *selection]
        same_text("av.mp4", *interval, "-show_packets", "-show_streams", "-of", "json")
        same_text("av.mp4", *interval, "-count_packets", "-show_entries", "stream=index,nb_read_packets", "-of", "csv")
for bad in ("%+#", "%+#no", "%+#-1", "1%+#3", "%+#4,%+#2", "%+#2147483648"):
    refuse("-show_packets", "-read_intervals", bad, "av.mp4", say=b"read_intervals")
assert not failed, "\n".join(failed)

# ---- `--probe` on the files that had no probe before

for name, codec in [("a.mp3", "mp3"), ("a.opus", "opus"), ("vp9.webm", "vp9"), ("vp9.ivf", "vp9"), ("a.png", "png"),
                    ("a.jpg", "mjpeg"), ("a.h264", "h264"), ("a.hevc", "hevc"), ("a.srt", "subrip"), ("opus.mkv", "hevc"),
                    ("mp3.mkv", "h264"), ("flac.mkv", "h264"), ("hevc.ts", "hevc")]:
    probe = json.loads(shown("--probe", name))
    assert probe["streams"][0]["codec_name"] == codec, (name, probe["streams"][0])
    # ffprobe gives no length for these either, which `same` has compared.
    assert ("duration" in probe["format"]) == (name not in ["a.png", "a.h264", "a.hevc", "a.srt"]), name
    checks += 1

# Files whose later streams `--probe` left out, and the kinds of sound and layout it refused.
for name in files:
    probe = json.loads(shown("--probe", name))
    want = json.loads(ffprobe("-show_streams", "-of", "json", name))["streams"]
    assert [s["codec_name"] for s in probe["streams"]] == [s["codec_name"] for s in want], (name, probe["streams"])
    checks += 1

# ---- Single logical Ogg Vorbis streams

def vorbis_probe(name, samples):
    global checks
    args = [*ALL, "-count_packets", "-of", "json", name]
    want = json.loads(ffprobe(*args))
    got = json.loads(shown(*args))
    assert len(got["streams"]) == 1
    stream = got["streams"][0]
    assert stream["codec_name"] == "vorbis"
    assert stream == want["streams"][0], (name, stream, want["streams"][0])
    assert got["format"] == want["format"], (name, got["format"], want["format"])
    assert len(got["packets"]) == int(stream["nb_read_packets"])
    for i, (packet, ref) in enumerate(zip(got["packets"], want["packets"], strict=True)):
        assert packet == ref, (name, i, packet, ref)
    # Vorbis reports full block durations. The stream granule gives the
    # playable length, even if a short clip discards more than one block.
    assert stream["duration_ts"] == samples, (name, stream, samples)
    checks += 1


for rate, channels, duration in [(48000, 1, "0.35"), (44100, 2, "3.123"), (8000, 1, "0.3"), (48000, 1, "0.002")]:
    name = f"vorbis-{rate}-{duration}.ogg"
    ffmpeg("-f", "lavfi", "-i", f"sine=frequency=440:sample_rate={rate}:duration={duration}",
           "-ac", str(channels), "-metadata", "title=Ça va", "-metadata", "artist=Me",
           "-c:a", "libvorbis", name)
    vorbis_probe(name, round(rate * float(duration)))
shown("-i", "a.wav", "native.ogg")
vorbis_probe("native.ogg", int(json.loads(ffprobe("-show_streams", "-of", "json", "a.wav"))["streams"][0]["duration_ts"]))
ogg = Path("vorbis-44100-3.123.ogg").read_bytes()
for broken in (ogg[:40], ogg[:-1], ogg + ogg, ogg[:-1] + bytes([ogg[-1] ^ 1])):
    Path("broken.ogg").write_bytes(broken)
    refuse("-show_packets", "-of", "json", "broken.ogg", say=b"Ogg:")


# ---- Damaged and unsupported input

Path("empty").write_bytes(b"")
Path("text").write_bytes(b"hello there, this is no media file\n" * 20)
refuse("-show_format", "empty")
refuse("-show_format", "text")
refuse("-show_format", "missing.mp4")
refuse("-show_format", ".")
refuse("-show_format")
refuse("-show_format", "-of", "xml", "av.mp4")
refuse("-show_format", "-of", "json=x=1", "av.mp4")
refuse("-show_streams", "-select_streams", "x", "av.mp4")
refuse("-show_entries", "stream:nothing=a", "av.mp4")
refuse("-show_frames", "av.mp4")
refuse("-show_format", "av.mp4", "av.mkv")
for name in ["av.mp4", "av.mkv", "a.flac", "a.wav", "a.opus", "a.png", "a.jpg", "a.bmp", "vp9.ivf"]:
    Path("cut").write_bytes(Path(name).read_bytes()[:20])
    refuse("-show_streams", "cut")

# Cut and altered files either print a whole report or are refused. A crash or a hang fails the test.
rng = random.Random(7)
for name in files:
    whole = Path(name).read_bytes()
    for turn in range(6):
        data = bytearray(whole[: rng.randrange(1, len(whole))] if turn < 2 else whole)
        for _ in range(0 if turn < 2 else 12):
            data[rng.randrange(min(len(data), 400 if turn % 2 else len(data)))] = rng.choice([0, 1, 127, 128, 255, rng.randrange(256)])
        damaged = Path("damaged" + Path(name).suffix)
        damaged.write_bytes(data)
        run = bmpeg("-v", "error", *ALL, "-of", "json", damaged)
        old = bmpeg("--probe", damaged)
        assert old.returncode in (0, 1), (name, turn, "--probe", old.returncode, old.stderr[-500:])
        assert run.returncode in (0, 1), (name, turn, run.returncode, run.stderr[-500:])
        if run.returncode == 0:
            json.loads(run.stdout)
        else:
            assert run.stdout == b"" and b"bmpeg:" in run.stderr, (name, turn, run.stderr)
        checks += 1

print(f"ok: {checks} ffprobe checks")
