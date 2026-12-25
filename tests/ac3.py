"""Check AC-3 and E-AC-3 decoding, and the mix to two channels and one, against FFmpeg.

Usage: python3 tests/ac3.py out/bmpeg

FFmpeg encodes the fixtures and decodes them with its float decoder. bmpeg must agree within
TOLERANCE steps of 16 bits, in the samples it writes as floats and in those it writes as 16 bits.
The fixtures are tones, clicks and seeded noise. Never play them.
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
MEASURE = bool(os.environ.get("BMPEG_MEASURE"))
LAYOUTS = {"mono": 1, "stereo": 2, "2.1": 3, "3.0": 3, "3.0(back)": 3, "3.1": 4, "4.0": 4, "quad(side)": 4,
           "4.1": 5, "5.0(side)": 5, "5.1(side)": 6}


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


def compare(label, source, tmp, *args):
    """Decodes with both, as floats and as 16 bits, and returns the number of comparisons."""
    for codec, kind, scale in (("pcm_f32le", "f", 32768.0), ("pcm_s16le", "h", 1)):
        ours, theirs = tmp / "ours.wav", tmp / "theirs.wav"
        # Without dither of its own, so that the 16-bit samples are the rounded floats.
        ffmpeg("-i", source, *args, "-c:a", codec, theirs)
        bmpeg("-i", source, *args, "-c:a", codec, ours)
        (mine, a), (other, b) = wav_parts(ours), wav_parts(theirs)
        x, y = array.array(kind, a), array.array(kind, b)
        worst = max((abs(p - q) for p, q in zip(x, y)), default=0) * scale
        loud = max(map(abs, y), default=0) * scale
        if MEASURE:
            print(f"{label} {codec}: {mine} {other} samples {len(x)} {len(y)} worst {worst:.3f} of {loud:.0f}")
            continue
        assert mine[:2] == other[:2] and (not mine[2] or not other[2] or mine[2] == other[2]), (label, mine, other)
        assert len(x) == len(y), (label, len(x), len(y))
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


def encode(tmp, name, codec, layout, rate, seconds, seed, *args):
    plain = tmp / "plain.wav"
    source(plain, LAYOUTS[layout], rate, seconds, seed)
    out = tmp / name
    # `pan` gives the channels their speakers without mixing them.
    speakers = "|".join(f"c{i}=c{i}" for i in range(LAYOUTS[layout]))
    ffmpeg("-i", plain, "-af", f"pan={layout}|{speakers}", "-c:a", codec, *args, out)
    return out


def decoding(tmp):
    count = 0
    for i, layout in enumerate(LAYOUTS):
        for codec in ("ac3", "eac3"):
            rate = (48000, 44100, 32000)[i % 3]
            made = encode(tmp, f"l{i}.{codec}", codec, layout, rate, 0.7, i)
            count += compare(f"{codec} {layout} {rate}", made, tmp)
            if LAYOUTS[layout] > 2:
                count += compare(f"{codec} {layout} -ac 2", made, tmp, "-ac", "2")
            if LAYOUTS[layout] > 1:
                count += compare(f"{codec} {layout} -ac 1", made, tmp, "-ac", "1")
    for i, (codec, layout, rate, args) in enumerate([
            ("ac3", "stereo", 48000, ["-b:a", "96k"]),
            ("ac3", "stereo", 44100, ["-b:a", "640k"]),
            ("ac3", "5.1(side)", 48000, ["-b:a", "224k"]),
            ("ac3", "5.1(side)", 48000, ["-b:a", "640k"]),
            ("ac3", "5.1(side)", 48000, ["-channel_coupling", "0"]),
            ("ac3", "5.1(side)", 48000, ["-b:a", "320k", "-cpl_start_band", "3"]),
            ("ac3", "stereo", 48000, ["-stereo_rematrixing", "0"]),
            ("ac3", "stereo", 48000, ["-dialnorm", "-10"]),
            ("ac3", "mono", 32000, ["-b:a", "32k"]),
            ("ac3_fixed", "5.1(side)", 48000, []),
            ("eac3", "stereo", 48000, ["-b:a", "64k"]),
            ("eac3", "5.1(side)", 48000, ["-b:a", "192k"]),
            ("eac3", "5.1(side)", 48000, ["-b:a", "1024k"]),
            ("eac3", "mono", 44100, ["-b:a", "40k"])]):
        suffix = "eac3" if codec == "eac3" else "ac3"
        made = encode(tmp, f"s{i}.{suffix}", codec, layout, rate, 0.7, 100 + i, *args)
        count += compare(f"{codec} {layout} {rate} {' '.join(args)}", made, tmp)
    return count


def levels(tmp):
    """The mix follows the levels that the stream names."""
    count = 0
    for i, args in enumerate([
            ["-center_mixlev", "0.707", "-surround_mixlev", "0.707"],
            ["-center_mixlev", "0.500", "-surround_mixlev", "0.000"],
            ["-dmix_mode", "loro", "-ltrt_cmixlev", "1.0", "-ltrt_surmixlev", "0.5",
             "-loro_cmixlev", "0.841", "-loro_surmixlev", "0.595"]]):
        for codec in ("ac3", "eac3"):
            if codec == "eac3" and i < 2:
                continue
            made = encode(tmp, f"m{i}.{codec}", codec, "5.1(side)", 48000, 0.5, 200 + i, *args)
            for channels in "2", "1":
                count += compare(f"{codec} levels {i} -ac {channels}", made, tmp, "-ac", channels)
    return count


def containers(tmp):
    count = 0
    for codec in ("ac3", "eac3"):
        raw = encode(tmp, f"c.{codec}", codec, "5.1(side)", 48000, 0.8, 300)
        for suffix in ("mp4", "m4a", "mov"):
            made = tmp / f"c.{suffix}"
            ffmpeg("-i", tmp / "plain.wav", "-c:a", codec, *(["-f", "mp4"] if suffix == "m4a" else []), made)
            count += compare(f"{codec} in {suffix}", made, tmp)
            count += compare(f"{codec} in {suffix} -ac 2", made, tmp, "-ac", "2")
        # A new video track keeps the sound, which goes to AAC.
        film = tmp / "film.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=64x64:r=25:d=0.8", "-i", tmp / "plain.wav", "-c:v", "libx264",
               "-c:a", codec, film)
        bmpeg("-i", film, "-c:v", "h264", "-c:a", "aac", tmp / "film_out.mp4")
        loud = [array.array("h", command("ffmpeg", "-v", "error", "-i", f, "-map", "0:a", "-ac", "1", "-f", "s16le", "-"))
                for f in (film, tmp / "film_out.mp4")]
        power = [math.sqrt(sum(v * v for v in x[4800:33600]) / 28800) for x in loud]
        assert 0.9 < power[1] / power[0] < 1.1, (codec, power)
        count += 1
        # Cuts, FLAC and AAC take the same road as a WAV file.
        bmpeg("-i", raw, tmp / "whole.wav")
        bmpeg("-i", raw, "-ss", "0.1", "-t", "0.3", tmp / "cut.wav")
        whole, cut = wav_parts(tmp / "whole.wav")[1], wav_parts(tmp / "cut.wav")[1]
        assert cut == whole[4800 * 12:19200 * 12]
        for suffix in ("m4a", "flac"):
            bmpeg("-i", raw, tmp / f"o.{suffix}")
            got = array.array("h", command("ffmpeg", "-v", "error", "-i", tmp / f"o.{suffix}", "-f", "s16le", "-"))
            want = array.array("h", whole)
            assert abs(len(got) - len(want)) <= 1024 * 6 * 2, (suffix, len(got), len(want))
        count += 3
    # Copied packets stay as they are.
    raw = encode(tmp, "p.ac3", "ac3", "stereo", 48000, 0.5, 301)
    for suffix in ("m4a", "mp4"):
        bmpeg("-i", raw, "-c:a", "copy", tmp / f"p.{suffix}")
        assert command("ffmpeg", "-v", "error", "-i", tmp / f"p.{suffix}", "-c", "copy", "-f", "ac3", "-") == raw.read_bytes()
        count += 1
    return count


def refusals(tmp):
    made = encode(tmp, "r.ac3", "ac3", "stereo", 48000, 0.5, 400)
    good = made.read_bytes()
    size = 768  # 192 kbit/s at 48 kHz
    assert good[size:size + 2] == b"\x0b\x77"
    bad, out = tmp / "bad.ac3", tmp / "bad.wav"
    cases = [(b"", "AC-3"), (b"\0" * 5000, "AC-3"), (good[:-7], "not whole"), (good[:3], "AC-3"),
             (good[:size] + b"xx" + good[size:], "AC-3"),
             (good[:size + 100] + bytes([good[size + 100] ^ 1]) + good[size + 101:], "AC-3")]
    other = encode(tmp, "r2.ac3", "ac3", "mono", 48000, 0.2, 401).read_bytes()
    cases.append((good + other, "change"))
    for data, reason in cases:
        bad.write_bytes(data)
        bmpeg("-i", bad, out, reject=reason)
    # Random damage always ends in an error, because every frame has a checksum.
    rng = random.Random(1)
    for i in range(40):
        changed = bytearray(good)
        changed[rng.randrange(len(good))] ^= 1 << rng.randrange(8)
        bad.write_bytes(changed)
        bmpeg("-i", bad, out, reject="AC-3")
    return len(cases) + 41


class Frame:
    """Writes E-AC-3 frames by hand, because FFmpeg's encoder never uses the spectral extension. No line gets
    any bits, so the decoder fills all of them with its noise, as loud as the random exponents say."""

    def __init__(self, rng, mode, low, blocks):
        self.rng, self.mode, self.low, self.blocks = rng, mode, low, blocks
        self.full = (2, 1, 2, 3, 3, 4, 4, 5)[mode]
        self.bits = []

    def put(self, value, count):
        self.bits += [value >> i & 1 for i in reversed(range(count))]
        return value

    def flag(self, chance=0.5):
        return self.put(int(self.rng.random() < chance), 1)

    def pick(self, count):
        return self.put(self.rng.randrange(1 << count), count)

    def joins(self, first, last, kept):
        """New bands or the last ones, and the number of bands. FFmpeg does not go back to the usual bands when
        the first block did not need any, so bands that were not named since then (None) are always sent."""
        if self.flag(1 if None in kept[first + 1:last] else 0.5):
            for i in range(first + 1, last):
                kept[i] = self.flag()
        return 1 + sum(not kept[i] for i in range(first + 1, last))

    def exponents(self, start, end, strategy, coupling):
        level = self.put(self.rng.randint(2, 3), 4) * 2 if coupling else self.put(self.rng.randint(3, 7), 4)
        at = start if coupling else 1
        while at < end:
            group = 0
            for _ in range(3):
                step = self.rng.choice([s for s in range(-2, 3) if 3 <= level + s <= 8])
                level += step
                group = group * 5 + step + 2
            self.put(group, 7)
            at += 3 << strategy - 1
        if not coupling:
            self.pick(2)

    def write(self, empty=False, enhanced=False, first=False):
        """The `first` frame starts with a block that only one channel splits. When FFmpeg meets the first such
        block later, it moves the overlap of the centre to the right and forgets the others for that block."""
        rng, full, blocks = self.rng, self.full, self.blocks
        size = 4096
        self.put(0x0B77, 16)
        self.put(0, 5)
        self.put(size // 2 - 1, 11)
        self.put(0, 2)
        self.put({1: 0, 2: 1, 3: 2, 6: 3}[blocks], 2)
        self.put(self.mode, 3)
        self.put(self.low, 1)
        self.put(16, 5)
        self.put(31, 5)
        self.put(0, 3)  # no range control, mix levels or facts about the stream
        if blocks != 6:
            self.put(0, 1)
        self.put(0, 1)
        if blocks == 6:
            self.put(0b10, 2)
        self.put(0, 3)
        splits, noises = self.flag(1 if first else 0.5), self.flag()
        self.put(0, 4)
        notches = self.flag(0.7)
        coupling, renewed = [], []
        for i in range(blocks):
            renewed.append(self.mode > 1 and (i == 0 or self.flag(0.3)))
            coupling.append((self.put(1, 1) if enhanced else self.flag()) if renewed[i] else coupling[-1] if coupling else 0)
        # What each block does with the extension: 0 keeps it, 1 stops it, 2 sets it anew.
        plans = [2 if empty else rng.choice([1, 2, 2, 2])] + [rng.choice([0, 0, 1, 2]) for _ in range(blocks - 1)]
        strategies = []
        for i in range(blocks):
            fresh = i == 0 or plans[i] or renewed[i]
            row = [rng.randint(1, 3) if fresh else rng.randint(0, 3) for _ in range(full + 1)]
            for c in range(0 if coupling[i] else 1, full + 1):
                self.put(row[c], 2)
            strategies.append(row)
        lows = [int(i == 0 or rng.random() < 0.5) for i in range(blocks)]
        if self.low:
            for low in lows:
                self.put(low, 1)
        if blocks == 6 or self.put(1, 1):
            self.put(0, 5 * full)
        self.put(0, 10)
        if notches:
            for _ in range(full):
                if self.flag(0.7):
                    self.pick(5)
        if blocks > 1:
            self.put(0, 1)
        state = {"high": 0, "extended": [0] * full, "bare": [1] * full, "coupled": [0] * full, "unset": [1] * full,
                 "leaks": 1, "joins": [None] * 17, "coupling joins": [None] * 18}
        for i in range(blocks):
            for c in range(full * splits):
                self.flag(0.2 if i or not first else c == 0)
            for _ in range(full * noises):
                self.flag(0.8)
            self.put(0, 1)
            if i:
                self.put(int(plans[i] > 0), 1)
            if plans[i]:
                self.extension(i, plans[i] == 2, state, empty)
            self.shares(state)
            if renewed[i]:
                self.couple(i, coupling[i], state, enhanced)
            if coupling[i]:
                self.factors(state)
            if self.mode == 2 and (i == 0 or self.flag()):
                start = state["coupling"][0] if coupling[i] else 999
                bands = 4 - (1 + (start == 37) if start <= 61 else int(state["high"] and state["high"] <= 61))
                self.pick(bands)
            ends = []
            for c in range(full):
                if coupling[i] and state["coupled"][c]:
                    ends.append(state["coupling"][0])
                elif state["extended"][c]:
                    ends.append(state["high"])
                else:
                    ends.append(73 + 3 * self.put(rng.randint(0, 60), 6) if strategies[i][c + 1] else 0)
            if coupling[i] and strategies[i][0]:
                self.exponents(*state["coupling"], strategies[i][0], True)
            for c in range(full):
                if strategies[i][c + 1]:
                    self.exponents(0, ends[c], strategies[i][c + 1], False)
            if self.low and lows[i]:
                self.exponents(0, 7, 1, False)
                del self.bits[-2:]
            self.put(0, 1)
            if coupling[i] and (state["leaks"] or self.flag()):
                self.pick(6)
                state["leaks"] = 0
        assert len(self.bits) <= 8 * size - 18, len(self.bits)
        self.bits += [0] * (8 * size - 16 - len(self.bits))
        data = bytes(int("".join(map(str, self.bits[i:i + 8])), 2) for i in range(0, len(self.bits), 8))
        return data + struct.pack(">H", frame_check(data[2:]))

    def extension(self, index, on, state, empty):
        if not self.put(int(on), 1):
            state["high"], state["extended"] = 0, [0] * self.full
            return
        state["extended"] = [1] if self.mode == 1 else [self.flag(0.8) for _ in range(self.full)]
        while True:
            source, first, last = self.rng.randrange(4), self.rng.randrange(8), self.rng.randrange(8)
            begin, end = (s if s <= 7 else 2 * s - 7 for s in (first + 2, last + 5))
            if source < begin and (begin < end) != empty:
                break
        self.put(source, 2)
        self.put(first, 3)
        self.put(last, 3)
        state["high"] = 25 + 12 * begin
        if index == 0:
            state["joins"] = [0] * 8 + [1, 0] * 4 + [1]
        state["bands"] = self.joins(begin, end, state["joins"])

    def shares(self, state):
        for c in range(self.full):
            if not state["extended"][c]:
                state["bare"][c] = 1
            elif state["bare"][c] or self.flag(0.4):
                state["bare"][c] = 0
                self.pick(5)
                self.put(self.rng.randrange(2), 2)
                for _ in range(state["bands"]):
                    self.put(self.rng.randrange(1, 6), 4)
                    self.pick(2)

    def couple(self, index, on, state, enhanced):
        if not on:
            state["coupled"], state["unset"], state["leaks"] = [0] * self.full, [1] * self.full, 1
            return
        self.put(int(enhanced), 1)
        state["coupled"] = [1, 1] if self.mode == 2 else [self.flag(0.8) for _ in range(self.full)]
        state["turning"] = self.flag() if self.mode == 2 else 0
        last = (state["high"] - 37) // 12 if state["high"] else self.rng.randint(3, 17)
        first = self.put(self.rng.randrange(min(last, 16)), 4)
        if not state["high"]:
            self.put(last - 3, 4)
        state["coupling"] = 37 + 12 * first, 37 + 12 * last
        if index == 0:
            state["coupling joins"] = [0] * 8 + [1, 0, 1, 1, 0, 1, 1, 1, 1, 1]
        state["coupling bands"] = self.joins(first, last, state["coupling joins"])

    def factors(self, state):
        fresh = False
        for c in range(self.full):
            if not state["coupled"][c]:
                state["unset"][c] = 1
            elif state["unset"][c] or self.flag(0.5):
                state["unset"][c], fresh = 0, True
                self.put(0, 2)
                for _ in range(state["coupling bands"]):
                    self.put(self.rng.randrange(4), 4)
                    self.pick(4)
        if self.mode == 2 and fresh and state["turning"]:
            self.pick(state["coupling bands"])


def frame_check(data):
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = (crc << 1 ^ (0x8005 if crc & 0x8000 else 0)) & 0xFFFF
    return crc


def extension(tmp):
    """The spectral extension of E-AC-3, with and without coupling, sums and notches."""
    count = 0
    for seed, (mode, low, blocks) in enumerate([(1, 0, 6), (2, 0, 6), (7, 1, 6), (1, 0, 1), (2, 0, 2), (3, 0, 3),
                                                (2, 0, 6), (7, 0, 6), (2, 1, 6), (6, 1, 6)]):
        rng = random.Random(500 + seed)
        made = tmp / f"x{seed}.eac3"
        made.write_bytes(b"".join(Frame(rng, mode, low, blocks).write(first=i == 0) for i in range(8)))
        count += compare(f"extension {seed}", made, tmp)
    for args, reason in ({"empty": True}, "extension is empty"), ({"enhanced": True}, "enhanced coupling"):
        bad = tmp / "bad.eac3"
        bad.write_bytes(Frame(random.Random(1), 2, 0, 6).write(**args))
        bmpeg("-i", bad, tmp / "bad.wav", reject=reason)
        count += 1
    return count


binary = os.path.abspath(sys.argv[1])
with tempfile.TemporaryDirectory() as directory:
    total = 0
    for part in (decoding, levels, containers, extension, refusals):
        count = part(Path(directory))
        print(f"{part.__name__}: {count}")
        total += count
    print(f"ok {total} cases")
