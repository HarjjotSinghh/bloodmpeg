"""Check sample formats and channel layouts of WAV and FLAC against FFmpeg.

Usage: python3 tests/audio_formats.py out/bmpeg

Fixtures are numeric: a few thousand samples that run through silence, both extremes, a ramp and
seeded noise. Never play them. Every case converts one file with bmpeg and with FFmpeg and
compares the samples byte for byte, and the format that ffprobe reports. Where a case allows a
tolerance it says so.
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


# Layouts of 1 to 8 channels, as FFmpeg names them, and the channel count of each.
LAYOUTS = (("2.1", 3), ("3.0", 3), ("4.0", 4), ("quad", 4), ("5.0", 5), ("5.0(side)", 5), ("5.1", 6),
           ("5.1(side)", 6), ("6.1", 7), ("7.1", 8), ("mono", 1), ("stereo", 2))

# How far a mixed sample may be from FFmpeg's, on a scale where full scale is 2^31 for integers and
# 1 for floats: two 16-bit steps for 16-bit output (libswresample rounds its gains to 15 bits there),
# two 24-bit steps for 24 and 32-bit output (it mixes those in floats). Measured worst cases are 2
# steps of 16 bits, 1 of 24 bits, 1.2 of 24 bits and 5e-7.
MIX_TOLERANCE = {"pcm_s16le": 2 << 16, "pcm_s24le": 2 << 8, "pcm_s32le": 2 << 8, "pcm_f32le": 1e-6}


def samples_of(data, codec):
    """The samples of raw data as numbers, scaled so that full scale is 2^31 for integers."""
    if codec == "pcm_s16le":
        return [v << 16 for v in struct.unpack(f"<{len(data) // 2}h", data)]
    if codec == "pcm_s24le":
        return [int.from_bytes(data[i:i + 3], "little", signed=True) << 8 for i in range(0, len(data), 3)]
    if codec == "pcm_s32le":
        return list(struct.unpack(f"<{len(data) // 4}i", data))
    return list(struct.unpack(f"<{len(data) // 4}f", data))


# Layouts that AAC has a number for, with their channel count and the place of the low-frequency one.
SURROUND = (("3.0", 3, None), ("4.0", 4, None), ("5.0", 5, None), ("5.1", 6, 3), ("6.1", 7, 3), ("7.1", 8, 3))
ENCODED_SECONDS = 2


def surround_source(path, layout, channels, low):
    """Two seconds of 48 kHz sound that differs in every channel: three tones over smoothed noise,
    and a 50 Hz tone in the low-frequency channel."""
    rng = random.Random(channels)
    frames = 48000 * ENCODED_SECONDS
    columns = []
    for ch in range(channels):
        if ch == low:
            columns.append([round(9000 * math.sin(2 * math.pi * 50 * i / 48000)) for i in range(frames)])
            continue
        held, column = 0.0, []
        tones = [2 * math.pi * (220 + 131 * ch) * k / 48000 for k in (1, 3, 7)]
        for i in range(frames):
            held = 0.7 * held + rng.uniform(-900, 900)
            column.append(round(held + 2500 * sum(math.sin(t * i) for t in tones)))
        columns.append(column)
    raw = struct.pack(f"<{frames * channels}h", *(v for frame in zip(*columns) for v in frame))
    plain = Path(str(path) + ".raw")
    plain.write_bytes(raw)
    ffmpeg("-f", "s16le", "-ar", "48000", "-ch_layout", layout, "-i", str(plain), str(path))
    return columns


def encoded_columns(path, channels, skip):
    raw = command("ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", path, "-f", "s16le", "-")
    values = struct.unpack(f"<{len(raw) // 2}h", raw)
    return [values[ch + skip * channels::channels] for ch in range(channels)]


def fidelity(actual, expected):
    assert len(actual) >= len(expected) - 1024, (len(actual), len(expected))
    noise = sum((a - e) ** 2 for a, e in zip(actual, expected))
    return 10 * math.log10(sum(e * e for e in expected) / max(noise, 1e-9))


def encode_case(work, source, columns, layout, low, extension):
    """AAC of every channel, against FFmpeg's encoder at the same bitrate: each channel comes back in
    its place with at least FFmpeg's fidelity less 1 dB, in a file no more than 6 % larger."""
    channels = len(columns)
    # FFmpeg describes 7.1 in a way that its own ADTS writer refuses. Its M4A stands in there.
    beside = ".m4a" if layout == "7.1" else extension
    mine, other = str(Path(work, f"em{extension}")), str(Path(work, f"eo{beside}"))
    rate = str(64000 * (channels - (low is not None)) + 16000 * (low is not None))
    for p in (mine, other):
        Path(p).unlink(missing_ok=True)
    bmpeg("-i", source, "-c:a", "aac", "-b:a", rate, mine)
    ffmpeg("-i", source, "-c:a", "aac", "-b:a", rate, other)
    stream = probe(mine)
    # AAC has the pair of 6.1 at the back. It comes before the back center there, not after it.
    stored = "6.1(back)" if layout == "6.1" else layout
    if layout == "6.1":
        columns = columns[:4] + columns[5:] + columns[4:5]
    assert (stream["codec_name"], stream["channels"], stream["channel_layout"]) == ("aac", channels, stored), stream
    # ADTS has no way to say that the first 1024 samples are the start-up of the encoder.
    ours = encoded_columns(mine, channels, 1024 if extension == ".aac" else 0)
    theirs = encoded_columns(other, channels, 1024 if beside == ".aac" else 0)
    for ch in range(channels):
        got, want = fidelity(ours[ch], columns[ch]), fidelity(theirs[ch], columns[ch])
        if os.environ.get("BMPEG_MEASURE"):
            print(layout, extension, ch, round(got, 2), round(want, 2))
        assert got > min(want, 60.0) - 1.0, (layout, extension, ch, got, want)
    sizes = Path(mine).stat().st_size, Path(other).stat().st_size
    assert sizes[0] < sizes[1] * 1.06, (layout, extension, sizes)


