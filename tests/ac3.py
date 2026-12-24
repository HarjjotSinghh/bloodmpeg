"""Check AC-3 and E-AC-3 decoding, and the mix to two channels and one, against FFmpeg.

Usage: python3 tests/ac3.py out/bmpeg

FFmpeg encodes the fixtures and decodes them with its float decoder. bmpeg must agree within
TOLERANCE steps of 16 bits, in the samples it writes as floats and in those it writes as 16 bits.
The fixtures are tones, clicks and seeded noise. Never play them.
"""
import array
import math
import os
import random
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

# The largest difference at 16 bits. FFmpeg works in single precision and bmpeg in double.
TOLERANCE = 2
MEASURE = bool(os.environ.get("BMPEG_MEASURE"))
LAYOUTS = {"mono": 1, "stereo": 2, "2.1": 3, "3.0": 3, "3.0(back)": 3, "3.1": 4, "4.0": 4, "quad(side)": 4,
           "4.1": 5, "5.0(side)": 5, "5.1(side)": 6}


def command(*args):
    return subprocess.check_output([str(a) for a in args], timeout=120)


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", "-y", *args)


def bmpeg(*args, reject=None):
    Path(args[-1]).unlink(missing_ok=True)
    result = subprocess.run([binary, *map(str, args)], env={**os.environ, "PATH": "/nonexistent"},
                            capture_output=True, timeout=120)
    assert result.returncode == int(reject is not None), (args, result.returncode, result.stderr)
    if reject is not None:
        assert reject in result.stderr.decode(), (args, result.stderr)
        assert not Path(args[-1]).exists(), ("a refused conversion left its output", args)


def wav_parts(path):
    """Channels, rate, mask and sample bytes of a WAV file."""
    data = Path(path).read_bytes()
    at, fmt = 12, None
    while at + 8 <= len(data):
        tag, size = data[at:at + 4], struct.unpack_from("<I", data, at + 4)[0]
        body = data[at + 8:at + 8 + size]
        if tag == b"fmt ":
            kind, channels, rate = struct.unpack_from("<HHI", body)
            fmt = channels, rate, struct.unpack_from("<I", body, 20)[0] if kind == 0xFFFE else 0
        if tag == b"data":
            return fmt, body
        at += 8 + size + size % 2
    raise AssertionError("no data chunk in " + str(path))


def compare(label, source, tmp, *args):
    """Decodes with both, as floats and as 16 bits, and returns the number of comparisons."""
    for codec, kind, scale in (("pcm_f32le", "f", 32768.0), ("pcm_s16le", "h", 1)):
        ours, theirs = tmp / "ours.wav", tmp / "theirs.wav"
        # Without dither of its own, so that the 16-bit samples are the rounded floats.
        ffmpeg("-i", source, *args, "-c:a", codec, theirs)
        bmpeg("-i", source, *args, "-c:a", codec, ours)
        (mine, a), (other, b) = wav_parts(ours), wav_parts(theirs)
        x, y = array.array(kind, a), array.array(kind, b)
        worst = max((abs(p - q) for p, q in zip(x, y)), default=0) * scale
        loud = max(map(abs, y), default=0) * scale
        if MEASURE:
            print(f"{label} {codec}: {mine} {other} samples {len(x)} {len(y)} worst {worst:.3f} of {loud:.0f}")
            continue
        assert mine[:2] == other[:2] and (not mine[2] or not other[2] or mine[2] == other[2]), (label, mine, other)
        assert len(x) == len(y), (label, len(x), len(y))
        assert loud > 1000, (label, "the fixture is silent")
        assert worst <= TOLERANCE, (label, codec, worst)
    return 2


def source(path, channels, rate, seconds, seed):
    """Tones with a frequency of their own for every channel, noise that comes and goes, and clicks,
    which make the encoder switch to short blocks."""
    rng = random.Random(seed)
    out = array.array("h")
    for i in range(int(rate * seconds)):
        hiss = 4000 if (i // (rate // 7)) % 3 == 1 else 40
        for c in range(channels):
            v = 7000 * math.sin(2 * math.pi * (110 + 270 * c) * i / rate + c) + rng.uniform(-hiss, hiss)
            if i % (rate // 5) == 100 * c:
                v += 14000
            out.append(int(max(-32768, min(32767, v))))
    head = b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, channels, rate, rate * 2 * channels, 2 * channels, 16)
    body = head + b"data" + struct.pack("<I", len(out) * 2) + out.tobytes()
    path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)


