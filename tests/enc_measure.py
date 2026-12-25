"""Test sounds, quality measures and helpers shared by the tests of the lossy sound encoders.

All sounds are computed here from fixed seeds. Never play them. A sound is a list of channels, each a
list of numbers from -1 to 1.
"""
import array
import cmath
import json
import math
import os
import random
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

SPAN = 1024


def music(rate, channels, seconds):
    """Plucked chords with overtones, a bass line and a little noise, spread over the channels."""
    rng = random.Random(11)
    count = int(rate * seconds)
    out = [[0.0] * count for _ in range(channels)]
    step = rate // 4
    for beat, start in enumerate(range(0, count, step)):
        root = 110 * 2 ** ([0, 5, 7, 3][beat % 4] / 12)
        for note, ratio in enumerate((0.5, 1, 1.26, 1.5, 2.0)):
            place = [0.2 + 0.8 * abs(math.cos(note * 1.3 + c)) for c in range(channels)]
            for tone in range(1, 9):
                hertz = root * ratio * tone * (1 + 0.0004 * tone * tone)
                if hertz > rate * 0.4:
                    continue
                turn = cmath.exp(2j * math.pi * hertz / rate) * math.exp(-(2 + tone) / rate)
                z = 0.09 / tone * cmath.exp(1j * rng.uniform(0, 6))
                for i in range(start, min(count, start + 2 * step)):
                    fade = min(1, (i - start) / 200)
                    z *= turn
                    for c in range(channels):
                        out[c][i] += z.imag * place[c] * fade
    for i in range(count):
        shared = rng.gauss(0, 0.002)
        for c in range(channels):
            out[c][i] += shared + rng.gauss(0, 0.001)
    return out


def speech(rate, channels, seconds):
    """Voiced syllables through three moving formants, hissing consonants and pauses."""
    rng = random.Random(12)
    count = int(rate * seconds)
    out = []
    phase = 0.0
    state = [[0.0, 0.0] for _ in range(3)]
    for i in range(count):
        t = i / rate
        part = t * 3.5 % 1
        vowel = int(t * 3.5) % 4
        voiced = math.sin(math.pi * part / 0.6) if part < 0.6 else 0
        hiss = 0.12 * math.sin(math.pi * (part - 0.65) / 0.2) if 0.65 < part < 0.85 else 0
        phase += (120 + 25 * math.sin(2 * math.pi * 0.7 * t) + 15 * part) / rate
        pulse = 0.0
        if phase >= 1:
            phase -= 1
            pulse = 1.0
        total = 0.0
        source = pulse * voiced * 2 + rng.gauss(0, 0.004) * voiced
        for k, centre in enumerate(((700, 1200, 2500), (300, 2200, 3000), (500, 900, 2400), (350, 700, 2600))[vowel]):
            radius = math.exp(-math.pi * (70 + 40 * k) / rate)
            a, b = state[k]
            v = source * 0.12 + 2 * radius * math.cos(2 * math.pi * centre / rate) * a - radius * radius * b
            state[k] = [v, a]
            total += v / (k + 1)
        out.append(max(-0.9, min(0.9, total + hiss * rng.gauss(0, 0.5) + rng.gauss(0, 0.0005))))
    return [[v * (1 - 0.15 * c) for v in out] for c in range(channels)]


