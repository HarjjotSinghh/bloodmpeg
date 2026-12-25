"""Check the MP3 decoder against FFmpeg's.

Usage: python3 tests/mp3_decode.py out/bmpeg

FFmpeg makes the files and decodes them, and bmpeg must give the same number of samples and the same
samples up to LIMIT. bmpeg runs without a PATH, so no other program can help it. Never play the fixtures:
some hold noise at full volume.

LIMIT is 2 steps of a 16-bit sample. Both decoders calculate with 32-bit floating-point numbers and round
at the end, so a value close to the middle between two steps may go either way: over 200 files the largest
difference was 1. The second step is for processors that round differently.
"""
import array
import math
import os
import random
import struct
import subprocess
import sys
import tempfile
import wave
from operator import sub
from pathlib import Path

LIMIT = 2
RATES = (48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000)


def command(*args):
    return subprocess.run([str(a) for a in args], check=True, capture_output=True, timeout=120).stdout


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", "-y", *args)


def bmpeg(*args, codes=(0,), limit=60):
    done = subprocess.run([binary, "-y", *(str(a) for a in args)], env={**os.environ, "PATH": "/nonexistent"},
                          capture_output=True, timeout=limit)
    assert done.returncode in codes, (args, done.returncode, done.stderr[-300:])
    return done


def samples(data):
    out = array.array("h", data)
    if sys.byteorder == "big":
        out.byteswap()
    return out


def read_wav(path):
    with wave.open(str(path)) as w:
        assert w.getsampwidth() == 2, path
        return w.getframerate(), w.getnchannels(), samples(w.readframes(w.getnframes()))


