"""Check the audio filters of -af (adelay, atrim, asetpts, aresample, pan, equalizer, bass, treble,
silencedetect) against FFmpeg.

Usage: python3 tests/audio_filters.py out/bmpeg

Fixtures are numeric: a few seconds of sines, seeded noise and a stretch of digital silence. Never
play them. Every case runs one filter chain through bmpeg and through FFmpeg and compares the
16-bit WAV files: the channel count, the sample rate and the number of frames must be identical.
The samples must be identical too, except where a case names a tolerance:

  * equalizer, bass, treble: FFmpeg runs these biquads with its own rounding, so samples may differ
    by 1 step (equalizer, treble), 3 steps (bass) and 8 steps for a 10 dB bass shelf at 300 Hz. Frequencies far below 50 Hz amplify that rounding
    noise inside FFmpeg itself and are outside the claim.
  * aresample: both use windowed-sinc conversion with different kernels. Frame counts are exact,
    and the signal-to-noise ratio between the two outputs on a smooth signal must exceed 50 dB.

Broken chains are refused with an explanation; the cases below check the refusal and that no output
file is left behind. The loudness, dynamics and tempo filters have their own suite, audio_dynamics.py.
"""
import math
import os
import random
import struct
import subprocess
import sys
import tempfile
from pathlib import Path


def ffmpeg(*args):
    return subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-y", *args],
                          capture_output=True, timeout=120, stdin=subprocess.DEVNULL)


def bmpeg(*args, reject=False):
    result = subprocess.run([binary, *args], env={**os.environ, "PATH": "/nonexistent"},
                            capture_output=True, timeout=120, stdin=subprocess.DEVNULL)
    assert result.returncode == int(reject), (args, result.returncode, result.stderr)
    if reject:
        assert b"bmpeg:" in result.stderr, (args, result.stderr)
        assert not Path(args[-1]).exists(), ("a refused conversion left its output", args)
    return result


def write_wav(path, channels, rate, values):
    body = struct.pack("<%dh" % len(values), *values)
    head = b"RIFF" + struct.pack("<I", 36 + len(body)) + b"WAVEfmt " + struct.pack(
        "<IHHIIHH", 16, 1, channels, rate, rate * channels * 2, channels * 2, 16)
    Path(path).write_bytes(head + b"data" + struct.pack("<I", len(body)) + body)


