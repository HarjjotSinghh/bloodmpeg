"""Check sample formats and channel layouts of WAV and FLAC against FFmpeg.

Usage: python3 tests/audio_formats.py out/bmpeg

Fixtures are numeric: a few thousand samples that run through silence, both extremes, a ramp and
seeded noise. Never play them. Every case converts one file with bmpeg and with FFmpeg and
compares the samples byte for byte, and the format that ffprobe reports. Where a case allows a
tolerance it says so.
"""
import json
import os
import random
import struct
import subprocess
import sys
import tempfile
from pathlib import Path


def command(*args):
    return subprocess.check_output(args, timeout=60)


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", "-xerror", "-y", *args)


def bmpeg(*args, reject=False):
    result = subprocess.run([binary, *args], env={**os.environ, "PATH": "/nonexistent"},
                            capture_output=True, timeout=60)
    assert result.returncode == int(reject), (args, result.returncode, result.stderr)
    if reject:
        assert b"bmpeg:" in result.stderr, (args, result.stderr)
        assert not Path(args[-1]).exists(), ("a refused conversion left its output", args)
    return result


def probe(path):
    data = command("ffprobe", "-v", "error", "-of", "json", "-show_entries",
                   "stream=codec_name,sample_rate,channels,channel_layout,bits_per_raw_sample,"
                   "bits_per_sample,sample_fmt", path)
    stream = json.loads(data)["streams"][0]
    return {k: stream.get(k) for k in ("codec_name", "sample_rate", "channels", "channel_layout",
                                       "bits_per_raw_sample", "bits_per_sample")}


def wav_parts(path):
    """Format fields and the sample bytes of a WAV file, read by hand."""
    data = Path(path).read_bytes()
    assert data[:4] == b"RIFF" and data[8:12] == b"WAVE", path
    at, fmt = 12, None
    while at + 8 <= len(data):
        tag, size = data[at:at + 4], struct.unpack_from("<I", data, at + 4)[0]
        body = data[at + 8:at + 8 + size]
        if tag == b"fmt ":
            tag_id, channels, rate, _, _, bits = struct.unpack_from("<HHIIHH", body)
            mask = struct.unpack_from("<I", body, 20)[0] if tag_id == 0xFFFE else 0
            sub = struct.unpack_from("<H", body, 24)[0] if tag_id == 0xFFFE else tag_id
            fmt = (tag_id, channels, rate, bits, mask, sub, size)
        if tag == b"data":
            return fmt, body
        at += 8 + size + size % 2
    raise AssertionError("no data chunk in " + str(path))


def flac_samples(path, bits):
    """The decoded samples of a FLAC file as FFmpeg reads them, 32-bit left aligned."""
    return ffmpeg_bytes("-i", path, "-f", "s32le", "-c:a", "pcm_s32le")