def encode_cases(work):
    count = 0
    for layout, channels, low in SURROUND:
        source = str(Path(work, f"surround-{layout}.wav"))
        columns = surround_source(source, layout, channels, low)
        for extension in (".m4a", ".mp4", ".aac"):
            if layout == "6.1" and extension == ".aac":
                # The header of ADTS has three bits for the layout, too few for number 11.
                bmpeg("-i", source, "-c:a", "aac", str(Path(work, "e61.aac")), reject=True)
            else:
                encode_case(work, source, columns, layout, low, extension)
            count += 1
        # What bmpeg wrote, it reads: the same samples as FFmpeg's decoder, within a step.
        packed, ours = str(Path(work, "em.m4a")), str(Path(work, "ew.wav"))
        Path(ours).unlink(missing_ok=True)
        bmpeg("-i", packed, ours)
        for mine, other in zip(encoded_columns(ours, channels, 0), encoded_columns(packed, channels, 0)):
            assert len(mine) == len(other) and max(abs(a - b) for a, b in zip(mine, other)) <= 1, layout
        count += 1
    return count


def mix_case(work, source, codec, channels):
    """-ac mixes with FFmpeg's matrix: same format fields and length, samples within a stated tolerance."""
    mine, other = str(Path(work, "mixm.wav")), str(Path(work, "mixo.wav"))
    for p in (mine, other):
        Path(p).unlink(missing_ok=True)
    args = ["-c:a", codec] if codec else []
    bmpeg("-i", source, "-ac", str(channels), *args, mine)
    ffmpeg("-i", source, "-ac", str(channels), *args, other)
    fm, dm = wav_parts(mine)
    fo, do = wav_parts(other)
    assert fm[:6] == fo[:6], (source, codec, channels, fm, fo)
    assert len(dm) == len(do), (source, codec, channels, len(dm), len(do))
    out = codec or "pcm_s16le"
    a, b = samples_of(dm, out), samples_of(do, out)
    worst = max(abs(x - y) for x, y in zip(a, b))
    limit = MIX_TOLERANCE[out]
    if os.environ.get("BMPEG_MEASURE"):
        print("measure", os.path.basename(source), codec, channels, worst)
    assert worst <= limit, (source, codec, channels, worst, limit)