def signal(kind, rate, channels, seconds):
    """One of the sounds that lead an encoder to different tools. The channels are alike but not equal."""
    rng = random.Random(f"{kind} {rate} {channels}")
    count = int(rate * seconds)
    out = array.array("h")
    low = [0.0] * channels
    for i in range(count):
        t = i / rate
        both = rng.random() * 2 - 1
        for c in range(channels):
            if kind == "tones":
                v = 0.4 * math.sin(2 * math.pi * 440 * t) + 0.3 * math.sin(2 * math.pi * (0.31 + 0.02 * c) * rate * t)
            elif kind == "noise":
                v = 0.9 * (rng.random() * 2 - 1)
            elif kind == "clicks":
                # Bursts out of near silence need short blocks.
                v = both * math.exp(-(i % (rate // 9)) / (rate * 0.004)) * (1 - 0.3 * c)
            elif kind == "loud":
                v = 1.4 * math.sin(2 * math.pi * 210 * t) + 0.4 * both
            elif kind == "speech":
                # A buzz with a moving formant, noise between, and pauses.
                buzz = sum(math.sin(2 * math.pi * 130 * n * t) / n for n in range(1, 9))
                low[c] += (both - low[c]) * 0.2
                part = int(t * 7) % 4
                v = (0.3 * buzz, 0.5 * low[c], 0.2 * buzz * (1 + math.sin(40 * t)), 0.0)[part] * (1 - 0.1 * c)
            else:
                v = 0.0
            out.append(max(-32768, min(32767, round(v * 32767))))
    return out


def make(d, kind, rate, channels, *options, seconds=0.45, name="in.mp3"):
    with wave.open(str(d / "in.wav"), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(signal(kind, rate, channels, seconds).tobytes())
    ffmpeg("-i", d / "in.wav", *options, d / name)
    return d / name


def compare(ours, theirs, what, limit=LIMIT):
    assert len(ours) == len(theirs), (what, "samples", len(ours), "instead of", len(theirs))
    worst = max(map(abs, map(sub, ours, theirs)), default=0)
    assert worst <= limit, (what, "differs by", worst)
    seen.append(worst)


def check(d, path, what, options=(), limit=LIMIT):
    """Decodes one file with both programs."""
    out = d / "o.wav"
    bmpeg("-i", path, "-vn", *options, "-c:a", "pcm_s16le", out)
    rate, channels, ours = read_wav(out)
    theirs = samples(ffmpeg("-i", path, "-vn", *options, "-f", "s16le", "-c:a", "pcm_s16le", "-ar", rate, "-ac", channels, "-"))
    compare(ours, theirs, what, limit)
    return ours


def rate_cases(d):
    """Every sample rate with one and two channels, and every kind of sound."""
    kinds = ("tones", "noise", "clicks", "loud", "speech", "silence")
    count = 0
    for i, rate in enumerate(RATES):
        for channels in (1, 2):
            for kind in (kinds[(i + channels) % 6], kinds[(i + channels + 3) % 6]):
                check(d, make(d, kind, rate, channels), (rate, channels, kind))
                count += 1
    return count


def bitrate_cases(d):
    """The bitrates of both generations of the format, and those that change from frame to frame."""
    count = 0
    for rate, rates in ((44100, (32, 56, 96, 160, 256, 320)), (22050, (8, 24, 64, 160)), (8000, (8, 32, 64))):
        for i, kbit in enumerate(rates):
            kind = ("speech", "clicks", "tones", "noise")[i % 4]
            check(d, make(d, kind, rate, 2, "-b:a", f"{kbit}k"), (rate, kbit))
            count += 1
    for options in (["-q:a", "0"], ["-q:a", "5"], ["-q:a", "9"], ["-abr", "1", "-b:a", "96k"],
                    ["-joint_stereo", "0"], ["-reservoir", "0"], ["-b:a", "64k", "-compression_level", "9"]):
        for kind in ("clicks", "speech"):
            check(d, make(d, kind, 44100, 2, *options), (options, kind))
            count += 1
    return count


def tag_cases(d):
    """The silence that the encoder added is cut off only when a LAME tag tells how much it is."""
    count = 0
    for options in (["-write_xing", "0"], ["-id3v2_version", "0"], ["-write_id3v1", "1", "-metadata", "title=a"],
                    ["-metadata", "title=" + "x" * 3000]):
        check(d, make(d, "tones", 48000, 2, *options), options)
        count += 1
    for seconds in (0.001, 0.02, 0.0261, 0.1, 1.003):
        made = check(d, make(d, "noise", 44100, 1, seconds=seconds), seconds)
        # LAME needs some silence at the end, so a very short sound does not say its length.
        assert len(made) == int(44100 * seconds) or seconds == 0.001, (seconds, len(made))
        count += 1
    return count


def frames(data):
    """The offset and size of every frame of a plain file without tags."""
    table = {True: (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
             False: (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)}
    at, out = 0, []
    while at + 4 <= len(data):
        version = data[at + 1] >> 3 & 3
        rate = (44100, 48000, 32000)[data[at + 2] >> 2 & 3] >> {3: 0, 2: 1, 0: 2}[version]
        size = (144 if version == 3 else 72) * 1000 * table[version == 3][data[at + 2] >> 4] // rate + (data[at + 2] >> 1 & 1)
        out.append((at, size))
        at += size
    return out


def get(data, at, n):
    return sum((data[(at + i) // 8] >> (7 - (at + i) % 8) & 1) << (n - 1 - i) for i in range(n))


def put(data, at, n, value):
    for i in range(n):
        p, bit = at + i, value >> (n - 1 - i) & 1
        data[p // 8] = data[p // 8] & ~(0x80 >> p % 8) | bit << (7 - p % 8)


def granules(data, at):
    """The bit offset of every granule and channel in the side information of a frame, and the kind of file."""
    first = data[at + 1] >> 3 & 3 == 3
    channels = 1 if data[at + 3] >> 6 == 3 else 2
    start = (at + 4) * 8
    start += (9 + (5 if channels == 1 else 3) + 4 * channels) if first else (8 + channels)
    size = 59 if first else 63
    return [start + i * size for i in range(channels * (2 if first else 1))], 33 if first else 38


def patched(d, source, change, name):
    data = bytearray(source.read_bytes())
    for i, (at, _) in enumerate(frames(data)):
        change(data, at, i)
    path = d / name
    path.write_bytes(data)
    return path


def tool_cases(d):
    """Tools that LAME does not use. Bits that change no lengths are set in its files."""
    rng = random.Random(11)

    def intensity(value):
        def change(data, at, _):
            data[at + 3] = data[at + 3] & 0xCF | value << 4
        return change

    def gains(data, at, _):
        """The scale of the scale factors, the preset for high bands, and the volume of each short window."""
        places, switch = granules(data, at)
        for p in places:
            if get(data, p + switch, 1) and get(data, p + switch + 1, 2) == 2:
                put(data, p + switch + 14, 9, rng.randrange(512))
            if switch == 33:
                put(data, p + 56, 1, rng.randrange(2))
                put(data, p + 57, 1, rng.randrange(2))
            else:
                put(data, p + 61, 1, rng.randrange(2))

    def mixed(data, at, _):
        """Long blocks at the bottom of short ones. What was meant for short ones becomes noise, but the same noise."""
        places, switch = granules(data, at)
        for p in places:
            if get(data, p + switch, 1) and get(data, p + switch + 1, 2) == 2:
                put(data, p + switch + 3, 1, 1)

    count = 0
    plain = ["-write_xing", "0", "-id3v2_version", "0"]
    for rate, kbit in ((44100, 64), (48000, 96), (32000, 48), (22050, 32), (24000, 40), (16000, 24), (11025, 16), (8000, 16)):
        for kind in ("speech", "clicks"):
            source = make(d, kind, rate, 2, *plain, "-b:a", f"{kbit}k", "-joint_stereo", "1", name="plain.mp3")
            for name, change in (("intensity", intensity(1)), ("both", intensity(3)), ("gains", gains), ("mixed", mixed)):
                path = patched(d, source, change, "patched.mp3")
                # The new block shape turns some scale factors into sound up to 12 times too loud, where a
                # 32-bit number is that much coarser. Over all cases the largest difference was 3.
                check(d, path, (rate, kind, name), limit=4 if name == "mixed" else LIMIT)
                count += 1
    return count


def free_cases(d):
    """Free format, which FFmpeg refuses. A file whose frames do not tell their size sounds the same."""
    count = 0
    for rate, kbit in ((48000, 128), (32000, 64), (24000, 56)):
        source = make(d, "clicks", rate, 2, "-write_xing", "0", "-id3v2_version", "0", "-b:a", f"{kbit}k", name="plain.mp3")

        def change(data, at, _):
            data[at + 2] &= 0x0F
        path = patched(d, source, change, "free.mp3")
        bmpeg("-i", path, d / "free.wav")
        bmpeg("-i", source, d / "plain.wav")
        assert read_wav(d / "free.wav") == read_wav(d / "plain.wav"), (rate, kbit)
        count += 1
    return count


def container_cases(d):
    """The same sound inside films and sound files, and through filters."""
    source = make(d, "speech", 44100, 2, seconds=1.2)
    count = 0
    for ending in ("mp4", "mov", "mkv", "avi", "flv"):
        path = d / f"c.{ending}"
        ffmpeg("-f", "lavfi", "-i", "testsrc=s=64x48:r=25:d=1.4", "-i", source, "-c:v", "libx264", "-bf", "0",
               "-pix_fmt", "yuv420p", "-c:a", "copy", path)
        check(d, path, ending)
        count += 1
    for options in (["-af", "volume=0.5"], ["-ss", "0.3", "-t", "0.4"], ["-ac", "1"]):
        check(d, source, options, options)
        count += 1
    return count


def damage_cases(d):
    """Files with wrong bytes give sound of the right length or an error, in a short time."""
    rng = random.Random(3)
    count = 0
    for rate, channels, kind in ((44100, 2, "clicks"), (22050, 2, "speech"), (8000, 1, "noise")):
        source = make(d, kind, rate, channels, "-write_xing", "0", "-id3v2_version", "0")
        good = source.read_bytes()
        bmpeg("-i", source, d / "o.wav")
        length = len(read_wav(d / "o.wav")[2])
        places = frames(good)
        for round_ in range(40):
            bad = bytearray(good)
            if round_ % 4 == 0:
                bad = bad[:rng.randrange(1, len(bad))]
            for _ in range(rng.choice((1, 4, 40))):
                bad[rng.randrange(len(bad))] = rng.randrange(256)
            if round_ % 4 == 1:
                # Headers stay whole, so the length is known.
                for at, _ in places:
                    bad[at:at + 4] = good[at:at + 4]
            (d / "bad.mp3").write_bytes(bad)
            (d / "o.wav").unlink(missing_ok=True)
            done = bmpeg("-i", d / "bad.mp3", d / "o.wav", codes=(0,) if round_ % 4 == 1 else (0, 1), limit=20)
            if round_ % 4 == 1:
                assert len(read_wav(d / "o.wav")[2]) == length, (rate, round_)
            elif done.returncode == 1:
                assert done.stderr.startswith(b"bmpeg:"), done.stderr[:200]
            count += 1
    return count


def main():
    failed = 0
    for case in (rate_cases, bitrate_cases, tag_cases, tool_cases, free_cases, container_cases, damage_cases):
        with tempfile.TemporaryDirectory(prefix="bmpeg-mp3-") as name:
            try:
                print(f"ok   {case.__name__}: {case(Path(name))} cases", flush=True)
            except (AssertionError, OSError, subprocess.SubprocessError) as error:
                failed += 1
                print(f"FAIL {case.__name__}: {error!r}", flush=True)
    print(f"{len(seen)} files compared, largest difference {max(seen, default=0)} at 16 bits")
    return 1 if failed else 0


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_file():
        sys.exit(__doc__)
    binary = os.path.abspath(sys.argv[1])
    seen = []
    sys.exit(main())