def ffmpeg_bytes(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", "-xerror", *args, "-")


def noise_ints(frames, channels, seed):
    """Interleaved 32-bit samples: silence, extremes, a ramp, then noise."""
    rng = random.Random(seed)
    out = []
    for i in range(frames):
        for c in range(channels):
            if i < 40:
                v = 0
            elif i < 44:
                v = (2147483647, -2147483648, 1 << 8, -(1 << 8))[(i + c) % 4]
            elif i < 400:
                v = ((i - 40) * 5971733 * (c + 1)) % (1 << 32) - (1 << 31)
            else:
                v = rng.randrange(-(1 << 31), 1 << 31) >> rng.randrange(0, 24)
            out.append(max(-(1 << 31), min((1 << 31) - 1, v)))
    return out


def noise_floats(frames, channels, seed):
    """Floats that go past full scale on purpose, so that clipping shows."""
    rng = random.Random(seed)
    out = []
    for i in range(frames):
        for c in range(channels):
            scale = 1.6 if i % 97 == 0 else 1.0
            out.append(scale * (rng.random() * 2 - 1) if i > 20 else (0.5, -0.5, 1.0, -1.0)[i % 4] * c)
    return out


def make_inputs(work):
    """Source files in each format, all made by FFmpeg from raw samples, and their names."""
    made = {}
    for channels in (2, 6):
        frames = 3000
        ints = noise_ints(frames, channels, 5 + channels)
        raw = Path(work, f"raw{channels}.s32")
        raw.write_bytes(struct.pack(f"<{len(ints)}i", *ints))
        fl = noise_floats(frames, channels, 9 + channels)
        rawf = Path(work, f"raw{channels}.f32")
        rawf.write_bytes(struct.pack(f"<{len(fl)}f", *fl))
        for name, codec, src, fmt in (("s16", "pcm_s16le", raw, "s32le"), ("s24", "pcm_s24le", raw, "s32le"),
                                      ("s32", "pcm_s32le", raw, "s32le"), ("f32", "pcm_f32le", rawf, "f32le")):
            path = str(Path(work, f"in{channels}{name}.wav"))
            ffmpeg("-f", fmt, "-ar", "48000", "-ac", str(channels), "-i", str(src), "-c:a", codec, path)
            made[(channels, name, "wav")] = path
        for name, fmt in (("s16", "s16"), ("s24", "s32")):
            path = str(Path(work, f"in{channels}{name}.flac"))
            extra = ["-bits_per_raw_sample", "24"] if name == "s24" else []
            ffmpeg("-f", "s32le", "-ar", "48000", "-ac", str(channels), "-i", str(raw),
                   "-c:a", "flac", "-sample_fmt", fmt, *extra, path)
            made[(channels, name, "flac")] = path
    return made


def same(a, b, what):
    assert a == b, (what, len(a), len(b), next((i for i in range(min(len(a), len(b))) if a[i] != b[i]), None))


def wav_case(work, source, codec, extra=()):
    """The same conversion by both programs must give the same samples and format."""
    mine, other = str(Path(work, "mine.wav")), str(Path(work, "other.wav"))
    for p in (mine, other):
        Path(p).unlink(missing_ok=True)
    args = ["-c:a", codec] if codec else []
    bmpeg("-i", source, *extra, *args, mine)
    ffmpeg("-i", source, *extra, *args, other)
    fm, dm = wav_parts(mine)
    fo, do = wav_parts(other)
    # The header differs by size fields that follow from the data, never by layout or width.
    assert fm[:6] == fo[:6], (source, codec, fm, fo)
    assert probe(mine) == probe(other), (source, codec, probe(mine), probe(other))
    same(dm, do, (source, codec, extra))


def flac_case(work, source, extra=()):
    mine, other = str(Path(work, "mine.flac")), str(Path(work, "other.flac"))
    for p in (mine, other):
        Path(p).unlink(missing_ok=True)
    bmpeg("-i", source, *extra, mine)
    ffmpeg("-i", source, *extra, other)
    pm, po = probe(mine), probe(other)
    assert pm["channels"] == po["channels"] and pm["sample_rate"] == po["sample_rate"], (source, pm, po)
    assert pm["bits_per_raw_sample"] == po["bits_per_raw_sample"], (source, pm, po)
    same(flac_samples(mine, 0), flac_samples(other, 0), (source, "flac", extra))


def main():
    with tempfile.TemporaryDirectory() as work:
        inputs = make_inputs(work)
        count = 0
        for (channels, name, kind), path in sorted(inputs.items()):
            if kind == "wav":
                for codec in (None, "pcm_s16le", "pcm_s24le", "pcm_s32le", "pcm_f32le"):
                    # pcm_s32le from a source that has 16 bits only appends zeros.
                    wav_case(work, path, codec)
                    count += 1
                wav_case(work, path, "pcm_s24le", ("-ss", "0.01", "-t", "0.02"))
                count += 1
            # FLAC out keeps 16 bits from 16-bit input and writes 24 from anything wider.
            if name != "f32" or kind == "wav":
                flac_case(work, path)
                count += 1
        # Refusals leave no file and say why.
        raw = Path(work, "eight.wav")
        ffmpeg("-f", "s16le", "-ar", "8000", "-ac", "1", "-i", "/dev/zero", "-t", "0.1", "-c:a", "pcm_u8", str(raw))
        bmpeg("-i", str(raw), str(Path(work, "o.wav")), reject=True)
        wide = inputs[(2, "s24", "wav")]
        bmpeg("-i", wide, "-af", "volume=0.5", "-c:a", "pcm_s24le", str(Path(work, "o2.wav")), reject=True)
        bmpeg("-i", wide, "-c:a", "flac", str(Path(work, "o3.wav")), reject=True)
        cut = Path(work, "cut.wav")
        cut.write_bytes(Path(wide).read_bytes()[:200])
        bmpeg("-i", str(cut), str(Path(work, "o4.wav")), reject=True)
        count += 4
        # Filters work on wide input and write 16 bits: values within one step of FFmpeg's.
        mine, other = str(Path(work, "fm.wav")), str(Path(work, "fo.wav"))
        bmpeg("-i", wide, "-af", "volume=0.5", mine)
        ffmpeg("-i", wide, "-af", "volume=0.5", other)
        (_, dm), (_, do) = wav_parts(mine), wav_parts(other)
        assert len(dm) == len(do)
        a, b = struct.unpack(f"<{len(dm) // 2}h", dm), struct.unpack(f"<{len(do) // 2}h", do)
        assert max(abs(x - y) for x, y in zip(a, b)) <= 1, "volume on 24-bit differs by more than one step"
        count += 1
    print(f"ok {count} cases")


if __name__ == "__main__":
    binary = str(Path(sys.argv[1]).resolve())
    main()