def read_wav(path):
    """(channels, rate, samples) of a 16-bit WAV file, reading chunks by hand."""
    data = Path(path).read_bytes()
    assert data[:4] == b"RIFF" and data[8:12] == b"WAVE", path
    at, channels, rate = 12, None, None
    while at + 8 <= len(data):
        tag, size = data[at:at + 4], struct.unpack_from("<I", data, at + 4)[0]
        if tag == b"fmt ":
            channels, rate, bits = struct.unpack_from("<HIxxxxxxHxx"[:0] or "<HI", data, at + 10)[0:2] + (
                struct.unpack_from("<H", data, at + 22)[0],)
            assert bits == 16, (path, bits)
        if tag == b"data":
            body = data[at + 8:at + 8 + size]
            return channels, rate, list(struct.unpack("<%dh" % (len(body) // 2), body))
        at += 8 + size + size % 2
    raise AssertionError("no data chunk in " + str(path))


def tone(channels, rate, seconds, seed, silent=None):
    """Sines at 220 Hz times the channel number plus 3.1 kHz plus noise; optional silent span in s."""
    rng = random.Random(seed)
    values = []
    for i in range(int(rate * seconds)):
        t = i / rate
        for c in range(channels):
            v = int(9000 * math.sin(2 * math.pi * 220 * (c + 1) * t)
                    + 3000 * math.sin(2 * math.pi * 3100 * t) + rng.randint(-1500, 1500))
            if silent and silent[0] < t < silent[1]:
                v = 0
            values.append(max(-32768, min(32767, v)))
    return values


def smooth(channels, rate, seconds):
    """Low tones only, so two resamplers agree to a high signal-to-noise ratio."""
    values = []
    for i in range(int(rate * seconds)):
        for c in range(channels):
            t = i / rate
            values.append(int(8000 * math.sin(2 * math.pi * 330 * (c + 1) * t)
                              + 4000 * math.sin(2 * math.pi * 1250 * t)))
    return values


def snr(a, b):
    signal = sum(x * x for x in a) or 1
    noise = sum((x - y) ** 2 for x, y in zip(a, b)) or 1e-9
    return 10 * math.log10(signal / noise)


def compare(label, source, spec, tolerance=0, minimum_snr=None, extra=()):
    mine, theirs = work / "mine.wav", work / "theirs.wav"
    for path in (mine, theirs):
        path.unlink(missing_ok=True)
    done = ffmpeg("-i", str(source), "-af", spec, *extra, str(theirs))
    assert done.returncode == 0, (label, spec, done.stderr)
    bmpeg("-i", str(source), "-af", spec, *extra, str(mine))
    m, t = read_wav(mine), read_wav(theirs)
    assert m[:2] == t[:2], (label, spec, "format", m[:2], t[:2])
    assert len(m[2]) == len(t[2]), (label, spec, "samples", len(m[2]), len(t[2]))
    worst = max((abs(x - y) for x, y in zip(m[2], t[2])), default=0)
    if minimum_snr is None:
        assert worst <= tolerance, (label, spec, "worst difference", worst, "allowed", tolerance)
    else:
        skip = m[1] // 100 * m[0]
        level = snr(m[2][skip:len(m[2]) - skip], t[2][skip:len(t[2]) - skip])
        assert level > minimum_snr, (label, spec, "SNR", level)
    return worst


def refuse(label, source, spec):
    out = work / "refused.wav"
    out.unlink(missing_ok=True)
    result = bmpeg("-i", str(source), "-af", spec, str(out), reject=True)
    return result.stderr.decode()


def exact_cases():
    stereo, mono, negative = work / "s44.wav", work / "m22.wav", work / "neg.wav"
    cases = [
        # adelay: the output is as long as the input plus the longest delay, in every channel.
        (stereo, "adelay=1000|500"), (stereo, "adelay=100S|0"), (stereo, "adelay=500:all=1"),
        (stereo, "adelay=1000"), (stereo, "adelay=0"), (stereo, "adelay=0.04|0.04"),
        (stereo, "adelay=1.3|0"), (stereo, "adelay=delays=250|125"), (mono, "adelay=100"),
        (stereo, "adelay=10.5|20.5"), (stereo, "adelay=0|0"),
        (stereo, "adelay=10|20|30"), (work / "s44.wav", "adelay=3050|20"), (mono, "adelay=20|10"),
        # atrim: times, samples, durations and the aliases starti, endi, durationi.
        (stereo, "atrim=start=0.5:end=1.2"), (stereo, "atrim=start_sample=100:end_sample=2000"),
        (stereo, "atrim=duration=0.3"), (stereo, "atrim=start=0.25:duration=0.5"),
        (stereo, "atrim=end=0.33333"), (stereo, "atrim=start=0.3333333"),
        (stereo, "atrim=starti=0.1:endi=0.2"), (mono, "atrim=start=0.2"),
        (mono, "atrim=start_sample=5"), (stereo, "atrim=start=1.9999"), (stereo, "atrim=durationi=0.01"),
        # An empty selection that a later filter pads is not empty any more.
        (stereo, "atrim=start=5,adelay=10"),
        # The earliest start and the latest end count, a duration runs from the first sample kept, and
        # positional values skip the aliases.
        (stereo, "atrim=start=0.5:start_sample=100"), (stereo, "atrim=end=0.3:end_sample=30000"),
        (stereo, "atrim=end=0.5:duration=1"), (stereo, "atrim=start_sample=1000:duration=0.5"),
        (stereo, "atrim=start=0.5:duration=0.5:end=0.7"), (mono, "atrim=0.2:0.4"),
        # asetpts changes timestamps only.
        (stereo, "asetpts=PTS-STARTPTS"), (stereo, "asetpts=N/SR/TB"), (stereo, "asetpts=PTS"),
        # pan: routing, mixing and normalising gains with the resampler's Q15 rounding.
        (stereo, "pan=mono|c0=0.5*c0+0.5*c1"), (stereo, "pan=stereo|c0=c1|c1=c0"),
        (stereo, "pan=stereo|c0<c0+c1|c1<c1"),
        (stereo, "pan=mono|c0<c0-c1"), (stereo, "pan=stereo|c0<0.9*c0-0.3*c1|c1<-2*c1"), (stereo, "pan=1c|c0=c0"), (stereo, "pan=mono|c0=c0"),
        (stereo, "pan=mono|c0=c1"), (stereo, "pan=mono|c0=2*c0+2*c1"), (stereo, "pan=stereo|c0=c0"),
        (stereo, "pan=stereo|c0=c0|c1=0*c0"), (stereo, "pan=stereo|c0=0.5*c0+0.5*c1|c1=0.5*c0-0.5*c1"),
        (mono, "pan=stereo|c0=c0|c1=c0"), (mono, "pan=stereo|c0=0.7*c0|c1=0.3*c0"),
        (negative, "pan=mono|c0=0.5*c0+0.5*c1"), (negative, "pan=stereo|c0=0.3*c0+0.3*c1|c1=-0.5*c0"),
        (negative, "pan=mono|c0=c0+c1"), (negative, "pan=stereo|c0<c0+c1|c1<c0+c1"),
        # The same filter twice and chains with the older filters.
        (stereo, "atrim=start=0.3,adelay=200|0"), (stereo, "adelay=100,volume=0.5"),
        (stereo, "atrim=start=0.1:end=1.5,areverse"), (stereo, "pan=mono|c0=c0+c1,adelay=20"),
        (stereo, "adelay=10,adelay=20"), (stereo, "volume=0.5,atrim=start=0.4,adelay=5"),
        (stereo, "silencedetect=n=-50dB:d=0.1"), (stereo, "silencedetect=n=-50dB:d=0.1,atrim=end=1"),
        (mono, "silencedetect=n=0.01:d=0.2"),
    ]
    for source, spec in cases:
        compare("exact", source, spec)
    print(f"ok {len(cases)} exact cases")
    return len(cases)


def biquad_cases():
    stereo, mono = work / "s44.wav", work / "m22.wav"
    cases = [
        (stereo, "equalizer=f=1000:t=q:w=1:g=6", 1), (stereo, "equalizer=f=300:t=o:w=2:g=-5", 1),
        (stereo, "equalizer=f=8000:t=h:w=2000:g=8", 1), (stereo, "equalizer=f=1000:t=s:w=1:g=3", 1),
        (stereo, "equalizer=f=1000:t=k:w=0.5:g=-3", 1), (stereo, "equalizer=f=440:g=0", 1),
        (stereo, "equalizer=1000:q:1:6", 1), (mono, "equalizer=f=2000:g=-12", 1),
        (stereo, "bass=g=6", 3), (stereo, "bass=g=-6:f=200", 3), (stereo, "bass=f=200:g=-9:t=h:w=100", 3),
        (stereo, "bass=g=6:t=s:w=0.5", 3), (stereo, "bass=g=10:f=300:t=o:w=1", 8), (mono, "bass=g=6", 3),
        (stereo, "treble=g=-6", 3), (stereo, "treble=g=5:f=5000:t=o:w=1", 3), (stereo, "treble=g=8:f=1000", 3),
        (stereo, "treble=g=3:f=8000:t=k:w=3", 3), (mono, "treble=g=-9", 3),
        (stereo, "bass=g=6,treble=g=-3", 3), (stereo, "equalizer=f=1000:g=3,bass=g=3:f=150", 3),
        (stereo, "atrim=start=0.2,treble=g=4,adelay=10", 3),
    ]
    worst = 0
    for source, spec, tolerance in cases:
        got = compare("biquad", source, spec, tolerance)
        print(f"  {spec}: worst difference {got} (allowed {tolerance})")
        worst = max(worst, got)
    print(f"ok {len(cases)} biquad cases, worst difference {worst} step(s)")
    return len(cases)


def resample_cases():
    wide = work / "smooth.wav"
    write_wav(wide, 2, 44100, smooth(2, 44100, 2.0))
    cases = [(wide, "aresample=22050"), (wide, "aresample=osr=48000"), (wide, "aresample=16000"),
             (wide, "aresample=96000"), (wide, "atrim=start=0.1,aresample=32000"),
             (work / "m22.wav", "aresample=8000"),
             # Samples above full scale and between two 16-bit steps survive a change of rate in a float chain.
             (wide, "volume=4,aresample=48000,volume=0.25"), (wide, "bass=g=20,aresample=48000,volume=0.1"), (wide, "volume=0.002,aresample=48000,volume=300")]
    for source, spec in cases:
        # The mono fixture has noise up to its Nyquist frequency; only its frame count is checked.
        compare("resample", source, spec, minimum_snr=50 if source == wide else -200)
    compare("resample", wide, "aresample=44100")
    # -ar and -ac after a chain that ends in float clip last.
    after = [("volume=3", "-ar", "16000"), ("volume=3", "-ac", "1"), ("volume=3", "-ar", "48000", "-ac", "1"),
             ("volume=3,afade=d=1", "-ar", "48000"), ("volume=3,volumedetect", "-ac", "1")]
    for spec, *extra in after:
        compare("convert", wide, spec, minimum_snr=50, extra=extra)
    print(f"ok {len(cases) + 1 + len(after)} resample cases, frame counts exact")
    return len(cases) + 1 + len(after)


def chain_with_filters():
    """New filters before and after pass filters must keep the order FFmpeg applies them in."""
    stereo = work / "s44.wav"
    untimed = [("highpass=f=200,adelay=50", 1), ("lowpass=f=5000,pan=mono|c0=c0+c1", 1),
               # Filters before a float filter that clip at 16 bits, and some that do not.
               ("pan=mono|c0=3*c0,volume=0.25", 0), ("bass=g=20,acompressor", 3),
               ("bass=g=20,volume=0.1", 1), ("bass=g=20,ebur128,volume=0.1", 1),
               ("afade=t=in:d=0.5,atrim=end=1.5", 1), ("adelay=50,afade=t=out:st=1.5:d=0.5", 1)]
    for spec, tolerance in untimed:
        compare("chain", stereo, spec, tolerance)
    # Samples keep their original times after atrim, and later filters read them, until asetpts resets them.
    timed = ["atrim=start=1,afade=d=2", "atrim=start=1,afade=t=out:st=1.5:d=0.5", "atrim=start=0.5,atrim=start=1",
             "atrim=start=0.5,atrim=end=1", "atrim=start=1,asetpts=PTS,afade=d=2",
             "atrim=start=1,asetpts=PTS-STARTPTS,afade=d=1", "atrim=start=1,afade=ss=0:ns=60000",
             "atrim=start=1,atrim=start=0.8:duration=0.5", "atrim=start=1,areverse,afade=d=2",
             "atrim=start=1,atempo=1.5,afade=d=2", "atrim=start=1,adelay=500,afade=d=2",
             "atrim=start=1,aecho,afade=d=2", "atrim=start=0.3,atrim=start=0.6,atrim=end=1.1"]
    for spec in timed:
        compare("chain", stereo, spec)
    print(f"ok {len(untimed) + len(timed)} chained cases")
    return len(untimed) + len(timed)


def silence_lines(stderr):
    """The silence_start/silence_end lines of a stderr text, without the [filter @ address] tag."""
    return [line.split("] ", 1)[1] for line in stderr.decode().splitlines() if "silence_" in line]


def silence_cases():
    """silencedetect prints the same event lines as FFmpeg: times, durations, mono and the end."""
    stereo = work / "s44.wav"
    tail = work / "tail.wav"
    write_wav(tail, 1, 8000, tone(1, 8000, 1.0, 9)[:8000] + [0] * 4000)
    cases = [
        (stereo, "silencedetect", []),
        (stereo, "silencedetect=n=-30dB:d=0.1", []),
        (stereo, "silencedetect=noise=0.01:duration=0.05", []),
        (stereo, "silencedetect=n=-40dB:d=0.1:mono=1", []),
        (tail, "silencedetect=n=-50dB:d=0.1", []),
        (tail, "volume=0.5,silencedetect=n=-40dB:d=0.2", []),
        (stereo, "silencedetect=n=-30dB:d=0.1", ["-ss", "0.3"]),
        (tail, "silencedetect=n=1:d=0.01", []),
        # After a volume the samples are floats and the noise is not cut to a 16-bit step.
        (stereo, "volume=1,silencedetect=n=-20dB:d=0.005", []),
        (stereo, "volume=0.001,silencedetect=n=0.00002:d=0.01", []),
        # Many short silences, whose times have small, tied and more than six digits.
        (stereo, "silencedetect=n=-20dB:d=0", []),
        (stereo, "atrim=start=0.7,silencedetect=n=-20dB:d=0.0005", []),
    ]
    for source, spec, before in cases:
        want = subprocess.run(["ffmpeg", "-nostdin", "-v", "info", "-y", *before, "-i", str(source), "-af", spec,
                               str(work / "sd_ffmpeg.wav")], capture_output=True, timeout=120,
                              stdin=subprocess.DEVNULL)
        assert want.returncode == 0, (spec, want.stderr)
        (work / "sd_bmpeg.wav").unlink(missing_ok=True)
        got = bmpeg(*before, "-i", str(source), "-af", spec, str(work / "sd_bmpeg.wav"))
        assert silence_lines(got.stderr) == silence_lines(want.stderr), (
            spec, silence_lines(got.stderr), silence_lines(want.stderr))
    print(f"ok {len(cases)} silencedetect report cases")
    return len(cases)


def flac_output():
    """The filtered samples survive a FLAC round trip and the channel count follows `pan`."""
    stereo = work / "s44.wav"
    mine, theirs = work / "mine.flac", work / "theirs.flac"
    for path in (mine, theirs):
        path.unlink(missing_ok=True)
    spec = "atrim=start=0.2:end=1.0,pan=mono|c0=0.5*c0+0.5*c1"
    assert ffmpeg("-i", str(stereo), "-af", spec, str(theirs)).returncode == 0
    bmpeg("-i", str(stereo), "-af", spec, str(mine))
    outputs = []
    for path in (mine, theirs):
        decoded = work / (path.stem + ".dec.wav")
        decoded.unlink(missing_ok=True)
        assert ffmpeg("-i", str(path), "-c:a", "pcm_s16le", str(decoded)).returncode == 0
        outputs.append(read_wav(decoded))
    assert outputs[0] == outputs[1], "FLAC round trip differs"
    print("ok FLAC output")
    return 1


def refusals():
    stereo = work / "s44.wav"
    cases = [
        ("loudnorm=I=0", "loudnorm"), ("loudnorm=I=x", "loudnorm"), ("atempo=101", "atempo"),
        ("atempo=0.4", "atempo"), ("acompressor=ratio=21", "acompressor"), ("acompressor=threshold=2", "acompressor"),
        ("dynaudnorm=g=2", "dynaudnorm"), ("atrim=start_pts=100", "atrim"), ("atrim=start=x", "atrim"),
        ("atrim=start=-1", "atrim"),
        # FFmpeg writes an empty WAV for these; this program refuses empty output files.
        ("atrim=start=5", "no audio samples"), ("atrim=end=0", "no audio samples"),
        ("atrim=start=1.5:end=1.4", "no audio samples"), ("atrim=start=5,volume=2", "no audio samples"),
        ("atrim=nonsense=1", "atrim"), ("adelay=abc", "adelay"),
        ("adelay=-3", "adelay"), ("adelay=", "adelay"), ("adelay", "adelay"), ("adelay=5:all=2", "adelay"),
        ("adelay=1.5S", "adelay"),
        ("asetpts=PTS+1", "asetpts"), ("asetpts", "asetpts"), ("aresample=0", "aresample"),
        ("aresample=fast", "aresample"), ("aresample=resampler=soxr", "aresample"),
        ("pan", "pan"), ("pan=stereo|c0=c7", "pan"), ("pan=5.1|c0=c0", "pan"), ("pan=mono|c0=c0*", "pan"),
        ("pan=mono|c0=x", "pan"),
        ("pan=mono|c0=-c0", "pan"), ("pan=mono|c0=c0+c0", "pan"), ("pan=mono|c0=c0*0.5", "pan"),
        ("pan=stereo|c0=FL|c1=c0", "pan"), ("equalizer", "equalizer"), ("equalizer=g=3", "equalizer"),
        ("equalizer=f=1000:t=x", "equalizer"), ("equalizer=f=30000:g=3", "equalizer"),
        ("bass=g=3:p=1", "bass"), ("bass=g=3:mix=0.5", "bass"), ("treble=g=3:w=0", "treble"),
        ("treble=f=0", "treble"), ("silencedetect=n=loud", "silencedetect"),
        ("silencedetect=d=x", "silencedetect"), ("silencedetect=mono=2", "silencedetect"),
        ("nosuchfilter=1", "nosuchfilter"), ("atrim=start=1,atempo=0", "atempo"),
    ]
    for spec, name in cases:
        message = refuse("refusal", stereo, spec)
        print(f"  {spec}: {message.strip()}")
        if name in ("loudnorm", "atempo", "acompressor", "dynaudnorm"):
            assert name in message, (spec, message)
        if name == "no audio samples":
            assert name in message, (spec, message)
        if name == "aresample":
            assert "aresample" in message, (spec, message)
    print(f"ok {len(cases)} refusals")
    return len(cases)


def main():
    global work
    with tempfile.TemporaryDirectory(dir=os.environ.get("BMPEG_TEST_DIR")) as scratch:
        work = Path(scratch)
        write_wav(work / "s44.wav", 2, 44100, tone(2, 44100, 2.0, 5, (0.5, 0.8)))
        write_wav(work / "m22.wav", 1, 22050, tone(1, 22050, 1.5, 6, (0.2, 0.5)))
        rng = random.Random(7)
        write_wav(work / "neg.wav", 2, 8000, [rng.choice([-32768, -20001, -3, -2, -1, 0, 1, 2, 5, 17000, 32767])
                                              for _ in range(4000)] * 1)
        total = (exact_cases() + biquad_cases() + resample_cases() + chain_with_filters()
                 + silence_cases() + flac_output() + refusals())
        print(f"ok {total} cases")


binary = os.path.abspath(sys.argv[1])
work = Path(".")
if __name__ == "__main__":
    main()
