"""Check audio mixing with `-filter_complex amix` against FFmpeg sample values.

Usage: python3 tests/mixing.py /absolute/path/to/bmpeg
Needs ffmpeg on PATH. Fixtures are seeded numeric noise and low tones. Never play them.
"""
import array
import math
import operator
import os
import random
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

RATE = 48000
OUT = ("-map", "[out]")


def reference(*args):
    """Samples from FFmpeg for the same inputs and options."""
    return pcm16(subprocess.check_output(
        ["ffmpeg", "-nostdin", "-v", "error", "-xerror", *args, "-f", "s16le", "-"], timeout=45))


def convert(*args, reject=False):
    # An empty PATH proves that bmpeg does not call FFmpeg.
    result = subprocess.run([binary, *args], env={**os.environ, "PATH": "/nonexistent"},
                            capture_output=True, timeout=45)
    assert result.returncode == int(reject), (args, result.returncode, result.stderr)
    if reject:
        assert b"bmpeg:" in result.stderr, (args, result.stderr)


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


def inputs(*paths):
    return [arg for path in paths for arg in ("-i", path)]


def noise(channels, frames, seed, peak):
    """White noise, different in each channel and input, starting and ending at both extremes."""
    rng = random.Random(seed)
    samples = [rng.randint(-peak, peak) for _ in range(frames * channels)]
    samples[:2] = samples[-2:] = [-peak, peak]
    return samples


def tones(channels, frames, rate, seed):
    """Low tones, different in each channel, which rate conversion should preserve."""
    rng = random.Random(seed)
    voices = [[(rng.uniform(200, 3000), rng.uniform(0, 6)) for _ in range(4)]
              for _ in range(channels)]
    fade = rate // 50
    return [round(2500 * min(1, i / fade, (frames - 1 - i) / fade)
                  * sum(math.sin(2 * math.pi * hz * i / rate + phase) for hz, phase in voice))
            for i in range(frames) for voice in voices]


def model(sources, channels, weights, duration, normalize):
    """The mix by definition. With no dropout transition, gains change when an input ends."""
    lengths = [len(source) for source in sources]
    total = {"longest": max(lengths), "shortest": min(lengths), "first": lengths[0]}[duration]
    mixed = []
    for i in range(total):
        live = [(source[i], weight) for source, weight in zip(sources, weights) if i < len(source)]
        scale = sum(abs(weight) for _, weight in live) if normalize else 1
        value = sum(sample * weight for sample, weight in live) / scale if live else 0
        mixed.append(max(-32768, min(32767, round(value))))
    return mixed


def worst(label, actual, expected):
    assert len(actual) == len(expected), (label, "samples", len(actual), "expected", len(expected))
    assert len(actual), (label, "empty")
    return max(map(abs, map(operator.sub, actual, expected)))


def snr(actual, expected):
    error = sum(d * d for d in map(operator.sub, actual, expected))
    return 10 * math.log10(max(1, sum(x * x for x in expected)) / max(error, 1e-9))


