"""Check audio filters, channel and rate conversion, and optional MP3 and Opus support.

Usage: python3 tests/audio_expansion.py out/bmpeg
Set BMPEG_TEST_CODECS=1 to include MP3 and Ogg Opus. FFmpeg then needs libmp3lame and libopus.
Fixtures are numeric impulses and seeded noise. Never play them.
"""
import array
import json
import math
import operator
import os
import random
import subprocess
import sys
import tempfile
import wave
from pathlib import Path


def command(*args):
    return subprocess.check_output(args, timeout=45)


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", "-xerror", *args)


def convert(*args, reject=False):
    result = subprocess.run([binary, *args], env={**os.environ, "PATH": "/nonexistent"},
                            capture_output=True, timeout=45)
    assert result.returncode == int(reject), (args, result.returncode, result.stderr)
    if reject:
        assert b"bmpeg:" in result.stderr, (args, result.stderr)


def probe(path):
    data = command("ffprobe", "-v", "error", "-of", "json", "-show_entries",
                   "format=format_name:stream=codec_type,codec_name,sample_rate,channels", path)
    info = json.loads(data)
    assert len(info["streams"]) == 1, (path, info)
    stream = info["streams"][0]
    assert stream["codec_type"] == "audio", (path, info)
    return (info["format"]["format_name"], stream["codec_name"],
            int(stream["sample_rate"]), stream["channels"])


def pcm16(data):
    samples = array.array("h", data)
    if sys.byteorder == "big":
        samples.byteswap()
    return samples


def write_wav(path, samples, channels, rate):
    data = array.array("h", samples)
    if sys.byteorder == "big":
        data.byteswap()
    with wave.open(path, "wb") as out:
        out.setparams((channels, 2, rate, 0, "NONE", ""))
        out.writeframes(data.tobytes())


def read_wav(path, channels, rate):
    with wave.open(path, "rb") as source:
        assert source.getparams()[:3] == (channels, 2, rate), (path, source.getparams())
        samples = pcm16(source.readframes(source.getnframes()))
        assert len(samples) == source.getnframes() * channels, (path, "truncated data")
    return samples


def decoded(path):
    """Samples as FFmpeg reads them, at the file's own rate and channel count."""
    return pcm16(ffmpeg("-i", path, "-f", "s16le", "-c:a", "pcm_s16le", "-"))


def harsh(channels, frames, seed):
    """Full-scale white noise with both extremes and rounding ties, different in each channel."""
    rng = random.Random(seed)
    samples = [rng.randint(-32768, 32767) for _ in range(frames * channels)]
    edges = [-32768, 32767, -1, 1, -3, 3, 0, 5]
    samples[:len(edges)] = edges
    samples[-len(edges):] = edges[::-1]
    return samples


