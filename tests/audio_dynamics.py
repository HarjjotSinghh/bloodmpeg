"""Check the loudness, dynamics, tempo, silence and channel filters of -af against FFmpeg.

Usage: python3 tests/audio_dynamics.py out/bmpeg

Covers loudnorm, atempo, acompressor, agate, alimiter, dynaudnorm, silenceremove, aecho, anull,
channelmap, volumedetect and ebur128. Fixtures are numeric: sines and seeded noise whose level
changes, with stretches of digital silence. Never play them.

Every case runs one chain through bmpeg and through FFmpeg and compares the 16-bit WAV files. The
channel count, the sample rate and the number of frames must be identical, and every sample must be
within 1 step. Filters that only copy samples must be exact, and so must atempo on x86 (FFmpeg rounds
differently on ARM, so there 1 step is allowed), but for its end:
FFmpeg may align the last fragment twice, depending on the size of the packets it reads, so its own
length changes with them. Where the lengths differ, all but the last two windows must be exact.

loudnorm works at 192 kHz. Input at that rate is held to 1 step. Input at another rate goes through
a resampler that is not FFmpeg's, so there the loudness that FFmpeg measures in both outputs must
agree within 0.1 LU, and the signal-to-noise ratio between them must exceed 40 dB.
"""
import json
import math
import os
import platform
import random
import re
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

# FFmpeg's compiler joins a product and a sum into one rounding on ARM, but not on x86. bmpeg follows x86.
SAME_ROUNDING = platform.machine() in ("x86_64", "AMD64")


def ffmpeg(*args, level="error"):
    done = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-v", level, "-y", *args],
                          capture_output=True, timeout=300, stdin=subprocess.DEVNULL)
    assert done.returncode == 0, (args, done.stderr[-2000:])
    return done.stderr.decode()


def bmpeg(*args, reject=False):
    Path(args[-1]).unlink(missing_ok=True)
    done = subprocess.run([binary, *args], env={**os.environ, "PATH": "/nonexistent"},
                          capture_output=True, timeout=300, stdin=subprocess.DEVNULL)
    text = done.stderr.decode() + done.stdout.decode()
    assert done.returncode == int(reject), (args, done.returncode, text)
    if reject:
        assert "bmpeg:" in text, (args, text)
        assert not Path(args[-1]).exists(), ("a refused conversion left its output", args)
    return text


def write_wav(path, channels, rate, values):
    body = struct.pack("<%dh" % len(values), *values)
    head = b"RIFF" + struct.pack("<I", 36 + len(body)) + b"WAVEfmt " + struct.pack(
        "<IHHIIHH", 16, 1, channels, rate, rate * channels * 2, channels * 2, 16)
    Path(path).write_bytes(head + b"data" + struct.pack("<I", len(body)) + body)