def mix_inputs(work):
    """A short WAV for each layout and coding, made by FFmpeg from raw samples."""
    made = []
    for layout, channels in LAYOUTS:
        ints = noise_ints(1500, channels, 31 + channels)
        raw = Path(work, f"mix{channels}.s32")
        raw.write_bytes(struct.pack(f"<{len(ints)}i", *ints))
        fl = [x * 0.6 for x in noise_floats(1500, channels, 41 + channels)]
        rawf = Path(work, f"mix{channels}.f32")
        rawf.write_bytes(struct.pack(f"<{len(fl)}f", *fl))
        for name, codec, src, fmt in (("s16", "pcm_s16le", raw, "s32le"), ("s24", "pcm_s24le", raw, "s32le"),
                                      ("s32", "pcm_s32le", raw, "s32le"), ("f32", "pcm_f32le", rawf, "f32le")):
            path = str(Path(work, f"mix-{layout.replace('(', '').replace(')', '')}-{name}.wav"))
            ffmpeg("-f", fmt, "-ar", "48000", "-channel_layout", layout, "-i", str(src), "-c:a", codec, path)
            made.append((layout, channels, name, path))
    return made


# How far decoded AAC of more than two channels may be from FFmpeg's, in 16-bit steps. FFmpeg
# decodes to floats and converts, bmpeg rounds each sample once, so ties go the same way and the
# difference is the decoders' own, at most one step, mixed down or not: bmpeg decodes to floats
# when it mixes, as FFmpeg does, so a decode that overshoots full scale clips only after the mix.
AAC_TOLERANCE = {None: 1, 2: 1, 1: 1}