def clicks(rate, channels, seconds):
    """Sharp noisy strokes with silence around them, over a soft tone."""
    rng = random.Random(13)
    count = int(rate * seconds)
    out = [[0.01 * math.sin(2 * math.pi * 330 * i / rate) for i in range(count)] for _ in range(channels)]
    for n, start in enumerate(range(rate // 9, count, rate // 6)):
        for i in range(start, min(count, start + rate // 20)):
            level = 0.7 * math.exp(-(i - start) / rate * 150)
            shared = rng.uniform(-1, 1)
            for c in range(channels):
                out[c][i] += level * (0.8 * shared + 0.2 * rng.uniform(-1, 1)) * (0.4 if (n + c) % 3 else 1)
    return out


def write_wav(path, sound, rate, mask=None):
    """A WAV file of 32-bit floats."""
    channels = len(sound)
    flat = array.array("f", [v for frame in zip(*sound) for v in frame])
    if sys.byteorder == "big":
        flat.byteswap()
    data = flat.tobytes()
    if mask is None:
        form = struct.pack("<HHIIHH", 3, channels, rate, rate * 4 * channels, 4 * channels, 32)
    else:
        form = struct.pack("<HHIIHHHHI", 0xFFFE, channels, rate, rate * 4 * channels, 4 * channels, 32, 22, 32, mask)
        form += struct.pack("<IHH", 3, 0, 16) + bytes([0x80, 0, 0, 0xAA, 0, 0x38, 0x9B, 0x71])
    body = b"WAVEfmt " + struct.pack("<I", len(form)) + form + b"data" + struct.pack("<I", len(data)) + data
    path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)


def floats(data, channels):
    """Interleaved 32-bit floats as channels."""
    flat = array.array("f", data)
    if sys.byteorder == "big":
        flat.byteswap()
    return [list(flat[c::channels]) for c in range(channels)]


def snr(sound, back):
    """The signal to noise ratio in decibels."""
    signal = sum(v * v for line in sound for v in line)
    noise = sum((v - w) ** 2 for line, other in zip(sound, back) for v, w in zip(line, other))
    return 10 * math.log10(signal / max(noise, 1e-20))


def _fourier(x):
    n = len(x)
    if n == 1:
        return x
    even, odd = _fourier(x[0::2]), _fourier(x[1::2])
    odd = [w * v for w, v in zip(_TURNS[n], odd)]
    return [a + b for a, b in zip(even, odd)] + [a - b for a, b in zip(even, odd)]


_TURNS = {n: [cmath.exp(-2j * math.pi * k / n) for k in range(n // 2)] for n in (2 << i for i in range(10))}
_HANN = [0.5 - 0.5 * math.cos(2 * math.pi * (i + 0.5) / SPAN) for i in range(SPAN)]


def _powers(a, b):
    z = _fourier([complex(x, y) * w for x, y, w in zip(a, b, _HANN)])
    scale = 4 / (3 * SPAN * SPAN)
    left, right = [], []
    for k in range(SPAN // 2):
        other = z[-k].conjugate()
        left.append(abs(z[k] + other) ** 2 * scale)
        right.append(abs(z[k] - other) ** 2 * scale)
    return left, right


def _bark(hertz):
    return 26.81 * hertz / (1960 + hertz) - 0.53


def noise_to_mask(sound, back, rate):
    """The noise to mask ratio: its mean over time and all channels in decibels, lower is better, and the
    share of the bands with audible noise.

    The mask is the sound spread over the Bark scale, 27 dB per Bark down and 12 dB per Bark up, 12 dB
    lower, and at least the threshold in quiet when a full-scale sine plays at 96 dB.
    """
    pairs = [(c, min(c + 1, len(sound) - 1)) for c in range(0, len(sound), 2)]
    hertz = rate / SPAN
    edges = [0]
    for k in range(1, SPAN // 2):
        if k - edges[-1] >= 2 and _bark(k * hertz) - _bark(edges[-1] * hertz) >= 0.5 and k * hertz < 16000:
            edges.append(k)
    bands = list(zip(edges, edges[1:]))
    middles = [_bark((a + b) / 2 * hertz) for a, b in bands]
    spread = [[10 ** ((-12 * (m - n) if m > n else 27 * (m - n)) / 10) for n in middles] for m in middles]
    quiet = []
    for a, b in bands:
        f = max((a + b) / 2 * hertz, 40) / 1000
        level = 3.64 * f ** -0.8 - 6.5 * math.exp(-0.6 * (f - 3.3) ** 2) + 0.001 * f ** 4
        quiet.append(0.5 * 10 ** ((min(level, 45) - 96) / 10))
    total, heard, cells, frames = 0.0, 0, 0, 0
    count = min(len(sound[0]), len(back[0]))
    for at in range(0, count - SPAN + 1, SPAN // 2):
        for a, b in pairs:
            cut = [sound[c][at:at + SPAN] for c in (a, b)]
            wrong = [[v - w for v, w in zip(line, back[c][at:at + SPAN])] for line, c in zip(cut, (a, b))]
            # The last channel of an odd number is in its pair twice and counts once.
            for own, noise in list(zip(_powers(*cut), _powers(*wrong)))[:b - a + 1]:
                level = [sum(own[low:high]) for low, high in bands]
                ratio = []
                for (low, high), row, least in zip(bands, spread, quiet):
                    mask = max(10 ** -1.2 * sum(s * v for s, v in zip(row, level)), least)
                    ratio.append(sum(noise[low:high]) / mask)
                total += 10 * math.log10(sum(ratio) / len(ratio) + 1e-6)
                heard += sum(r > 1 for r in ratio)
                cells += len(ratio)
                frames += 1
    return total / frames, heard / cells


def binary():
    return os.path.abspath(sys.argv[1])


# What FFmpeg notes at the level of warnings about files that have nothing wrong with them. Its own
# files get the same notes.
NOTES = ("Guessed Channel Layout", "Discarding stream metadata", "Estimating duration from bitrate",
         "detected only with low score", "No bit rate set", "Neither bitrate nor constrained quality",
         "misdetection possible")


def command(*args):
    """Runs a tool that must end well and must not warn."""
    done = subprocess.run([str(a) for a in args], capture_output=True, timeout=300)
    said = [line for line in done.stderr.decode().splitlines() if line.strip() and not any(n in line for n in NOTES)]
    assert done.returncode == 0 and not said, (args, said)
    return done.stdout


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "warning", "-xerror", "-y", *args)


def attempt(*args):
    """Runs the program without a look at how it went."""
    Path(args[-1]).unlink(missing_ok=True)
    return subprocess.run([binary(), *map(str, args)], env={**os.environ, "PATH": "/nonexistent"},
                          capture_output=True, timeout=300)


def bmpeg(*args, reject=None):
    before = set(Path(args[-1]).parent.iterdir()) - {Path(args[-1])}
    done = attempt(*args)
    assert done.returncode == int(reject is not None), (args, done.returncode, done.stderr)
    if reject is not None:
        assert reject in done.stderr.decode(), (args, done.stderr)
        assert not Path(args[-1]).exists(), ("a refused conversion left its output", args)
    left = set(Path(args[-1]).parent.iterdir()) - before - {Path(args[-1])}
    assert not left, ("temporary files were left", left)


def probe(path):
    """What ffprobe says about the sound of a file, and its packets."""
    data = json.loads(command("ffprobe", "-v", "warning", "-of", "json", "-select_streams", "a", "-show_streams",
                              "-show_packets", path))
    stream = data["streams"][0]
    keys = ("codec_name", "codec_tag_string", "sample_rate", "channels", "channel_layout", "bit_rate",
            "start_time", "duration", "initial_padding", "time_base")
    packets = [tuple(p.get(k) for k in ("pts_time", "duration_time", "size")) for p in data["packets"]]
    return {k: stream.get(k) for k in keys}, packets


def decoded(path, channels, *args):
    return floats(ffmpeg("-i", path, "-map", "0:a:0", *args, "-f", "f32le", "-c:a", "pcm_f32le", "-"), channels)


def noise(count, channels, seed, level=0.2):
    rng = random.Random(seed)
    return [[rng.uniform(-level, level) for _ in range(count)] for _ in range(channels)]


def same(ours, theirs, skip=()):
    """The two files must look the same to ffprobe."""
    (a, pa), (b, pb) = probe(ours), probe(theirs)
    for key in a:
        assert key in skip or a[key] == b[key], (ours, key, a[key], b[key])
    assert pa == pb, (ours, len(pa), len(pb), [x for x in zip(pa, pb) if x[0] != x[1]][:3], pa[-1], pb[-1])


MASKS = {1: 0x4, 2: 0x3, 3: 0x7, 4: 0x33, 5: 0x37, 6: 0x3F}


def packet_bytes(path):
    return sum(int(p[2]) for p in probe(path)[1])


def like(d, codec, goal, name):
    """Codes `in.wav` here at the quality whose packets take `goal` bytes or up to 2 % less. The sizes of
    libvorbis jump at some qualities, so it has to be this side that follows."""
    low, high = -1.0, 10.0
    for _ in range(12):
        middle = (low + high) / 2
        bmpeg("-i", d / "in.wav", "-c:a", codec, "-q:a", f"{middle:.3f}", d / name)
        size = packet_bytes(d / name)
        if 0.98 * goal <= size <= goal:
            return
        low, high = (middle, high) if size < goal else (low, middle)


def contest(d, codec, other, cases, slack=0.5, span=None):
    """Codes three kinds of sound here and with FFmpeg. Ours must have less audible noise or a better signal
    to noise ratio. Without `span` both get the same options. With it these name a quality: our file is then
    made as large as FFmpeg's, and the mean ratio of the sizes at the same quality must lie in `span`."""
    worse, ratios = [], []
    for kind in (music, speech, clicks):
        for channels, args in cases:
            sound = kind(48000, channels, 1.5)
            write_wav(d / "in.wav", sound, 48000, MASKS[channels])
            bmpeg("-i", d / "in.wav", "-c:a", codec, *args, d / "o.mka")
            ffmpeg("-i", d / "in.wav", "-c:a", other, *args, d / "t.mka")
            if span:
                ratios.append(packet_bytes(d / "o.mka") / packet_bytes(d / "t.mka"))
                like(d, codec, packet_bytes(d / "t.mka"), "o.mka")
            line = []
            for name in ("o.mka", "t.mka"):
                back = decoded(d / name, channels)
                line.append((snr(sound, back), *noise_to_mask(sound, back, 48000), packet_bytes(d / name)))
            ours, theirs = line
            print(f"  {kind.__name__} {channels} channels {' '.join(args)}: "
                  f"SNR {ours[0]:.1f} / {theirs[0]:.1f} dB, noise to mask {ours[1]:.1f} / {theirs[1]:.1f} dB, "
                  f"audible {100 * ours[2]:.1f} / {100 * theirs[2]:.1f} %, {ours[3]} / {theirs[3]} bytes"
                  + (f", {ratios[-1]:.2f} of the size at this quality" if span else ""), flush=True)
            if ours[1] > theirs[1] + slack and ours[0] < theirs[0]:
                worse.append((kind.__name__, channels, args))
    assert not worse, worse
    if span:
        mean = sum(ratios) / len(ratios)
        assert span[0] < mean < span[1], mean
    return 3 * len(cases)


def run(*parts):
    """Runs the parts, or only those that the command line names after the program."""
    with tempfile.TemporaryDirectory() as directory:
        total = 0
        for part in parts:
            if len(sys.argv) > 2 and part.__name__ not in sys.argv[2:]:
                continue
            number = part(Path(directory))
            print(f"{part.__name__}: {number}", flush=True)
            total += number
        print(f"ok {total} cases")
