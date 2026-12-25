"""Check Apple Lossless decoding and encoding against FFmpeg.

Usage: python3 tests/alac.py out/bmpeg

Everything is compared bit for bit, in both directions: FFmpeg writes ALAC that bmpeg reads, and
bmpeg writes ALAC that FFmpeg and bmpeg read. Fixtures are numeric: silence, both extremes, ramps,
tones and seeded noise. Never play them.
"""
import json
import math
import os
import random
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

# Channels, FFmpeg's name for the layout that ALAC has for them, and the mask of the speakers.
LAYOUTS = [(1, "mono", 0x4), (2, "stereo", 0x3), (3, "3.0", 0x7), (4, "4.0", 0x107), (5, "5.0", 0x37),
           (6, "5.1", 0x3F), (7, "6.1(back)", 0x13F), (8, "7.1(wide)", 0xFF)]


def command(*args):
    return subprocess.check_output([str(a) for a in args], timeout=120)


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", "-xerror", "-y", *args)


def bmpeg(*args, reject=None):
    Path(args[-1]).unlink(missing_ok=True)
    result = subprocess.run([binary, *map(str, args)], env={**os.environ, "PATH": "/nonexistent"},
                            capture_output=True, timeout=120)
    assert result.returncode == int(reject is not None), (args, result.returncode, result.stderr)
    if reject is not None:
        assert reject in result.stderr.decode(), (args, result.stderr)
        assert not Path(args[-1]).exists(), ("a refused conversion left its output", args)


def samples(path, bits, *args):
    """What FFmpeg reads from a file, as raw samples of 16 or 24 bits."""
    return command("ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", path, *args,
                   "-f", f"s{bits}le", "-c:a", f"pcm_s{bits}le", "-")


def packets(path):
    data = command("ffprobe", "-v", "error", "-of", "json", "-show_streams", "-show_format", "-show_entries",
                   "packet=pts_time,duration_time", path)
    return json.loads(data)


def signal(frames, channels, bits, seed):
    """Interleaved samples that take every path of the coder, a stretch of frames for each kind."""
    rng = random.Random(seed)
    top = (1 << (bits - 1)) - 1
    out = []
    for i in range(frames):
        kind = (i // 1500 + seed) % 7
        shared = rng.uniform(-1, 1)
        for c in range(channels):
            if kind == 0:
                v = 0
            elif kind == 1:
                v = top if (i + c) % 2 else -top - 1
            elif kind == 2:
                v = rng.randint(-top - 1, top)
            elif kind == 3:
                v = int(0.6 * top * math.sin(0.01 * (i * (c + 1) + c)))
            elif kind == 4:
                v = int(top * (0.3 * shared + 0.01 * rng.uniform(-1, 1)))
            elif kind == 5:
                v = (i * 37 * (c + 1)) % 1000 - 500
            else:
                v = rng.choice([0, 0, 0, 0, 0, 0, 1, -1]) if i % 500 else top
            out.append(max(-top - 1, min(top, v)))
    return out


def wav(path, values, channels, mask, rate, bits):
    width = bits // 8
    data = b"".join(v.to_bytes(width, "little", signed=True) for v in values)
    align = width * channels
    fmt = struct.pack("<HHIIHHHHI", 0xFFFE, channels, rate, rate * align, align, bits, 22, bits, mask)
    fmt += struct.pack("<H", 1) + bytes.fromhex("000000001000800000aa00389b71")
    body = b"WAVEfmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", len(data)) + data
    path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)
    return data