def read_wav(path):
    """(channels, rate, samples) of a 16-bit WAV file."""
    data = Path(path).read_bytes()
    assert data[:4] == b"RIFF" and data[8:12] == b"WAVE", path
    at, channels, rate = 12, None, None
    while at + 8 <= len(data):
        tag, size = data[at:at + 4], struct.unpack_from("<I", data, at + 4)[0]
        if tag == b"fmt ":
            channels, rate = struct.unpack_from("<HI", data, at + 10)
            assert struct.unpack_from("<H", data, at + 22)[0] == 16, path
        if tag == b"data":
            body = data[at + 8:at + 8 + size]
            return channels, rate, struct.unpack("<%dh" % (len(body) // 2), body[:len(body) // 2 * 2])
        at += 8 + size + size % 2
    raise AssertionError("no data chunk in " + str(path))


def moving(channels, rate, seconds, seed, noise=0.03, gaps=()):
    """Sines whose level climbs, falls and jumps, plus noise. Each gap is a silent span in seconds."""
    rng = random.Random(seed)
    values = []
    for i in range(int(rate * seconds)):
        t = i / rate
        level = 0.08 + 0.75 * (0.5 - 0.5 * math.cos(2 * math.pi * t / 2.7)) * (0.3 if int(t * 1.3) % 3 == 1 else 1)
        still = any(a <= t < b for a, b in gaps)
        for c in range(channels):
            v = math.sin(2 * math.pi * (210 + 130 * c) * t) * 0.7 + math.sin(2 * math.pi * 1900 * t) * 0.2
            v = 0 if still else level * v + rng.uniform(-noise, noise)
            values.append(max(-32768, min(32767, round(v * 32767))))
    return values


def outputs(source, spec):
    mine, theirs = work / "mine.wav", work / "theirs.wav"
    ffmpeg("-i", str(source), "-af", spec, "-c:a", "pcm_s16le", str(theirs))
    bmpeg("-i", str(source), "-af", spec, str(mine))
    m, t = read_wav(mine), read_wav(theirs)
    assert m[:2] == t[:2], (source.name, spec, "format", m[:2], t[:2])
    assert len(m[2]) == len(t[2]) > 0, (source.name, spec, "samples", len(m[2]), len(t[2]))
    return m[2], t[2]


def compare(source, spec, tolerance=1):
    m, t = outputs(source, spec)
    apart = [abs(x - y) for x, y in zip(m, t) if x != y]
    worst = max(apart, default=0)
    assert worst <= tolerance, (source.name, spec, "worst difference", worst, "allowed", tolerance)
    # A difference of one is a value close to the middle between two steps, so it has to be rare.
    assert len(apart) <= len(m) // 100, (source.name, spec, "samples that differ", len(apart), "of", len(m))


def all_of(name, sources, bodies, tolerance=1):
    for source in sources:
        for body in bodies:
            compare(work / source, f"{name}={body}" if body else name, tolerance)
    print(f"ok {name}: {len(sources) * len(bodies)} cases")
    return len(sources) * len(bodies)


def dynamics():
    both = ["d.wav", "m.wav"]
    # For s= FFmpeg turns a number that is too large into an integer. ARM and x86 give another result
    # for that, and with it another curve. bmpeg follows x86.
    squeezed = ["s=5", "r=0.2:s=3", "n=0:s=5", "b=1:s=3:g=4:f=100", "f=300:g=61:n=0:c=1:s=4"]
    if not SAME_ROUNDING:
        squeezed = []
    return (
        all_of("acompressor", both, ["", "threshold=0.05:ratio=8:makeup=2", "detection=peak:threshold=0.05",
                                     "link=maximum:threshold=0.05:mix=0.4:knee=1", "mode=upward",
                                     "level_in=2:level_sc=0.5:attack=1:release=50:ratio=20:threshold=0.02"])
        + all_of("agate", both, ["", "threshold=0.2:range=0.5", "detection=peak:threshold=0.1", "mode=upward",
                                 "level_in=2:level_sc=0.5:threshold=0.3", "link=maximum:ratio=9000:knee=1"])
        + all_of("alimiter", both, ["", "limit=0.3", "limit=0.2:level=0", "limit=0.3:asc=1:asc_level=0.9",
                                    "limit=0.3:latency=1", "level_in=2:level_out=0.5:attack=20:release=200"])
        # The default window of 31 frames is longer than the fixtures, g=5:f=100 is much shorter.
        + all_of("dynaudnorm", both, ["", "g=5:f=100", "g=13:p=0.5:m=3", "c=1", "b=1"] + squeezed))


def tempo():
    bodies = ["1.5", "tempo=0.7", "0.5", "0.9", "2", "100"]
    write_wav(work / "brief.wav", 2, 44100, moving(2, 44100, 1.1, 2, noise=0.002))
    window, uneven = 2048, 0
    for name, channels in (("d.wav", 2), ("m.wav", 1), ("brief.wav", 2)):
        for body in bodies if name != "brief.wav" else bodies[:-1] + ["20"]:
            source, mine, theirs = work / name, work / "mine.wav", work / "theirs.wav"
            ffmpeg("-i", str(source), "-af", "atempo=" + body, "-c:a", "pcm_s16le", str(theirs))
            bmpeg("-i", str(source), "-af", "atempo=" + body, str(mine))
            m, t = read_wav(mine), read_wav(theirs)
            assert m[:2] == t[:2], (name, body, m[:2], t[:2])
            m, t = m[2], t[2]
            if len(m) != len(t):
                assert abs(len(m) - len(t)) < window * channels, (name, body, "samples", len(m), len(t))
                uneven += 1
                m, t = m[:len(t) - 2 * window * channels], t[:len(t) - 2 * window * channels]
            worst = max((abs(x - y) for x, y in zip(m, t)), default=0)
            assert len(m) > 0 and worst <= (0 if SAME_ROUNDING else 1), (name, body, "worst difference", worst)
    assert uneven <= 6, ("atempo ended differently in too many cases", uneven)
    print(f"ok atempo: 18 cases, {uneven} with another end")
    return 18


def edits():
    quiet = "stop_periods=-1:stop_duration=0.2"
    # The rounding errors of a window of one sample decide where this one cuts.
    narrow = [f"{quiet}:stop_threshold=0.01:window=0"] if SAME_ROUNDING else []
    return (
        tempo()
        + all_of("silenceremove", ["g.wav"], [
            "", "1:0:-50dB", "start_periods=1:start_threshold=0.01:start_silence=0.2",
            "start_periods=2:start_duration=0.1:start_threshold=0.01:start_silence=0.3",
            "start_periods=1:start_threshold=0.02:start_mode=all:start_duration=0.05",
            f"{quiet}:stop_threshold=-40dB", f"{quiet}:stop_threshold=0.01:stop_silence=0.1",
            f"{quiet}:stop_threshold=0.02:stop_mode=any", "stop_periods=2:stop_duration=0.2:stop_threshold=0.01",
            f"{quiet}:stop_threshold=-40dB:detection=peak", f"{quiet}:stop_threshold=-40dB:detection=avg",
            f"{quiet}:stop_threshold=-40dB:detection=dev"] + narrow, 0)
        + all_of("aecho", ["d.wav", "m.wav"], ["", "0.6:0.3:1000:0.3", "0.6:0.3:3050:0.3", "0.8:0.9:40|75.5:0.4|0.3"])
        + all_of("anull", ["d.wav", "m.wav"], [""], 0)
        + all_of("channelmap", ["d.wav"], ["1|0", "map=FR-FL|FL-FR:channel_layout=stereo"], 0)
        + all_of("channelmap", ["m.wav"], ["0", "0|0"], 0))


def chains():
    specs = ["volume=0.5,atempo=1.5", "volume=0.5,aecho", "afade=d=2,acompressor=threshold=0.05",
             "lowpass=1000,acompressor=threshold=0.05", "volumedetect,volume=0.5", "atempo=2,dynaudnorm",
             "silenceremove=1:0:0.01,alimiter=limit=0.3"]
    for spec in specs:
        compare(work / "d.wav", spec)
    print(f"ok chains: {len(specs)} cases")
    return len(specs)


def report_block(text, start):
    """The JSON object after `start`."""
    text = text[text.index(start):]
    return json.loads(text[text.index("{"):text.index("}") + 1])


def loudness(path):
    text = ffmpeg("-i", str(path), "-af", "ebur128=framelog=quiet", "-f", "null", "-", level="info")
    return float(re.search(r"I:\s+(-?[\d.]+) LUFS", text[text.rindex("Summary:"):])[1])


def loudnorm():
    bodies = ["", "I=-14:TP=-1:LRA=11", "I=-5:TP=-9:LRA=1", "linear=0:offset=2"]
    count = all_of("loudnorm", ["h.wav"], bodies) + all_of("loudnorm", ["h1.wav"], ["", "dual_mono=1"])
    # Shorter than the three seconds of the first window.
    count += all_of("loudnorm", ["short.wav"], ["", "I=-14:TP=-1:LRA=11"])
    linear = "I=-16:TP=-1.5:LRA=11:measured_I=-11.3:measured_TP=-4.4:measured_LRA=2:measured_thresh=-22:offset=0.3"
    count += all_of("loudnorm", ["d.wav", "m.wav"], [linear])

    for name, body in (("d.wav", ""), ("m.wav", "I=-16:TP=-1.5:LRA=11"), ("d.wav", "I=-14:TP=-2")):
        m, t = outputs(work / name, "loudnorm=" + body if body else "loudnorm")
        noise = sum((x - y) ** 2 for x, y in zip(m, t)) or 1
        ratio = 10 * math.log10(sum(x * x for x in t) / noise)
        assert ratio > 40, (name, body, "SNR", ratio)
        a, b = loudness(work / "mine.wav"), loudness(work / "theirs.wav")
        assert abs(a - b) <= 0.1001, (name, body, "loudness", a, b)
        count += 1

    # The first pass of a two-pass run: the same numbers under the same names.
    for name, body, slack in (("h.wav", "", 0), ("h.wav", "I=-14:TP=-1", 0), ("d.wav", "", 0.1)):
        spec = "loudnorm=" + body + (":" if body else "") + "print_format=json"
        theirs = report_block(ffmpeg("-i", str(work / name), "-af", spec, "-f", "null", "-", level="info"), "loudnorm")
        mine = report_block(bmpeg("-i", str(work / name), "-af", spec, str(work / "mine.wav")), "loudnorm")
        assert list(mine) == list(theirs), (spec, mine, theirs)
        for key, value in theirs.items():
            if key == "normalization_type":
                assert mine[key] == value, (spec, key, mine[key], value)
            else:
                assert abs(float(mine[key]) - float(value)) <= slack + 1e-9, (spec, key, mine[key], value)
        count += 1

    spec = "loudnorm=print_format=summary"
    theirs = ffmpeg("-i", str(work / "h.wav"), "-af", spec, "-f", "null", "-", level="info")
    mine = bmpeg("-i", str(work / "h.wav"), "-af", spec, str(work / "mine.wav"))
    wanted = re.findall(r"^(?:Input|Output|Normalization|Target).*:.*(?:LUFS|dBTP|LU|Dynamic|Linear)$", theirs, re.M)
    assert len(wanted) == 10, theirs
    for line in wanted:
        assert line in mine.splitlines(), (line, mine)
    print(f"ok loudnorm: {count + 1} cases")
    return count + 1


def gauges():
    count = 0
    for name in ("d.wav", "m.wav", "g.wav"):
        theirs = ffmpeg("-i", str(work / name), "-af", "volumedetect", "-f", "null", "-", level="info")
        mine = bmpeg("-i", str(work / name), "-af", "volumedetect", str(work / "mine.wav"))
        strip = lambda text: [x.split("] ", 1)[1].strip() for x in text.splitlines() if "volumedetect" in x and "] " in x]
        # FFmpeg also reports on an empty graph that it only sets up.
        wanted = [x for x in strip(theirs) if x != "n_samples: 0"]
        assert len(wanted) >= 4 and strip(mine) == wanted, (name, strip(mine), wanted)
        count += 1
    for name, body in (("d.wav", "peak=true"), ("d.wav", "peak=sample+true"), ("m.wav", ""),
                       ("m.wav", "dualmono=true"), ("g.wav", "")):
        spec = "ebur128=" + body if body else "ebur128"
        theirs = ffmpeg("-i", str(work / name), "-af", spec, "-f", "null", "-", level="info")
        mine = bmpeg("-i", str(work / name), "-af", spec, str(work / "mine.wav"))
        rows = lambda text: re.findall(r"^ +(?:I|Threshold|LRA|LRA low|LRA high|Peak): .*$|^ +[A-Z][a-z ]+:$",
                                       text[text.rindex("Summary:"):], re.M)
        assert len(rows(theirs)) >= 8 and rows(mine) == rows(theirs), (name, spec, rows(mine), rows(theirs))
        count += 1
    print(f"ok reports: {count} cases")
    return count


def encoders():
    """Loudness-normalised speech and music mostly goes to a compressed file, at a rate the codec has."""
    for suffix, rate in (("m4a", 96000), ("mp3", 48000), ("flac", 192000)):
        out = work / ("norm." + suffix)
        bmpeg("-i", str(work / "d.wav"), "-af", "loudnorm=I=-16", str(out))
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=sample_rate", "-of", "csv=p=0",
                                str(out)], capture_output=True, check=True)
        assert int(probe.stdout.split()[0]) == rate, (suffix, probe.stdout)
        # A lossy codec moves the loudness itself, so FFmpeg's result goes through the same encoder.
        ffmpeg("-i", str(work / "d.wav"), "-af", "loudnorm=I=-16", str(work / "theirs.wav"))
        reference = work / ("reference." + suffix)
        bmpeg("-i", str(work / "theirs.wav"), "-ar", str(rate), str(reference))
        a, b = loudness(out), loudness(reference)
        assert abs(a - b) <= 0.1001, (suffix, a, b)
    print("ok loudnorm into AAC, MP3 and FLAC: 3 cases")
    return 3