def encode(tmp, name, codec, layout, rate, seconds, seed, *args):
    plain = tmp / "plain.wav"
    source(plain, LAYOUTS[layout], rate, seconds, seed)
    out = tmp / name
    # `pan` gives the channels their speakers without mixing them.
    speakers = "|".join(f"c{i}=c{i}" for i in range(LAYOUTS[layout]))
    ffmpeg("-i", plain, "-af", f"pan={layout}|{speakers}", "-c:a", codec, *args, out)
    return out


def decoding(tmp):
    count = 0
    for i, layout in enumerate(LAYOUTS):
        for codec in ("ac3", "eac3"):
            rate = (48000, 44100, 32000)[i % 3]
            made = encode(tmp, f"l{i}.{codec}", codec, layout, rate, 0.7, i)
            count += compare(f"{codec} {layout} {rate}", made, tmp)
            if LAYOUTS[layout] > 2:
                count += compare(f"{codec} {layout} -ac 2", made, tmp, "-ac", "2")
            if LAYOUTS[layout] > 1:
                count += compare(f"{codec} {layout} -ac 1", made, tmp, "-ac", "1")
    for i, (codec, layout, rate, args) in enumerate([
            ("ac3", "stereo", 48000, ["-b:a", "96k"]),
            ("ac3", "stereo", 44100, ["-b:a", "640k"]),
            ("ac3", "5.1(side)", 48000, ["-b:a", "224k"]),
            ("ac3", "5.1(side)", 48000, ["-b:a", "640k"]),
            ("ac3", "5.1(side)", 48000, ["-channel_coupling", "0"]),
            ("ac3", "5.1(side)", 48000, ["-b:a", "320k", "-cpl_start_band", "3"]),
            ("ac3", "stereo", 48000, ["-stereo_rematrixing", "0"]),
            ("ac3", "stereo", 48000, ["-dialnorm", "-10"]),
            ("ac3", "mono", 32000, ["-b:a", "32k"]),
            ("ac3_fixed", "5.1(side)", 48000, []),
            ("eac3", "stereo", 48000, ["-b:a", "64k"]),
            ("eac3", "5.1(side)", 48000, ["-b:a", "192k"]),
            ("eac3", "5.1(side)", 48000, ["-b:a", "1024k"]),
            ("eac3", "mono", 44100, ["-b:a", "40k"])]):
        suffix = "eac3" if codec == "eac3" else "ac3"
        made = encode(tmp, f"s{i}.{suffix}", codec, layout, rate, 0.7, 100 + i, *args)
        count += compare(f"{codec} {layout} {rate} {' '.join(args)}", made, tmp)
    return count


def levels(tmp):
    """The mix follows the levels that the stream names."""
    count = 0
    for i, args in enumerate([
            ["-center_mixlev", "0.707", "-surround_mixlev", "0.707"],
            ["-center_mixlev", "0.500", "-surround_mixlev", "0.000"],
            ["-dmix_mode", "loro", "-ltrt_cmixlev", "1.0", "-ltrt_surmixlev", "0.5",
             "-loro_cmixlev", "0.841", "-loro_surmixlev", "0.595"]]):
        for codec in ("ac3", "eac3"):
            if codec == "eac3" and i < 2:
                continue
            made = encode(tmp, f"m{i}.{codec}", codec, "5.1(side)", 48000, 0.5, 200 + i, *args)
            for channels in "2", "1":
                count += compare(f"{codec} levels {i} -ac {channels}", made, tmp, "-ac", channels)
    return count