def smooth(channels, frames, rate, seed):
    """Noise and impulses kept well below 4 kHz, so rate conversion should preserve them."""
    result = array.array("h", bytes(2 * frames * channels))
    width = rate // 4000
    for channel in range(channels):
        rng = random.Random(seed + channel)
        line = [rng.uniform(-1, 1) for _ in range(frames)]
        for at in range(701 + 500 * channel, frames - 700, 2203):
            line[at] += 14 * (-1 if at // 2203 % 2 else 1)
        for _ in range(6):  # Repeated moving averages, centred over each pair of passes.
            total, sums = 0.0, [0.0]
            for value in line:
                total += value
                sums.append(total)
            line = [(sums[min(frames, i + width)] - sums[max(0, i)]) / width
                    for i in range(-(width // 2), frames - width // 2)]
        peak = max(map(abs, line))
        fade = rate // 50
        for i, value in enumerate(line):
            gain = min(1.0, i / fade, (frames - 1 - i) / fade)
            result[i * channels + channel] = round(value / peak * 20000 * gain)
    return result


def split(samples, channels):
    return [samples[c::channels] for c in range(channels)]


def worst(actual, expected):
    assert len(actual) == len(expected), (len(actual), len(expected))
    return max(map(abs, map(operator.sub, actual, expected)))


def snr(actual, expected):
    noise = sum(d * d for d in map(operator.sub, actual, expected))
    return 10 * math.log10(max(1, sum(x * x for x in expected)) / max(noise, 1e-9))


def dot(a, b):
    return sum(map(operator.mul, a, b))


def divided(actual, expected, divisor, label):
    """Require the nearest integer. FFmpeg's ARM and C paths round exact ties differently."""
    assert len(actual) == len(expected), (label, len(actual), len(expected))
    for i, (a, b) in enumerate(zip(actual, expected)):
        assert 2 * abs(a * divisor - b) <= divisor - divisor % 2, (label, i, a, b)


def filters():
    for channels, rate in [(1, 44100), (2, 48000)]:
        name = f"harsh{channels}"
        source = harsh(channels, rate // 3 + 1, 10 + channels)
        write_wav(name + ".wav", source, channels, rate)
        ffmpeg("-i", name + ".wav", name + ".flac")
        backward = [s for i in range(len(source) - channels, -1, -channels)
                    for s in source[i:i + channels]]
        cases = [("volume=0.5", source, 2), ("areverse", backward, 1),
                 ("volume=0.5,areverse", backward, 2)]
        for index, (spec, expected, divisor) in enumerate(cases):
            def check(actual, label):
                divided(actual, expected, divisor, (label, spec))

            check(pcm16(ffmpeg("-i", name + ".wav", "-af", spec, "-f", "s16le", "-")), "fixture")
            for kind in ("wav", "flac"):
                target = f"{name}-{index}.{kind}.wav"
                convert("-i", f"{name}.{kind}", "-af", spec, target)
                check(read_wav(target, channels, rate), target)
            target = f"{name}-{index}.flac"
            convert("-i", name + ".wav", "-af", spec, target)
            assert probe(target) == ("flac", "flac", rate, channels)
            check(decoded(target), target)
    print("PASS volume and areverse, every sample to the nearest integer in WAV and FLAC")


def channel_counts():
    for before, after in [(1, 2), (2, 1), (1, 1), (2, 2)]:
        source = harsh(before, 16001, 20 + before)
        name = f"ac{before}{after}"
        write_wav(name + ".wav", source, before, 48000)
        reference = pcm16(ffmpeg("-i", name + ".wav", "-ac", str(after), "-f", "s16le", "-"))
        convert("-i", name + ".wav", "-ac", str(after), name + ".out.wav")
        actual = read_wav(name + ".out.wav", after, 48000)
        if before == after:
            assert actual.tolist() == source, name
        assert worst(actual, reference) <= 1, (name, worst(actual, reference))
    print("PASS mono and stereo conversion, sample error <= 1")


def match_rate(label, actual, reference, channels, count, rate):
    frames = len(actual) // channels
    assert abs(frames - count) <= 1, (label, "frames", frames, "expected", count)
    assert abs(len(reference) // channels - count) <= 1, (label, "fixture frames")
    skip = rate // 100
    for c, (a, b) in enumerate(zip(split(actual, channels), split(reference, channels))):
        end = count - skip
        level = snr(a[skip:end], b[skip:end])
        # One sample of delay, swapped channels or nearest-neighbour conversion falls below this.
        assert level > 50, (label, "channel", c, "SNR", level)


def rates():
    cases = [(44100, 48000, 2, 2, ""), (48000, 44100, 2, 2, ""), (48000, 16000, 1, 1, ""),
             (16000, 48000, 1, 1, ""), (22050, 32000, 2, 1, ""), (48000, 24000, 1, 2, ""),
             (44100, 48000, 2, 1, "volume=0.5,areverse")]
    for index, (before, after, inputs, outputs, spec) in enumerate(cases):
        frames = before // 2 + 7
        name = f"ar{index}"
        write_wav(name + ".wav", smooth(inputs, frames, before, 30 + index), inputs, before)
        args = ["-i", name + ".wav", *(["-af", spec] if spec else []),
                *(["-ac", str(outputs)] if inputs != outputs else []), "-ar", str(after)]
        reference = pcm16(ffmpeg(*args, "-f", "s16le", "-"))
        count = (2 * frames * after + before) // (2 * before)
        convert(*args, name + ".out.wav")
        match_rate(cases[index], read_wav(name + ".out.wav", outputs, after),
                   reference, outputs, count, after)
        convert(*args, name + ".flac")
        assert probe(name + ".flac") == ("flac", "flac", after, outputs)
        assert worst(decoded(name + ".flac"), read_wav(name + ".out.wav", outputs, after)) <= 1, name
    source = harsh(2, 9001, 40)
    write_wav("same.wav", source, 2, 44100)
    convert("-i", "same.wav", "-ar", "44100", "same.out.wav")
    assert read_wav("same.out.wav", 2, 44100).tolist() == source
    print(f"PASS {len(cases)} rate conversions, frame count within 1, SNR > 50 dB")


def invalid():
    write_wav("good.wav", harsh(2, 4000, 50), 2, 48000)
    ffmpeg("-i", "good.wav", "-c:a", "aac", "good.m4a")
    Path("bad.wav").write_bytes(Path("good.wav").read_bytes()[:30])
    Path("kept.wav").write_bytes(b"keep me")
    cases = [["-af", "nosuchfilter"], ["-af", "volume=loud"], ["-af", "volume=0.5,,areverse"],
             ["-af", "areverse=1"], ["-af", "volume=0.5:nosuch=1"], ["-af", ""],
             ["-ac", "0"], ["-ac", "3"], ["-ac", "-1"], ["-ac", "two"],
             ["-ar", "0"], ["-ar", "999"], ["-ar", "384001"], ["-ar", "-48000"], ["-ar", "fast"]]
    for index, options in enumerate(cases):
        target = Path(f"invalid{index}.wav")
        convert("-i", "good.wav", *options, target, reject=True)
        assert not target.exists(), options
    convert("-i", "good.m4a", "-c:a", "copy", "-af", "areverse", "invalid.m4a", reject=True)
    convert("-i", "bad.wav", "-af", "areverse", "invalid.wav", reject=True)
    assert not Path("invalid.m4a").exists() and not Path("invalid.wav").exists()
    convert("-i", "good.wav", "-af", "areverse", "kept.wav", reject=True)
    assert Path("kept.wav").read_bytes() == b"keep me"
    print(f"PASS {len(cases) + 3} invalid requests, no output left and no overwrite")


def aligned(label, actual, expected, channels, extra, delay, least):
    """Match lossy audio to its source, allowing a bounded codec delay and end padding."""
    frames, count = len(actual) // channels, len(expected) // channels
    assert len(actual) == frames * channels, (label, "partial frame")
    assert 0 <= frames - count <= extra, (label, "frames", frames, "expected", count)
    a, b = split(actual, channels), split(expected, channels)
    start, size = count // 3, 3000
    window = b[0][start:start + size]
    lag = max(range(-delay, delay + 1),
              key=lambda n: dot(a[0][start + n:start + n + size], window))
    # Skip the edges, where the codec has no history or has to pad.
    first = 2000
    last = min(count, frames - lag) - 2000
    assert last - first > count // 2, (label, "too little overlap")
    for c in range(channels):
        level = snr(a[c][first + lag:last + lag], b[c][first:last])
        assert level > least, (label, "channel", c, "lag", lag, "SNR", level)
    return lag


def codecs():
    # MP3 without a LAME tag cannot say how much delay and padding to drop:
    # 1105 frames of codec delay, then up to two 1152-frame granule pairs.
    # Ogg Opus always can, through its pre-skip and final granule position.
    for kind, rate, codec, container, extra, delay in [
        ("mp3", 44100, "mp3", "mp3", 1105 + 2 * 1152, 1105 + 1152),
        ("opus", 48000, "opus", "ogg", 0, 8),
    ]:
        for channels in (1, 2):
            name = f"{kind}{channels}"
            source = smooth(channels, rate + 123, rate, 60 + channels)
            write_wav(name + ".wav", source, channels, rate)

            # Native encoder, judged by FFmpeg.
            convert("-i", name + ".wav", f"{name}.{kind}")
            assert probe(f"{name}.{kind}") == (container, codec, rate, channels)
            assert Path(f"{name}.{kind}").stat().st_size < Path(name + ".wav").stat().st_size // 2
            reference = decoded(f"{name}.{kind}")
            aligned(f"{name} encode", reference, source, channels, extra, delay, 10)

            # Native decoder on its own file and on one from FFmpeg.
            ffmpeg("-i", name + ".wav", "-b:a", "128k", f"{name}-ref.{kind}")
            for path in (f"{name}.{kind}", f"{name}-ref.{kind}"):
                convert("-i", path, path + ".wav")
                actual = read_wav(path + ".wav", channels, rate)
                aligned(path + " decode", actual, source, channels, extra, delay, 10)
                # Decoders may trim differently but must otherwise agree closely.
                reference = decoded(path)
                if len(reference) > len(actual):
                    actual, reference = reference, actual
                aligned(path + " agreement", actual, reference, channels, extra, delay, 40)
        Path(f"broken.{kind}").write_bytes(b"not audio" * 50)
        convert("-i", f"broken.{kind}", f"broken-{kind}.wav", reject=True)
        assert not Path(f"broken-{kind}.wav").exists()
    print("PASS MP3 and Ogg Opus encode and decode, mono and stereo")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: audio_expansion.py BMPEG")
    binary = Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory() as directory:
        os.chdir(directory)
        filters()
        channel_counts()
        rates()
        invalid()
        if os.environ.get("BMPEG_TEST_CODECS") == "1":
            codecs()
        else:
            print("SKIP MP3 and Ogg Opus, set BMPEG_TEST_CODECS=1")
        os.chdir("/")