def aac_case(work, source, layout, mixdown=None):
    """AAC of a layout decoded to WAV, or mixed down with -ac, against FFmpeg's decode."""
    name = layout.replace("(", "").replace(")", "")
    track = str(Path(work, f"aac-{name}.m4a"))
    if not Path(track).exists():
        ffmpeg("-i", source, "-c:a", "aac", "-b:a", "320k", track)
    mine, other = str(Path(work, "aacm.wav")), str(Path(work, "aaco.wav"))
    for p in (mine, other):
        Path(p).unlink(missing_ok=True)
    extra = ["-ac", str(mixdown)] if mixdown else []
    bmpeg("-i", track, *extra, mine)
    ffmpeg("-i", track, *extra, other)
    fm, dm = wav_parts(mine)
    fo, do = wav_parts(other)
    assert fm[:6] == fo[:6], (layout, mixdown, fm, fo)
    assert len(dm) == len(do), (layout, mixdown, len(dm), len(do))
    a, b = struct.unpack(f"<{len(dm) // 2}h", dm), struct.unpack(f"<{len(do) // 2}h", do)
    worst = max(abs(x - y) for x, y in zip(a, b))
    if os.environ.get("BMPEG_MEASURE"):
        print("measure aac", layout, mixdown, worst)
    assert worst <= AAC_TOLERANCE[mixdown], (layout, mixdown, worst)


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
        # Sound of 8 bits becomes 16 bits, as FFmpeg makes it.
        eight, mine, other = (str(Path(work, name)) for name in ("eight.wav", "eo.wav", "ef.wav"))
        ffmpeg("-f", "lavfi", "-i", "sine=440:sample_rate=8000:duration=0.1", "-c:a", "pcm_u8", eight)
        bmpeg("-i", eight, mine)
        ffmpeg("-fflags", "+bitexact", "-i", eight, "-fflags", "+bitexact", other)
        assert Path(mine).read_bytes() == Path(other).read_bytes(), "8-bit WAV differs from FFmpeg"
        # Refusals leave no file and say why.
        wide = inputs[(2, "s24", "wav")]
        bmpeg("-i", wide, "-af", "volume=0.5", "-c:a", "pcm_s24le", str(Path(work, "o2.wav")), reject=True)
        bmpeg("-i", wide, "-c:a", "flac", str(Path(work, "o3.wav")), reject=True)
        cut = Path(work, "cut.wav")
        cut.write_bytes(Path(wide).read_bytes()[:200])
        bmpeg("-i", str(cut), str(Path(work, "o4.wav")), reject=True)
        count += 4
        six = inputs[(6, "s24", "wav")]
        bmpeg("-i", six, "-af", "volume=0.5", str(Path(work, "o5.wav")), reject=True)
        bmpeg("-i", six, "-ac", "3", str(Path(work, "o6.wav")), reject=True)
        count += 2
        # FLAC to WAV keeps the channel layout FFmpeg gives a FLAC file, and mixing works from it.
        for channels in (2, 6):
            for name in ("s16", "s24"):
                wav_case(work, inputs[(channels, name, "flac")], "pcm_s24le")
                count += 1
        mix_case(work, inputs[(6, "s24", "flac")], "pcm_s16le", 2)
        count += 1
        # Filters on a sound of more than two channels need -ac, then run on the 16-bit mix.
        mine, other = str(Path(work, "am.wav")), str(Path(work, "ao.wav"))
        bmpeg("-i", six, "-af", "volume=0.5", "-ac", "2", mine)
        ffmpeg("-i", six, "-af", "volume=0.5", "-ac", "2", other)
        (fm, dm), (fo, do) = wav_parts(mine), wav_parts(other)
        assert fm[:6] == fo[:6] and len(dm) == len(do), (fm, fo)
        a, b = struct.unpack(f"<{len(dm) // 2}h", dm), struct.unpack(f"<{len(do) // 2}h", do)
        assert max(abs(x - y) for x, y in zip(a, b)) <= 3, "volume and -ac on 6 channels differ by more than 3 steps"
        count += 1
        # Filters work on wide input and write 16 bits: values within one step of FFmpeg's.
        mine, other = str(Path(work, "fm.wav")), str(Path(work, "fo.wav"))
        bmpeg("-i", wide, "-af", "volume=0.5", mine)
        ffmpeg("-i", wide, "-af", "volume=0.5", other)
        (_, dm), (_, do) = wav_parts(mine), wav_parts(other)
        assert len(dm) == len(do)
        a, b = struct.unpack(f"<{len(dm) // 2}h", dm), struct.unpack(f"<{len(do) // 2}h", do)
        assert max(abs(x - y) for x, y in zip(a, b)) <= 1, "volume on 24-bit differs by more than one step"
        count += 1
        # Mixing down with -ac, in each output coding.
        for layout, channels, name, path in mix_inputs(work):
            for target in (1, 2):
                if channels == target:
                    continue
                for codec in (None, "pcm_s24le", "pcm_s32le", "pcm_f32le"):
                    mix_case(work, path, codec, target)
                    count += 1
        # AAC-LC of 3 to 8 channels decodes with FFmpeg's samples and layout, and mixes down.
        sources = {layout: path for layout, channels, name, path in mix_inputs(work) if name == "f32"}
        for layout in ("3.0", "4.0", "5.0", "5.1", "6.1", "7.1"):
            for mixdown in (None, 2, 1):
                aac_case(work, sources[layout], layout, mixdown)
                count += 1
        # Filters and encoding need -ac on a sound of more than two channels.
        six_aac = str(Path(work, "aac-5.1.m4a"))
        bmpeg("-i", six_aac, "-af", "volume=0.5", str(Path(work, "o8.wav")), reject=True)
        bmpeg("-i", six_aac, "-ac", "3", str(Path(work, "o9.wav")), reject=True)
        count += 3
        # FLAC out of decoded 5.1 keeps all six channels.
        flac = str(Path(work, "aac51.flac"))
        theirs = str(Path(work, "aac51f.flac"))
        bmpeg("-i", six_aac, flac)
        ffmpeg("-i", six_aac, theirs)
        mine, other = probe(flac), probe(theirs)
        # The bit depth of FLAC made from decoded AAC differs (16 against FFmpeg's 24); the speakers must not.
        assert mine["channels"] == other["channels"] == 6, (mine, other)
        assert mine["channel_layout"] == other["channel_layout"], (mine, other)
        count += 1
        count += encode_cases(work)
        # From 5.1 AAC, FLAC and 24-bit WAV; side speakers count as back ones.
        again = str(Path(work, "o10.m4a"))
        for source, extra in ((six_aac, ()), (sources["5.1"], ()), (sources["5.1(side)"], ()), (flac, ("-t", "0.05"))):
            Path(again).unlink(missing_ok=True)
            bmpeg("-i", source, "-c:a", "aac", *extra, again)
            assert probe(again)["channel_layout"] == "5.1", source
            count += 1
        # AAC has no number for these.
        for layout in ("2.1", "quad"):
            bmpeg("-i", sources[layout], "-c:a", "aac", str(Path(work, "o11.m4a")), reject=True)
            count += 1
    print(f"ok {count} cases")


if __name__ == "__main__":
    binary = str(Path(sys.argv[1]).resolve())
    main()
