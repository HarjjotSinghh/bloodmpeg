"""Compares raw samples, WAV files with older codings and standard input with FFmpeg.

Usage: python3 tests/raw_sound.py [path/to/bmpeg]
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

binary = str(Path(sys.argv[1] if len(sys.argv) > 1 else "out/bmpeg").resolve())
work = tempfile.TemporaryDirectory(prefix="bmpeg-raw-sound-")
os.chdir(work.name)
failed = []
count = 0

RAW = ["s8", "u8", "alaw", "mulaw", "f32le", "f32be", "f64le", "f64be"]
RAW += [sign + bits + end for sign in "su" for bits in ("16", "24", "32") for end in ("le", "be")]
OLD_WAV = ["pcm_u8", "pcm_alaw", "pcm_mulaw", "pcm_f64le"]


def ffmpeg(*args, data=None):
    return subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *args], input=data, stdout=subprocess.PIPE, check=True, timeout=300).stdout


def bmpeg(*args, data=None):
    return subprocess.run([binary, *args], env={**os.environ, "PATH": "/nonexistent"}, input=data, capture_output=True, timeout=300)


def check(name, good, why=""):
    global count
    count += 1
    if not good:
        failed.append(name)
        print(f"FAIL {name}: {why}")


def ran(name, result):
    check(name, result.returncode == 0, result.stderr.decode()[-300:])
    return result.returncode == 0


def same(name, args, data=None, exact=()):
    """Runs the same command line in both, to standard output or to a file."""
    want = ffmpeg(*args, *exact, "-", data=data)
    got = bmpeg(*args, "-", data=data)
    if ran(name, got):
        check(name + " bytes", got.stdout == want, f"{len(got.stdout)} bytes, not {len(want)}")


def leftovers(name):
    check(name + " leaves no files", not list(Path(".").glob("*.tmp.*")), str(list(Path(".").glob("*.tmp.*"))))


ffmpeg("-f", "lavfi", "-i", "aevalsrc='0.9*sin(2*PI*330*t)+0.05*random(0)|0.7*sin(2*PI*523*t)*sin(3*t)':s=44100:d=1.003", "-c:a", "pcm_f32le", "in.wav")
ffmpeg("-i", "in.wav", "-c:a", "pcm_s16le", "s16.wav")
ffmpeg("-i", "in.wav", "-c:a", "pcm_s32le", "s32.wav")

# Raw samples out of 16-bit, 32-bit and float sound, and back in again.
for name in RAW:
    plain = "s16.wav" if name[1:] in ("8", "16le", "16be") or name.endswith("law") else "in.wav" if name[0] == "f" else "s32.wav"
    if name[1:3] == "24":
        ffmpeg("-i", "in.wav", "-c:a", "pcm_s24le", "s24.wav")
        plain = "s24.wav"
    same(f"{name} out", ["-i", plain, "-f", name])
    ffmpeg("-i", plain, "-f", name, f"x.{name}")
    if name != "f64le" and name != "f64be":
        back = {"s16.wav": "s16le", "s24.wav": "s24le", "s32.wav": "s32le", "in.wav": "f32le"}[plain]
        same(f"{name} in", ["-f", name, "-ar", "44100", "-ac", "2", "-i", f"x.{name}", "-f", back])
    for codec in ("s16le", "s32le"):
        if plain == "s16.wav" and codec == "s16le":
            same(f"{name} to {codec}", ["-f", name, "-ar", "8000", "-ac", "1", "-i", f"x.{name}", "-c:a", "pcm_" + codec, "-f", codec])
    leftovers(name)

# -c copy keeps what the input has.
same("raw copy", ["-i", "s16.wav", "-c:a", "copy", "-f", "s16le"])
same("raw to raw copy", ["-f", "s16be", "-ar", "44100", "-ac", "2", "-i", "x.s16be", "-c", "copy", "-f", "s16be"])

# WAV files with older codings. FFmpeg leaves its own name out with +bitexact, so whole files compare.
for codec in OLD_WAV:
    for channels, rate in ((1, 8000), (2, 44100), (2, 96000), (6, 48000)):
        name = f"{codec} {channels} channels at {rate}"
        source = "f.wav" if codec == "pcm_f64le" else "s.wav"
        ffmpeg("-i", "in.wav", "-t", "0.30007", "-ar", str(rate), "-ac", str(channels), "-c:a", "pcm_f32le", "f.wav")
        ffmpeg("-i", "f.wav", "-c:a", "pcm_s16le", "s.wav")
        ffmpeg("-i", source, "-c:a", codec, "-fflags", "+bitexact", "-flags:a", "+bitexact", "want.wav")
        got = bmpeg("-y", "-i", source, "-c:a", codec, "got.wav")
        if ran(name + " out", got):
            want, have = Path("want.wav").read_bytes(), Path("got.wav").read_bytes()
            check(name + " file", want == have, f"{len(have)} bytes, not {len(want)}: {have[:70].hex()} not {want[:70].hex()}")
            check(name + " message", b".tmp." not in got.stderr and b"wrote got.wav" in got.stderr, got.stderr.decode()[-200:])
        # Files from FFmpeg have a LIST part and a size that is not the rest of the file.
        ffmpeg("-i", source, "-c:a", codec, "-metadata", "title=odd", "old.wav")
        if channels <= 2:
            same(name + " in", ["-i", "old.wav", "-c:a", "pcm_f32le" if codec == "pcm_f64le" else "pcm_s16le", "-f", "f32le" if codec == "pcm_f64le" else "s16le"])
    leftovers(codec)
if ran("u8 copy", bmpeg("-y", "-i", "old.wav", "-c:a", "flac", "f64.flac")) and ran("alaw", bmpeg("-y", "-i", "s16.wav", "-c:a", "pcm_alaw", "a.wav")):
    ran("wav copy", bmpeg("-y", "-i", "a.wav", "-c:a", "copy", "b.wav"))
    check("wav copy bytes", Path("a.wav").read_bytes() == Path("b.wav").read_bytes())

# Files through standard input, told apart by what they hold.
ffmpeg("-f", "lavfi", "-i", "testsrc2=s=128x96:r=10:d=1", "-i", "s16.wav", "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "a.mp4")
ffmpeg("-i", "a.mp4", "-c", "copy", "a.mkv")
ffmpeg("-i", "a.mp4", "-an", "-c:v", "mpeg4", "a.avi")
ffmpeg("-i", "s16.wav", "-c:a", "flac", "a.flac")
ffmpeg("-i", "s16.wav", "-c:a", "libmp3lame", "-id3v2_version", "0", "a.mp3")
ffmpeg("-i", "s16.wav", "-c:a", "aac", "a.aac")
ffmpeg("-i", "s16.wav", "-c:a", "ac3", "a.ac3")
ffmpeg("-i", "s16.wav", "-ar", "48000", "-c:a", "libopus", "a.opus")
ffmpeg("-i", "a.mp4", "-an", "-pix_fmt", "yuv420p", "a.y4m")
ffmpeg("-i", "a.mp4", "-an", "-c:v", "copy", "a.h264")
for path in ("s16.wav", "a.wav", "a.flac", "a.mp3", "a.aac", "a.ac3", "a.opus", "a.mp4", "a.mkv"):
    if bmpeg("-y", "-i", path, "-vn", "-c:a", "pcm_s16le", "direct.wav").returncode:
        check(path + " by name", False, "refused")
        continue
    for dash in ("-", "pipe:0", "pipe:"):
        if ran(f"{path} through {dash}", bmpeg("-y", "-i", dash, "-vn", "-c:a", "pcm_s16le", "piped.wav", data=Path(path).read_bytes())):
            check(f"{path} through {dash} is the same", Path("piped.wav").read_bytes() == Path("direct.wav").read_bytes())
for path in ("a.mp4", "a.mkv", "a.avi", "a.y4m", "a.h264"):
    ran(path + " by name", bmpeg("-y", "-i", path, "-an", "direct.y4m"))
    if ran(f"{path} through a pipe", bmpeg("-y", "-i", "-", "-an", "piped.y4m", data=Path(path).read_bytes())):
        check(f"{path} through a pipe is the same", Path("piped.y4m").read_bytes() == Path("direct.y4m").read_bytes())
ran("named y4m", bmpeg("-y", "-f", "yuv4mpegpipe", "-i", "pipe:0", "-an", "piped.y4m", data=Path("a.y4m").read_bytes()))
ran("named mp3", bmpeg("-y", "-f", "mp3", "-i", "pipe:0", "piped.wav", data=Path("a.mp3").read_bytes()))
ran("named by the user", bmpeg("-y", "-f", "flac", "-i", "a.flac", "piped.wav"))
same("raw through a pipe", ["-f", "s16le", "-ar", "16000", "-ac", "1", "-i", "-", "-c:a", "pcm_alaw", "-f", "alaw"], data=Path("x.s16le").read_bytes()[:30001])
ran("raw to mp3", bmpeg("-y", "-f", "s16le", "-ar", "44100", "-ac", "2", "-i", "x.s16le", "-b:a", "128k", "raw.mp3"))
ran("raw sound for pictures", bmpeg("-y", "-i", "a.mp4", "-f", "f32le", "-ar", "44100", "-ac", "2", "-i", "x.f32le", "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-shortest", "both.mp4"))
leftovers("pipes")


def refused(name, words, *args, data=b""):
    got = bmpeg(*args, data=data)
    text = got.stderr.decode()
    check(name, got.returncode != 0 and words in text and ".tmp." not in text, text[-300:])
    leftovers(name)


Path("there.raw").write_bytes(b"keep")
refused("existing output", "already exists: there.raw", "-i", "s16.wav", "-f", "s16le", "there.raw")
check("existing output is kept", Path("there.raw").read_bytes() == b"keep")
refused("empty input", "standard input is empty", "-i", "-", "no.wav")
refused("unknown input", "name it with -f", "-i", "-", "no.wav", data=b"what is this text, please?")
refused("no samples", "holds no sound", "-f", "s16le", "-i", "-", "no.wav")
refused("copy to raw", "-c copy", "-i", "a.mp3", "-c", "copy", "-f", "s16le", "no.raw")
refused("codec against format", "raw format", "-i", "s16.wav", "-c:a", "pcm_u8", "-f", "s16le", "no.raw")
refused("copy against format", "raw format", "-i", "s16.wav", "-c:a", "copy", "-f", "u8", "no.raw")
refused("missing raw file", "none.raw", "-f", "s16le", "-i", "none.raw", "no.wav")
Path("broken.wav").write_bytes(Path("a.wav").read_bytes()[:30])
refused("broken file", "", "-y", "-i", "broken.wav", "no.wav")
for i in range(12, 60):
    data = bytearray(Path("a.wav").read_bytes()[:400])
    data[i] ^= 0xff
    Path("broken.wav").write_bytes(data)
    check(f"changed byte {i}", bmpeg("-y", "-i", "broken.wav", "no.wav").returncode in (0, 1))
leftovers("broken files")

print(f"raw_sound: {count - len(failed)} passed, {len(failed)} failed")
sys.exit(bool(failed))