def containers(tmp):
    count = 0
    for codec in ("ac3", "eac3"):
        raw = encode(tmp, f"c.{codec}", codec, "5.1(side)", 48000, 0.8, 300)
        for suffix in ("mp4", "m4a", "mov"):
            made = tmp / f"c.{suffix}"
            ffmpeg("-i", tmp / "plain.wav", "-c:a", codec, *(["-f", "mp4"] if suffix == "m4a" else []), made)
            count += compare(f"{codec} in {suffix}", made, tmp)
            count += compare(f"{codec} in {suffix} -ac 2", made, tmp, "-ac", "2")
        # A new video track keeps the sound, which goes to AAC.
        film = tmp / "film.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=64x64:r=25:d=0.8", "-i", tmp / "plain.wav", "-c:v", "libx264",
               "-c:a", codec, film)
        bmpeg("-i", film, "-c:v", "h264", "-c:a", "aac", tmp / "film_out.mp4")
        loud = [array.array("h", command("ffmpeg", "-v", "error", "-i", f, "-map", "0:a", "-ac", "1", "-f", "s16le", "-"))
                for f in (film, tmp / "film_out.mp4")]
        power = [math.sqrt(sum(v * v for v in x[4800:33600]) / 28800) for x in loud]
        assert 0.9 < power[1] / power[0] < 1.1, (codec, power)
        count += 1
        # Cuts, FLAC and AAC take the same road as a WAV file.
        bmpeg("-i", raw, tmp / "whole.wav")
        bmpeg("-i", raw, "-ss", "0.1", "-t", "0.3", tmp / "cut.wav")
        whole, cut = wav_parts(tmp / "whole.wav")[1], wav_parts(tmp / "cut.wav")[1]
        assert cut == whole[4800 * 12:19200 * 12]
        for suffix in ("m4a", "flac"):
            bmpeg("-i", raw, tmp / f"o.{suffix}")
            got = array.array("h", command("ffmpeg", "-v", "error", "-i", tmp / f"o.{suffix}", "-f", "s16le", "-"))
            want = array.array("h", whole)
            assert abs(len(got) - len(want)) <= 1024 * 6 * 2, (suffix, len(got), len(want))
        count += 3
    # Copied packets stay as they are.
    raw = encode(tmp, "p.ac3", "ac3", "stereo", 48000, 0.5, 301)
    for suffix in ("m4a", "mp4"):
        bmpeg("-i", raw, "-c:a", "copy", tmp / f"p.{suffix}")
        assert command("ffmpeg", "-v", "error", "-i", tmp / f"p.{suffix}", "-c", "copy", "-f", "ac3", "-") == raw.read_bytes()
        count += 1
    return count


def refusals(tmp):
    made = encode(tmp, "r.ac3", "ac3", "stereo", 48000, 0.5, 400)
    good = made.read_bytes()
    size = 768  # 192 kbit/s at 48 kHz
    assert good[size:size + 2] == b"\x0b\x77"
    bad, out = tmp / "bad.ac3", tmp / "bad.wav"
    cases = [(b"", "AC-3"), (b"\0" * 5000, "AC-3"), (good[:-7], "not whole"), (good[:3], "AC-3"),
             (good[:size] + b"xx" + good[size:], "AC-3"),
             (good[:size + 100] + bytes([good[size + 100] ^ 1]) + good[size + 101:], "AC-3")]
    other = encode(tmp, "r2.ac3", "ac3", "mono", 48000, 0.2, 401).read_bytes()
    cases.append((good + other, "change"))
    for data, reason in cases:
        bad.write_bytes(data)
        bmpeg("-i", bad, out, reject=reason)
    # Random damage always ends in an error, because every frame has a checksum.
    rng = random.Random(1)
    for i in range(40):
        changed = bytearray(good)
        changed[rng.randrange(len(good))] ^= 1 << rng.randrange(8)
        bad.write_bytes(changed)
        bmpeg("-i", bad, out, reject="AC-3")
    return len(cases) + 41


binary = os.path.abspath(sys.argv[1])
with tempfile.TemporaryDirectory() as directory:
    total = 0
    for part in (decoding, levels, containers, refusals):
        count = part(Path(directory))
        print(f"{part.__name__}: {count}")
        total += count
    print(f"ok {total} cases")
