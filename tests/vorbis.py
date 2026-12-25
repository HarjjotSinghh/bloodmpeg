"""Check Vorbis decoding from Ogg against FFmpeg's own decoder.

Usage: python3 tests/vorbis.py out/bmpeg

libvorbis and FFmpeg's encoder make the fixtures. bmpeg must agree with FFmpeg's float decoder
within TOLERANCE steps of 16 bits, in the samples it writes as floats and in those it writes as
16 bits. bmpeg gives as many samples as the Ogg positions name, which is as many as went into the
encoder. FFmpeg's decoder rounds the end to whole blocks, or drops one too many when all the sound
is on one page, so its length is only held to within BLOCK samples. The fixtures are tones, clicks
and seeded noise. Never play them.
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
# The longest block that the encoders here use.
BLOCK = 2048
MEASURE = bool(os.environ.get("BMPEG_MEASURE"))
LAYOUTS = ["mono", "stereo", "3.0", "quad", "5.0", "5.1", "6.1", "7.1"]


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


def compare(label, made, frames, tmp, *args):
    """Decodes with both, as floats and as 16 bits, and returns the number of comparisons. The file
    holds `frames` samples per channel."""
    for codec, kind, scale in (("pcm_f32le", "f", 32768.0), ("pcm_s16le", "h", 1)):
        ours, theirs = tmp / "ours.wav", tmp / "theirs.wav"
        ffmpeg("-c:a", "vorbis", "-i", made, *args, "-c:a", codec, theirs)
        bmpeg("-i", made, *args, "-c:a", codec, ours)
        (mine, a), (other, b) = wav_parts(ours), wav_parts(theirs)
        x, y = array.array(kind, a), array.array(kind, b)
        worst = max((abs(p - q) for p, q in zip(x, y)), default=0) * scale
        loud = max(map(abs, y), default=0) * scale
        if MEASURE:
            print(f"{label} {codec}: {mine} {other} samples {len(x)} {len(y)} worst {worst:.3f} of {loud:.0f}")
            continue
        assert mine[:2] == other[:2] and (not mine[2] or not other[2] or mine[2] == other[2]), (label, mine, other)
        assert len(x) == frames * mine[0], (label, len(x) / mine[0], frames)
        assert abs(len(x) - len(y)) <= BLOCK * mine[0], (label, len(x), len(y))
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


def encode(tmp, name, channels, rate, seconds, seed, *args, codec="libvorbis"):
    plain, out = tmp / "plain.wav", tmp / name
    source(plain, channels, rate, seconds, seed)
    speakers = "|".join(f"c{i}=c{i}" for i in range(channels))
    ffmpeg("-i", plain, "-af", f"pan={LAYOUTS[channels - 1]}|{speakers}", "-c:a", codec,
           *(["-strict", "-2"] if codec == "vorbis" else []), *args, out)
    return out


def decoding(tmp):
    count = 0
    for channels in range(1, 9):
        made = encode(tmp, f"c{channels}.ogg", channels, 48000, 0.6, channels)
        count += compare(LAYOUTS[channels - 1], made, 28800, tmp)
    for i, rate in enumerate((8000, 11025, 16000, 22050, 32000, 44100, 96000)):
        for quality in ("-1", "4", "10"):
            made = encode(tmp, f"r{i}.ogg", 1 + i % 2, rate, 0.5, 20 + i, "-q:a", quality)
            count += compare(f"{rate} Hz quality {quality}", made, rate // 2, tmp)
    # The bitrate management of libvorbis cuts packets short.
    made = encode(tmp, "b.ogg", 2, 44100, 0.8, 40, "-b:a", "96k", "-maxrate", "100k", "-minrate", "90k")
    count += compare("managed bitrate", made, 35280, tmp)
    # FFmpeg's encoder uses other codebooks, block sizes and residues.
    for rate in (44100, 48000, 22050):
        made = encode(tmp, "n.ogg", 2, rate, 0.6, 50, codec="vorbis")
        count += compare(f"FFmpeg's encoder at {rate}", made, int(rate * 0.6), tmp)
    for samples in (1, 100, 1000, 4096):
        made = encode(tmp, "short.ogg", 2, 48000, samples / 48000 + 1e-7, 60)
        bmpeg("-i", made, tmp / "b.wav")
        assert len(wav_parts(tmp / "b.wav")[1]) == samples * 4, samples
        count += 1
    return count


# ---- Pages by hand

def checksum(page):
    value = 0
    for byte in page:
        value ^= byte << 24
        for _ in range(8):
            value = (value << 1 ^ (0x04C11DB7 if value >> 31 else 0)) & 0xFFFFFFFF
    return value


def pages(data):
    out, at = [], 0
    while at < len(data):
        laces = data[at + 27:at + 27 + data[at + 26]]
        end = at + 27 + len(laces) + sum(laces)
        out.append(bytearray(data[at:end]))
        at = end
    return out


def sealed(page):
    page[22:26] = bytes(4)
    page[22:26] = struct.pack("<I", checksum(page))
    return page


def moved(page, position):
    page[6:14] = struct.pack("<q", position)
    return sealed(page)


def edits(tmp):
    """Positions on the pages drop samples at the start and at the end."""
    count = 0
    made = encode(tmp, "e.ogg", 2, 48000, 1.5, 70, "-page_duration", "200000")
    whole = pages(made.read_bytes())
    assert len(whole) >= 5
    changed = tmp / "changed.ogg"
    last = struct.unpack("<q", whole[-1][6:14])[0]
    assert last == 72000
    for cut in (1, 100, 700):
        copy = [bytearray(p) for p in whole]
        moved(copy[-1], last - cut)
        changed.write_bytes(b"".join(copy))
        count += compare(f"end {cut} earlier", changed, 72000 - cut, tmp)
    # A stream that was cut out of a longer one starts at a later position.
    copy = [bytearray(p) for p in whole]
    for page in copy[2:]:
        moved(page, struct.unpack("<q", page[6:14])[0] + 480000)
    changed.write_bytes(b"".join(copy))
    count += compare("late start", changed, 72000, tmp)
    # The last position may be any number, also after samples were dropped at the start. Past the end
    # it cuts nothing, so the padding of the last block stays.
    copy = [bytearray(p) for p in whole]
    moved(copy[-1], -2)
    changed.write_bytes(b"".join(copy))
    bmpeg("-i", changed, tmp / "padded.wav")
    padded = len(wav_parts(tmp / "padded.wav")[1])
    assert last * 4 <= padded <= (last + BLOCK) * 4, padded
    moved(copy[2], struct.unpack("<q", copy[2][6:14])[0] - 100)
    changed.write_bytes(b"".join(copy))
    bmpeg("-i", changed, tmp / "far.wav")
    far = len(wav_parts(tmp / "far.wav")[1])
    assert far == padded - 100 * 4, (far, padded)
    # -ss, -t and mixes run on the decoded sound.
    bmpeg("-i", made, tmp / "whole.wav")
    bmpeg("-i", made, "-ss", "0.25", "-t", "0.5", tmp / "cut.wav")
    assert wav_parts(tmp / "cut.wav")[1] == wav_parts(tmp / "whole.wav")[1][12000 * 4:36000 * 4]
    count += compare("-ac 1", made, 72000, tmp, "-ac", "1")
    for suffix in ("m4a", "aac", "flac"):
        bmpeg("-i", made, tmp / f"o.{suffix}")
        rate = command("ffprobe", "-v", "error", "-show_entries", "stream=sample_rate,channels", "-of", "csv=p=0",
                       tmp / f"o.{suffix}")
        assert rate.strip() == b"48000,2", rate
    return count + 6


def webm(tmp):
    """Beside WebM video the sound becomes Opus."""
    made = encode(tmp, "w.ogg", 2, 44100, 1.0, 90)
    video, out = tmp / "v.webm", tmp / "both.webm"
    ffmpeg("-f", "lavfi", "-i", "testsrc=s=64x48:r=10:d=1", "-c:v", "libvpx-vp9", "-pix_fmt", "yuv420p", video)
    bmpeg("-i", video, "-i", made, "-c:v", "copy", out)
    names = command("ffprobe", "-v", "error", "-show_entries", "stream=codec_name", "-of", "csv=p=0", out)
    assert names.split() == [b"vp9", b"opus"], names
    heard = ffmpeg("-i", out, "-map", "0:a", "-f", "s16le", "-ac", "1", "-ar", "48000", "-")
    assert abs(len(heard) // 2 - 48000) <= 960, len(heard)
    levels = array.array("h", heard)
    assert max(levels) > 1000, max(levels)
    bmpeg("-i", video, "-i", made, "-c:v", "copy", "-c:a", "copy", tmp / "copied.webm", reject="requires Opus")
    return 2


def chains(tmp):
    """Streams one after the other sound like the files joined, each cut by its own positions."""
    names = []
    for i, frames in enumerate((40000, 1000, 30011)):
        names.append(encode(tmp, f"chain{i}.ogg", 2, 44100, frames / 44100 + 1e-7, 100 + i, "-serial_offset", str(i + 1)))
    whole, joined = tmp / "chain.ogg", b""
    whole.write_bytes(b"".join(n.read_bytes() for n in names))
    for name in names:
        bmpeg("-i", name, tmp / "link.wav")
        joined += wav_parts(tmp / "link.wav")[1]
    bmpeg("-i", whole, tmp / "chain.wav")
    assert wav_parts(tmp / "chain.wav")[1] == joined and len(joined) == 71011 * 4, len(joined)
    ffmpeg("-i", whole, tmp / "theirs.wav")
    theirs = len(wav_parts(tmp / "theirs.wav")[1]) // 4
    assert abs(theirs - 71011) <= 3 * BLOCK, theirs
    other = encode(tmp, "other.ogg", 1, 44100, 0.2, 104)
    whole.write_bytes(names[0].read_bytes() + other.read_bytes())
    bmpeg("-i", whole, tmp / "chain.wav", reject="chained")
    whole.write_bytes(names[0].read_bytes() + names[1].read_bytes()[:3000])
    bmpeg("-i", whole, tmp / "chain.wav", reject="Ogg")
    return 4


def refusals(tmp):
    made = encode(tmp, "r.ogg", 2, 44100, 1.2, 80, "-page_duration", "200000")
    good = made.read_bytes()
    parts = pages(good)
    bad, out = tmp / "bad.ogg", tmp / "bad.wav"
    hurt = bytearray(good)
    hurt[len(good) // 2] ^= 1
    cases = [(bytes(hurt), "damaged Ogg page"), (good[:-9], "truncated"), (good[:60], "Vorbis"),
             (parts[0] + good, "multiplexed"), (b"".join(parts[:3] + parts[4:]), "missing Ogg page"),
             (b"".join(parts[:1]), "before its sound"), (good + b"tail", "Ogg")]
    for data, reason in cases:
        bad.write_bytes(data)
        bmpeg("-i", bad, out, reject=reason)
    bmpeg("-i", made, "-c:a", "copy", tmp / "copy.m4a", reject="copied")
    # Damage under a right checksum reaches the decoder. It either fails or gives a file.
    rng = random.Random(3)
    failed = 0
    for i in range(60):
        copy = [bytearray(p) for p in parts]
        page = copy[rng.randrange(1, 3) if i % 2 else rng.randrange(len(copy))]
        body = 27 + page[26]
        for _ in range(rng.randint(1, 3)):
            page[rng.randrange(body, len(page))] = rng.randrange(256)
        sealed(page)
        bad.write_bytes(b"".join(copy))
        out.unlink(missing_ok=True)
        result = subprocess.run([binary, "-i", str(bad), str(out)], capture_output=True, timeout=60)
        assert result.returncode in (0, 1), (result.returncode, result.stderr[-500:])
        assert result.returncode == 0 or result.stderr.startswith(b"bmpeg: "), result.stderr
        failed += result.returncode
    assert failed > 5, "hardly any damage was noticed"
    return len(cases) + 61


binary = os.path.abspath(sys.argv[1])
with tempfile.TemporaryDirectory() as directory:
    total = 0
    for part in (decoding, edits, chains, webm, refusals):
        count = part(Path(directory))
        print(f"{part.__name__}: {count}")
        total += count
    print(f"ok {total} cases")