def refusals():
    cases = [
        ("loudnorm=I=0", "loudnorm"), ("loudnorm=TP=1", "loudnorm"), ("loudnorm=LRA=0", "loudnorm"),
        ("loudnorm=print_format=xml", "loudnorm"), ("loudnorm=nosuch=1", "loudnorm"), ("loudnorm=I=nan", "loudnorm"),
        ("atempo=0.49", "atempo"), ("atempo=101", "atempo"), ("atempo=fast", "atempo"),
        ("acompressor=ratio=0.5", "acompressor"), ("acompressor=mode=sideways", "acompressor"),
        ("acompressor=attack=inf", "acompressor"), ("agate=range=2", "agate"), ("alimiter=limit=0", "alimiter"),
        ("alimiter=attack=1e9", "alimiter"), ("dynaudnorm=g=2", "dynaudnorm"), ("dynaudnorm=f=1", "dynaudnorm"),
        ("dynaudnorm=o=0.5", "dynaudnorm"), ("silenceremove=start_periods=-1", "silenceremove"),
        ("silenceremove=detection=median", "silenceremove"), ("silenceremove=detection=ptp", "silenceremove"),
        ("silenceremove=window=99999999", "silenceremove"), ("aecho=0.6:0.3:1000|500:0.5", "aecho"),
        ("aecho=0.6:0.3:0:0.5", "aecho"), ("aecho=0.6:0.3:90001:0.5", "aecho"), ("aecho=2", "aecho"),
        ("channelmap", "channelmap"), ("channelmap=5", "channelmap"), ("channelmap=map=FC-FL", "channelmap"), ("ebur128=video=1", "ebur128"),
        ("ebur128=nosuch=1", "ebur128"), ("volumedetect=x=1", "volumedetect"), ("anull=1", "anull"),
        ("silenceremove=1:0:0.99", "no audio samples"),
    ]
    for spec, name in cases:
        message = bmpeg("-i", str(work / "d.wav"), "-af", spec, str(work / "refused.wav"), reject=True)
        assert name in message, (spec, message)
    print(f"ok {len(cases)} refusals")
    return len(cases)


def main():
    global work
    with tempfile.TemporaryDirectory(dir=os.environ.get("BMPEG_TEST_DIR")) as scratch:
        work = Path(scratch)
        write_wav(work / "d.wav", 2, 44100, moving(2, 44100, 6.3, 1, noise=0.002))
        write_wav(work / "m.wav", 1, 48000, moving(1, 48000, 5.1, 2, noise=0.002))
        write_wav(work / "g.wav", 2, 44100, moving(2, 44100, 4.0, 3, gaps=((0, 0.5), (1.2, 1.9), (2.6, 3.0), (3.7, 4))))
        write_wav(work / "h.wav", 2, 192000, moving(2, 192000, 5.0, 4))
        write_wav(work / "h1.wav", 1, 192000, moving(1, 192000, 4.0, 5))
        write_wav(work / "short.wav", 2, 192000, moving(2, 192000, 1.3, 6))
        total = dynamics() + edits() + chains() + loudnorm() + gauges() + encoders() + refusals()
        print(f"ok {total} cases")


binary = os.path.abspath(sys.argv[1])
work = Path(".")
if __name__ == "__main__":
    main()