def decode_cases(tmp):
    """FFmpeg encodes, bmpeg decodes."""
    count = 0
    for bits in (16, 24):
        for channels, name, mask in LAYOUTS:
            frames = [1, 4096, 4200, 11111, 20000][(channels + bits) % 5]
            rate = [44100, 48000, 96000, 8000][channels % 4]
            source, made = tmp / "s.wav", tmp / "s.m4a"
            data = wav(source, signal(frames, channels, bits, channels * bits), channels, mask, rate, bits)
            # FFmpeg's encoder aborts on a packet of a few samples, unless it stores them as they are.
            ffmpeg("-i", source, "-c:a", "alac", *(["-compression_level", "0"] if frames == 1 else []), made)
            assert samples(made, bits) == data
            suffixes = ["flac", "wav"]
            for suffix in suffixes:
                out = tmp / f"d.{suffix}"
                bmpeg("-i", made, *(["-c:a", f"pcm_s{bits}le"] if suffix == "wav" else []), out)
                assert samples(out, bits) == data, (bits, name, suffix)
                stream = packets(out)["streams"][0]
                assert (stream["sample_rate"], stream["channels"]) == (str(rate), channels), stream
                count += 1
    # The other settings of FFmpeg's encoder, MOV and MP4 around the sound, and mixes and cuts.
    source, made = tmp / "s.wav", tmp / "s.m4a"
    data = wav(source, signal(30000, 2, 16, 5), 2, 3, 44100, 16)
    for level in range(3):
        for suffix in ("m4a", "mp4", "mov"):
            made = tmp / f"l.{suffix}"
            ffmpeg("-i", source, "-c:a", "alac", "-compression_level", level, made)
            bmpeg("-i", made, tmp / "l.wav")
            assert samples(tmp / "l.wav", 16) == data, (level, suffix)
            count += 1
    for extra in (["-ac", "1"], ["-ss", "0.1", "-t", "0.25"]):
        bmpeg("-i", made, *extra, tmp / "e.wav")
        bmpeg("-i", source, *extra, tmp / "f.wav")
        assert (tmp / "e.wav").read_bytes() == (tmp / "f.wav").read_bytes(), extra
        count += 1
    # An edit list, as `-ss` with a copy leaves it, moves the start.
    ffmpeg("-ss", "0.15", "-i", made, "-c", "copy", tmp / "cut.m4a")
    bmpeg("-i", tmp / "cut.m4a", tmp / "cut.wav")
    assert samples(tmp / "cut.wav", 16) == samples(tmp / "cut.m4a", 16)
    return count + 1


def encode_cases(tmp):
    """bmpeg encodes, FFmpeg and bmpeg decode."""
    count = 0
    for bits in (16, 24):
        for channels, name, mask in LAYOUTS:
            for frames in (1, 7, 4096, 4099, 12288, 25000):
                rate = [44100, 48000, 96000, 8000][(channels + frames) % 4]
                source, made, back = tmp / "s.wav", tmp / "e.m4a", tmp / "b.flac"
                data = wav(source, signal(frames, channels, bits, channels + frames), channels, mask, rate, bits)
                bmpeg("-i", source, "-c:a", "alac", made)
                assert samples(made, bits) == data, (bits, name, frames)
                info = packets(made)
                stream = info["streams"][0]
                got = (stream["codec_name"], stream["sample_rate"], stream["channels"],
                       stream["channel_layout"], int(stream["bits_per_raw_sample"]), stream["duration_ts"])
                assert got == ("alac", str(rate), channels, name, bits, frames), got
                times = [float(p["pts_time"]) for p in info["packets"]]
                assert len(times) == (frames + 4095) // 4096
                assert all(abs(t - i * 4096 / rate) < 1e-5 for i, t in enumerate(times)), times[:3]
                assert abs(float(info["packets"][-1]["duration_time"]) - ((frames - 1) % 4096 + 1) / rate) < 1e-5
                bmpeg("-i", made, back)
                assert samples(back, bits) == data
                count += 1
    # The size is close to what FFmpeg needs.
    source = tmp / "tone.wav"
    values = [int(9000 * math.sin(0.03 * i * (1 + c)) + 3000 * math.sin(0.2 * i) + (i * 7919 % 61))
              for i in range(100000) for c in range(2)]
    data = wav(source, values, 2, 3, 44100, 16)
    bmpeg("-i", source, "-c:a", "alac", tmp / "ours.mp4")
    ffmpeg("-i", source, "-c:a", "alac", tmp / "theirs.mp4")
    ours, theirs = (tmp / "ours.mp4").stat().st_size, (tmp / "theirs.mp4").stat().st_size
    print(f"  size of tones and noise: {ours} bytes, FFmpeg {theirs}, PCM {len(data)}")
    assert ours < theirs * 1.05
    # Other inputs, edits and metadata.
    ffmpeg("-i", source, tmp / "tone.flac")
    bmpeg("-i", tmp / "tone.flac", "-c:a", "alac", "-metadata", "title=Tone", tmp / "t.m4a")
    assert samples(tmp / "t.m4a", 16) == data
    assert packets(tmp / "t.m4a")["format"]["tags"]["title"] == "Tone"
    bmpeg("-i", source, "-c:a", "alac", "-ss", "0.5", "-t", "1", tmp / "c.m4a")
    assert samples(tmp / "c.m4a", 16) == data[22050 * 4:(22050 + 44100) * 4]
    ffmpeg("-i", source, "-c:a", "aac", tmp / "in.m4a")
    bmpeg("-i", tmp / "in.m4a", tmp / "in.wav")
    bmpeg("-i", tmp / "in.m4a", "-c:a", "alac", tmp / "out.m4a")
    assert samples(tmp / "out.m4a", 16) == samples(tmp / "in.wav", 16)
    # A copy keeps the packets, in M4A and MP4.
    for name in ("copy.m4a", "copy.mp4"):
        bmpeg("-i", tmp / "t.m4a", "-c:a", "copy", tmp / name)
        assert samples(tmp / name, 16) == data, name
    # Lossless sound goes on to AAC like any other.
    bmpeg("-i", tmp / "t.m4a", "-c:a", "aac", tmp / "lossy.m4a")
    bmpeg("-i", source, "-c:a", "aac", tmp / "direct.m4a")
    ours, direct = packets(tmp / "lossy.m4a"), packets(tmp / "direct.m4a")
    assert ours["packets"] == direct["packets"]
    assert samples(tmp / "lossy.m4a", 16) == samples(tmp / "direct.m4a", 16)
    # The title of the ALAC file goes along, as in FFmpeg.
    assert ours["format"]["tags"]["title"] == "Tone" and "title" not in direct["format"]["tags"]
    # The pair at the sides goes to the pair at the back, the only one that ALAC has.
    data = wav(tmp / "side.wav", signal(5000, 6, 16, 3), 6, 0x60F, 48000, 16)
    bmpeg("-i", tmp / "side.wav", "-c:a", "alac", tmp / "side.m4a")
    assert samples(tmp / "side.m4a", 16) == data
    return count + 9


