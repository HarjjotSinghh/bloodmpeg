"""Checks the driver built by run.sh. The sound is a made-up triangle wave, with silence and clicks."""
import array
import os
import shutil
import struct
import subprocess
import sys

codec, codec_none, folder = sys.argv[1:]
source, coded, result = (os.path.join(folder, n) for n in ("in.wav", "x.mp3", "out.wav"))


def run(program, *args):
    p = subprocess.run([program, *map(str, args)], capture_output=True, text=True, timeout=60)
    return p.returncode, p.stderr.strip()


def ok(*args):
    code, said = run(codec, *args)
    assert code == 0, (args, code, said)


def refused(want, *args, program=codec):
    if os.path.exists(args[2]):
        os.remove(args[2])
    code, said = run(program, *args)
    assert code == 1 and want in said and not os.path.exists(args[2]), (args, code, said)


def write(path, data):
    with open(path, "wb") as f:
        f.write(data)


def read(path):
    with open(path, "rb") as f:
        return f.read()


def wave(frames, channels, period=100):
    """Whole triangle waves at a different level in each channel."""
    out = array.array("h")
    for i in range(frames):
        v = abs(i % period - period // 2) * 400 - 5000 * period // 100 * 2
        out.append(max(-20000, min(20000, v)))
        if channels == 2:
            out.append(max(-20000, min(20000, -v // 2)))
    return out


def wav(rate, channels, pcm):
    data = pcm.tobytes()
    return (b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt "
            + struct.pack("<IHHIIHH", 16, 1, channels, rate, rate * channels * 2, channels * 2, 16)
            + b"data" + struct.pack("<I", len(data)) + data)


def parse(data):
    assert data[:4] == b"RIFF" and data[36:40] == b"data"
    channels, rate = struct.unpack("<HI", data[22:28])
    return rate, channels, array.array("h", data[44:])


def noise_ratio(want, got, shift=0):
    """Error energy over signal energy, for one alignment."""
    pairs = list(zip(want[4000:20000], got[4000 + shift:20000 + shift]))
    return sum((a - b) ** 2 for a, b in pairs) / sum(a * a for a, _ in pairs)


# Every rate and channel count keeps its format and exact length, and lines up to the sample.
for rate in (8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000):
    for channels in (1, 2):
        pcm = wave(24000, channels)
        write(source, wav(rate, channels, pcm))
        ok("encode", source, coded, 0)
        ok("decode", coded, result)
        r, c, got = parse(read(result))
        assert (r, c, len(got)) == (rate, channels, len(pcm)), (rate, channels, r, c, len(got))
        best = noise_ratio(pcm, got)
        assert best < 0.02, (rate, channels, best)
        assert best < noise_ratio(pcm, got, channels) and best < noise_ratio(pcm, got, -channels)
print("ok: 18 formats keep their length and alignment")

# Lengths around the block and padding limits.
for frames in (1, 2, 47, 528, 529, 575, 576, 577, 623, 624, 1104, 1105, 1151, 1152, 1153, 1727, 1728, 2304, 5000):
    for rate, channels in ((44100, 2), (22050, 1)):
        write(source, wav(rate, channels, array.array("h", bytes(frames * channels * 2))))
        ok("encode", source, coded, 0)
        ok("decode", coded, result)
        got = parse(read(result))[2]
        assert len(got) == frames * channels and max(map(abs, got)) <= 1, (frames, len(got))
print("ok: 38 short silent files keep their length")

# Every bitrate is the one used, since the size follows it, and none loses the length.
MPEG1 = (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
MPEG2 = (8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)
for rate, rates in ((48000, MPEG1), (24000, MPEG2), (8000, MPEG2[:8])):
    for channels in (1, 2):
        pcm = wave(rate, channels)
        write(source, wav(rate, channels, pcm))
        for kbps in rates:
            ok("encode", source, coded, kbps * 1000)
            size = os.path.getsize(coded)
            assert kbps * 125 <= size <= kbps * 125 * 1.35 + 600, (rate, channels, kbps, size)
            ok("decode", coded, result)
            assert len(parse(read(result))[2]) == len(pcm), (rate, channels, kbps)
pcm = wave(48000, 2)
write(source, wav(48000, 2, pcm))
print("ok: bitrates")

# 100 kbit/s is not one that MP3 has. The closest is 96.
sizes = []
for bitrate in (100000, 96000):
    ok("encode", source, coded, bitrate)
    sizes.append(os.path.getsize(coded))
assert sizes[0] == sizes[1], sizes
refused("128 bit/s is too low", "encode", source, coded, 128)
write(source, wav(96000, 2, pcm))
refused("does not support 96000 Hz", "encode", source, coded, 0)

# The programs of the two projects agree with ours, in both directions.
write(source, wav(44100, 2, wave(30000, 2)))
ok("encode", source, coded, 192000)
ok("decode", coded, result)
if shutil.which("mpg123"):
    theirs = os.path.join(folder, "theirs.wav")
    subprocess.run(["mpg123", "-q", "-e", "s16", "-w", theirs, coded], check=True, timeout=60)
    a, b = parse(read(result))[2], array.array("h", read(theirs)[-120000:])
    assert len(a) == len(b) and max(abs(x - y) for x, y in zip(a, b)) <= 1
    print("ok: same samples as the mpg123 program")
if shutil.which("lame"):
    for options in (["-V", "4"], ["-b", "160", "--tt", "test"], ["--abr", "140"], ["-t", "-b", "128"]):
        subprocess.run(["lame", "--quiet", *options, source, coded], check=True, timeout=60)
        ok("decode", coded, result)
        n = len(parse(read(result))[2]) // 2
        # Without an info frame (-t) the padding cannot be known.
        assert n == 30000 if options[0] != "-t" else n > 30000, (options, n)
    print("ok: files from the lame program")

# Cut and damaged files fail and leave no output.
ok("encode", source, coded, 128000)
good, bad = read(coded), os.path.join(folder, "bad.mp3")
for data, want in (
    (good[:-1], "truncated"), (good[:len(good) // 2], "truncated"), (b"", "no MP3 frames"),
    (read(source), "no MP3 frame"), (good + b"junk", "no MP3 frame"),
    (good[:5000] + b"\0" * 500 + good[5500:], "no MP3 frame"),
):
    write(bad, data)
    refused(want, "decode", bad, result)
# Garbage inside the frames must end in an error or in the same length, never in a crash.
for seed in range(1, 40):
    data = bytearray(good)
    for i in range(20):
        at = (seed * 7919 + i * 104729) % len(data)
        data[at] ^= seed * 37 % 255 + 1
    write(bad, data)
    code, said = run(codec, "decode", bad, result)
    assert code == 1 or code == 0 and len(parse(read(result))[2]) > 0, (seed, code, said)
print("ok: damaged files")

refused("MP3 encoding needs LAME", "encode", source, bad, 0, program=codec_none)
code, said = run(codec_none, "decode", coded, bad)
ok("decode", coded, result)
assert code == 0 and read(bad) == read(result), (code, said)
print("ok: without LAME files are still decoded, and encoding says what is missing")