def exact():
    """Same rate and layout: every sample must match FFmpeg and the definition within 1."""
    count = 0
    zero = ":dropout_transition=0"
    for channels in (1, 2):
        # Lengths differ and are not multiples of common block sizes.
        long, short, middle = (noise(channels, frames, seed + channels, 30000)
                               for frames, seed in ((15013, 100), (7001, 200), (10007, 300)))
        equal = noise(channels, 15013, 400 + channels, 30000)
        files = {"long": long, "short": short, "middle": middle, "equal": equal}
        for name, samples in files.items():
            write_wav(f"{name}{channels}.wav", samples, channels, RATE)
        pair, reverse, same = ["long", "short"], ["short", "long"], ["long", "equal"]
        three = ["long", "short", "middle"]
        # graph, -map options, files in -i order, files in mixing order, weights, duration, normalize
        cases = [
            ("amix", (), same, same, (1, 1), "longest", True),
            ("amix=inputs=2", (), same, same, (1, 1), "longest", True),
            ("amix=inputs=2:weights='1 2'", (), same, same, (1, 2), "longest", True),
            ("amix=inputs=2:normalize=0", (), same, same, (1, 1), "longest", False),
            ("amix=inputs=2:weights='0.25 0.5':normalize=0", (), same, same,
             (0.25, 0.5), "longest", False),
            ("amix=inputs=2:duration=longest:normalize=0", (), pair, pair,
             (1, 1), "longest", False),
            ("amix=inputs=2:duration=longest:weights='1 2':normalize=0:dropout_transition=0", (),
             pair, pair, (1, 2), "longest", False),
            *((f"amix=inputs=2:duration={mode}{zero}", (), order, order, (1, 1), mode, True)
              for mode in ("shortest", "first", "longest") for order in (pair, reverse)),
            ("amix=inputs=2:duration=longest:weights='1 2'" + zero, (), pair, pair,
             (1, 2), "longest", True),
            ("[0:a][1:a][2:a]amix=inputs=3[out]", OUT, ["long", "equal", "long"],
             ["long", "equal", "long"], (1, 1, 1), "longest", True),
            ("[0:a][1:a][2:a]amix=inputs=3" + zero + "[out]", OUT, three, three,
             (1, 1, 1), "longest", True),
            # Labels, not file order, decide the weights and which input is first.
            ("[2:a][0:a][1:a]amix=inputs=3:duration=first:weights='1 2 3'" + zero + "[out]", OUT,
             three, ["middle", "long", "short"], (1, 2, 3), "first", True),
        ]
        for graph, options, given, order, weights, duration, normalize in cases:
            label, target = (channels, graph, given), f"exact{count}.wav"
            args = [*inputs(*(f"{name}{channels}.wav" for name in given)),
                    "-filter_complex", graph, *options]
            expected = reference(*args)
            defined = model([files[name] for name in order], channels, weights, duration, normalize)
            assert worst((label, "fixture"), expected, defined) <= 1, (label, "fixture")
            convert(*args, target)
            error = worst(label, read_wav(target, channels, RATE), expected)
            assert error <= 1, (label, "sample error", error)
            count += 1
    print(f"PASS {count} mixes match FFmpeg, sample error <= 1")