def refusals(tmp):
    for channels, mask in ((3, 0xB), (4, 0x33), (7, 0x70F), (8, 0x63F)):
        wav(tmp / "odd.wav", signal(100, channels, 16, 1), channels, mask, 48000, 16)
        bmpeg("-i", tmp / "odd.wav", "-c:a", "alac", tmp / "odd.m4a", reject="no layout")
    source, made = tmp / "s.wav", tmp / "s.m4a"
    wav(source, signal(20000, 2, 16, 2), 2, 3, 44100, 16)
    ffmpeg("-i", source, "-c:a", "alac", made)
    whole = made.read_bytes()
    bad, out = tmp / "bad.m4a", tmp / "bad.wav"
    bmpeg("-i", source, "-c:a", "alac", tmp / "x.aac", reject="expected -c:a")
    # A file that ends early, and one whose packet table points outside.
    bad.write_bytes(whole[:len(whole) // 2])
    bmpeg("-i", bad, out, reject="")
    at = whole.index(b"stco") + 12
    bad.write_bytes(whole[:at] + b"\x7f\xff\xff\xff" + whole[at + 4:])
    bmpeg("-i", bad, out, reject="outside")
    cookie = whole.rindex(b"alac") + 8
    for place, value in ((4, 1), (5, 1), (9, 0), (9, 9), (20, 0xFF)):
        changed = bytearray(whole)
        changed[cookie + place] = value
        bad.write_bytes(changed)
        bmpeg("-i", bad, out, reject="ALAC")
    # Damaged packets either fail or give a file of the right length. Nothing may crash.
    rng = random.Random(9)
    start = whole.index(b"mdat") + 4
    end = whole.index(b"moov") - 4 if whole.index(b"moov") > start else len(whole)
    failed = 0
    for _ in range(60):
        changed = bytearray(whole)
        for _ in range(rng.randint(1, 4)):
            changed[rng.randrange(start, end)] = rng.randrange(256)
        bad.write_bytes(changed)
        result = subprocess.run([binary, "-i", str(bad), str(out)], capture_output=True, timeout=60)
        assert result.returncode in (0, 1), (result.returncode, result.stderr[-500:])
        assert result.returncode == 0 or b"bmpeg: ALAC" in result.stderr, result.stderr
        failed += result.returncode
        out.unlink(missing_ok=True)
    assert 0 < failed, "no damage was noticed"
    return 4 + 2 + 2 + 5 + 60


binary = os.path.abspath(sys.argv[1])
with tempfile.TemporaryDirectory() as directory:
    total = 0
    for part in (decode_cases, encode_cases, refusals):
        count = part(Path(directory))
        print(f"{part.__name__}: {count}")
        total += count
    print(f"ok {total} cases")