def transition():
    """After an input ends, the default two-second transition raises the remaining gain slowly."""
    write_wav("tail.wav", tones(1, RATE * 3 // 2, RATE, 500), 1, RATE)
    write_wav("head.wav", tones(1, RATE // 2, RATE, 501), 1, RATE)
    args = [*inputs("tail.wav", "head.wav"), "-filter_complex", "amix=inputs=2"]
    expected = reference(*args)
    convert(*args, "transition.wav")
    actual = read_wav("transition.wav", 1, RATE)
    assert len(actual) == len(expected) == RATE * 3 // 2, (len(actual), len(expected))
    assert worst("before transition", actual[:RATE // 2], expected[:RATE // 2]) <= 1
    # FFmpeg changes the gain once per block, so block size affects it. A jump or no change is
    # well below this level.
    level = snr(actual[RATE // 2:], expected[RATE // 2:])
    assert level > 25, ("transition SNR", level)
    print("PASS default dropout transition")


def layouts(counts):
    """Graph text that gives each input one layout, and the pads to mix.

    bmpeg mixes in stereo if any input is stereo. FFmpeg's choice for mono with stereo depends on
    its version and the input order, so its reference graph names the layout.
    """
    layout = "stereo" if max(counts) == 2 else "mono"
    return ("".join(f"[{i}:a]aformat=channel_layouts={layout}[a{i}];" for i in range(len(counts)))
            + "".join(f"[a{i}]" for i in range(len(counts))))


def channel_counts():
    for name, channels, seed in (("m0", 1, 600), ("m1", 1, 601), ("s0", 2, 602), ("s1", 2, 603)):
        write_wav(name + ".wav", noise(channels, 12007, seed, 10000), channels, RATE)
    cases = [(("m0", "m1"), 2), (("s0", "s1"), 1), (("m0", "s0"), 2), (("s0", "m0"), 2),
             (("s0", "m0"), 1)]
    for index, (names, channels) in enumerate(cases):
        paths, tail = inputs(*(name + ".wav" for name in names)), (*OUT, "-ac", str(channels))
        mix = "amix=inputs=2:weights='1 2'[out]"
        named = layouts([2 if name.startswith("s") else 1 for name in names])
        expected = reference(*paths, "-filter_complex", named + mix, *tail)
        convert(*paths, "-filter_complex", f"[0:a][1:a]{mix}", *tail, f"channels{index}.wav")
        actual = read_wav(f"channels{index}.wav", channels, RATE)
        error = worst((names, channels), actual, expected)
        assert error <= 1, (names, channels, "sample error", error)
    print(f"PASS {len(cases)} mono and stereo mixes, sample error <= 1")


def rates():
    # Input rates, input channels, output rate, output channels. Every input lasts half a second.
    cases = [((44100, 48000), (2, 2), 48000, 2), ((48000, 44100), (2, 2), 44100, 2),
             ((48000, 48000), (1, 1), 16000, 1), ((16000, 48000), (1, 2), 48000, 2),
             ((44100, 48000, 32000), (1, 1, 1), 48000, 1)]
    for index, (before, counts, after, channels) in enumerate(cases):
        names = [f"rate{index}-{i}.wav" for i in range(len(before))]
        for i, name in enumerate(names):
            write_wav(name, tones(counts[i], before[i] // 2, before[i], 700 + 10 * index + i),
                      counts[i], before[i])
        pads = "".join(f"[{i}:a]" for i in range(len(names)))
        mix = f"amix=inputs={len(names)}:dropout_transition=0[out]"
        tail = (*OUT, "-ar", str(after), "-ac", str(channels))
        expected = reference(*inputs(*names), "-filter_complex", layouts(counts) + mix, *tail)
        convert(*inputs(*names), "-filter_complex", pads + mix, *tail, f"rates{index}.wav")
        actual = read_wav(f"rates{index}.wav", channels, after)
        for kind, samples in (("actual", actual), ("fixture", expected)):
            frames = len(samples) // channels
            assert abs(frames - after // 2) <= 2, (cases[index], kind, "frames", frames)
        start, end = after // 100, after // 2 - after // 100
        for c in range(channels):
            level = snr(actual[c::channels][start:end], expected[c::channels][start:end])
            # One sample of delay or nearest-neighbour conversion falls below this.
            assert level > 50, (cases[index], "channel", c, "SNR", level)
    print(f"PASS {len(cases)} mixes with rate conversion, frame count within 2, SNR > 50 dB")


def invalid():
    for i in range(3):
        write_wav(f"in{i}.wav", noise(1, 4001, 800 + i, 20000), 1, RATE)
    two, three = inputs("in0.wav", "in1.wav"), inputs("in0.wav", "in1.wav", "in2.wav")
    cases = [
        *((two, graph, ()) for graph in (
            "", "nosuchmix=inputs=2", "amix=inputs=0", "amix=inputs=-2", "amix=inputs=two",
            "amix=inputs=3", "amix=inputs=2:duration=middle", "amix=inputs=2:normalize=2",
            "amix=inputs=2:dropout_transition=-1", "amix=inputs=2:weights='1 x'",
            "amix=inputs=2:nosuch=1")),
        (inputs("in0.wav"), "amix=inputs=2", ()),
        (two, "[0:a][1:a]amix=inputs=2[out", OUT),
        (two, "[0:a][]amix=inputs=2[out]", OUT),
        (two, "[0:a][9:a]amix=inputs=2[out]", OUT),
        (two, "[0:a][nosuch]amix=inputs=2[out]", OUT),
        (two, "[0:a][1:a]amix=inputs=2[other]", OUT),
        (two, "[0:a][1:a]amix=inputs=3[out]", OUT),
        (three, "[0:a][1:a][2:a]amix=inputs=2[out]", OUT),
    ]
    for index, (given, graph, options) in enumerate(cases):
        target = Path(f"invalid{index}.wav")
        convert(*given, "-filter_complex", graph, *options, target, reject=True)
        assert not target.exists(), (graph, "left an output file")
    Path("kept.wav").write_bytes(b"keep me")
    convert(*two, "-filter_complex", "amix=inputs=2", "kept.wav", reject=True)
    assert Path("kept.wav").read_bytes() == b"keep me"
    print(f"PASS {len(cases)} malformed graphs rejected, no output left and no overwrite")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not os.path.isabs(sys.argv[1]):
        sys.exit("usage: mixing.py /absolute/path/to/bmpeg")
    binary = sys.argv[1]
    with tempfile.TemporaryDirectory() as directory:
        os.chdir(directory)
        exact()
        transition()
        channel_counts()
        rates()
        invalid()
        os.chdir("/")
