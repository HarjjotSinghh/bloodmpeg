"""Check HE-AAC and HE-AAC v2 decoding and stream copy against FFmpeg.

Usage: python3 tests/he_aac.py out/bmpeg

FFmpeg has no HE-AAC encoder of its own, so this file writes the replication data itself. FFmpeg
encodes noise and tones as AAC-LC at the core rate, and `Replication` and `Stereo` below make up
valid side data for every packet: each kind of time grid, both directions of coding, coupled and
separate pairs, sinusoids, whitening, new headers, and stereo parameters of all resolutions. The
choices are random but seeded. FFmpeg then decodes the result, and bmpeg has to agree within
TOLERANCE steps of 16 bits.

The sound is noise with loud, sudden changes. Never play it.
"""
import array
import copy
import json
import math
import os
import random
import re
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

# The largest difference at 16 bits. FFmpeg works in single precision and bmpeg in double.
TOLERANCE = 2
RATES = [96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000]
SOURCES = Path(__file__).resolve().parent.parent / "aac" / "src"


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


# ---- The codebooks, which are read from the decoder's tables. A wrong one makes FFmpeg misread
# the packet, so the comparison still covers them.

def tables():
    text = (SOURCES / "sbr_tables.blood").read_text() + (SOURCES / "ps_tables.blood").read_text()
    lists = {name: [int(v) for v in re.findall(r"\d+", body)]
             for name, body in re.findall(r"const (\w+): \[u8; \d+\] = \[(.*?)\]", text, re.S)}
    books = {}
    for name, symbols in lists.items():
        if name.endswith("_BITS"):
            continue
        codes, edge = {}, 0
        for symbol, length in zip(symbols, lists[name + "_BITS"]):
            codes[symbol] = format(edge >> (32 - length), f"0{length}b")
            edge += 1 << (32 - length)
        assert edge == 1 << 32, name
        books[name] = codes
    return books


BOOKS = tables()


def bits(value, count):
    assert 0 <= value < 1 << count, (value, count)
    return format(value, f"0{count}b") if count else ""


# ---- The number of bands, from ISO/IEC 14496-3, 4.6.18.3

STARTS = {16000: [-8, -7, -6, -5, -4, -3, -2, -1, 0, 1, 2, 3, 4, 5, 6, 7],
          22050: [-5, -4, -3, -2, -1, 0, 1, 2, 3, 4, 5, 6, 7, 9, 11, 13],
          24000: [-5, -3, -2, -1, 0, 1, 2, 3, 4, 5, 6, 7, 9, 11, 13, 16],
          32000: [-6, -4, -2, -1, 0, 1, 2, 3, 4, 5, 6, 7, 9, 11, 13, 16],
          44100: [-4, -2, -1, 0, 1, 2, 3, 4, 5, 6, 7, 9, 11, 13, 16, 20],
          88200: [-2, -1, 0, 1, 2, 3, 4, 5, 6, 7, 9, 11, 13, 16, 20, 24]}
STARTS[48000] = STARTS[64000] = STARTS[44100]
STARTS[96000] = STARTS[88200]


def nearest(x):
    return math.floor(x + 0.5)


def widths(low, high, count):
    edges = [nearest(low * (high / low) ** (i / count)) for i in range(count + 1)]
    return sorted(b - a for a, b in zip(edges, edges[1:]))


def limited(rate, k0, master, edges, choice):
    """Whether the limiter's bands reach the last replicated band. The standard drops a border close
    to the one before, and where the last patch was dropped too that can be the end of the range."""
    if choice == 0:
        return True
    goal = nearest(2048000 / rate)
    k = len(master) - 1 if goal >= edges[-1] else next(i for i, v in enumerate(master) if v >= goal)
    sizes, source, reached = [], k0, edges[0]
    for _ in range(100):
        i = k
        while i and master[i] > k0 - 1 + source - (master[i] + k0) % 2:
            i -= 1
        size = max(0, master[i] - reached)
        if size:
            sizes.append(size)
            reached = source = master[i]
        else:
            source = edges[0]
        if master[k] - master[i] < 3:
            k = len(master) - 1
        if master[i] == edges[-1]:
            break
    if len(sizes) > 1 and sizes[-1] < 3:
        sizes.pop()
    borders = [edges[0] + sum(sizes[:i]) for i in range(len(sizes) + 1)]
    high = len(edges) - 1
    table = sorted([edges[0], *(edges[2 * i - high % 2] for i in range(1, (high + 1) // 2 + 1)), *borders[1:-1]])
    kept = table[:1]
    for v in table[1:]:
        if v >= kept[-1] * 2 ** (0.49 / {1: 1.2, 2: 2.0, 3: 3.0}[choice]):
            kept.append(v)
        elif v != kept[-1] and v in borders:
            if kept[-1] in borders:
                kept.append(v)
            else:
                kept[-1] = v
    return kept[-1] == edges[-1]


def band_counts(rate, start, stop, xover, scale, alter, noise, limiter=0):
    """High resolution, low resolution and noise bands, or None where the choice is not allowed."""
    reach = 3000 if rate < 32000 else 4000 if rate < 64000 else 5000
    k0 = nearest(reach * 128 / rate) + STARTS[rate][start]
    if stop < 14:
        lowest = nearest(reach * 256 / rate)
        k2 = min(64, lowest + sum(widths(lowest, 64, 13)[:stop]))
    else:
        k2 = min(64, (2 if stop == 14 else 3) * k0)
    if k2 <= k0 or k2 - k0 > (48 if rate <= 32000 else 35 if rate == 44100 else 32):
        return None
    if scale == 0:
        step = alter + 1
        count = 2 * (nearest((k2 - k0) / (2 * step)) if alter else (k2 - k0) // 2)
        if count == 0:
            return None
        master = [step] * count
        rest = k2 - k0 - count * step
        for i in range(-rest):
            master[i] -= 1
        if rest > 0:
            master[-1] += rest
    else:
        per = {1: 12, 2: 10, 3: 8}[scale]
        two = k2 / k0 > 2.2449
        k1 = 2 * k0 if two else k2
        master = widths(k0, k1, 2 * nearest(per * math.log2(k1 / k0) / 2)) if k1 / k0 > 1.1 else [0]
        if two:
            warp = 1.3 if alter else 1.0
            count = 2 * nearest(per * math.log2(k2 / k1) / (2 * warp))
            if count == 0:
                return None
            upper = widths(k1, k2, count)
            if upper[0] < master[-1]:
                change = min(master[-1] - upper[0], (upper[-1] - upper[0]) // 2)
                upper[0] += change
                upper[-1] -= change
                upper.sort()
            master += upper
    if not master or min(master) <= 0 or xover >= len(master):
        return None
    master = [k0 + sum(master[:i]) for i in range(len(master) + 1)]
    edges = master[xover:]
    if edges[0] > 32 or edges[-1] > 64 or edges[-1] - edges[0] < 4 or len(edges) - 1 > 48:
        return None
    high = len(edges) - 1
    floors = max(1, nearest(noise * math.log2(edges[-1] / edges[0])))
    if floors > 5 or not limited(rate, k0, master, edges, limiter):
        return None
    return high, (high + 1) // 2, floors


# ---- Replication data

class Side:
    """What one channel's data builds on from frame to frame."""

    def __init__(self):
        self.late = 0
        self.fine = False
        self.levels = None
        self.floors = None


class Replication:
    """Writes `sbr_extension_data` for one element, frame after frame."""

    def __init__(self, rate, channels, seed, loud=14, tones=True, stereo=None):
        self.rng = random.Random(seed)
        self.rate, self.channels, self.loud, self.with_tones = rate, channels, loud, tones
        self.stereo = stereo
        self.sides = [Side() for _ in range(channels)]
        self.counts = None
        self.coupled = False
        self.frames = 0

    def header(self):
        rng = self.rng
        while True:
            scale, alter, noise = rng.choice([(2, 1, 2), (rng.randrange(4), rng.randrange(2), rng.randrange(4))])
            choice = (rng.randrange(16), rng.randrange(16), rng.choice([0, 0, rng.randrange(8)]), scale, alter, noise)
            limits = rng.randrange(2)
            limiter = rng.randrange(4) if limits else 2
            # Bands above the limiter's last border have no gain. FFmpeg plays them with a gain that
            # some earlier frame left in its memory, and bmpeg leaves them silent.
            counts = band_counts(self.rate, *choice, limiter)
            if counts:
                break
        self.counts = counts
        self.coarse = rng.randrange(2)
        start, stop, xover, scale, alter, noise = choice
        plain = (scale, alter, noise) == (2, 1, 2)
        out = bits(self.coarse, 1) + bits(start, 4) + bits(stop, 4) + bits(xover, 3) + "00"
        out += bits(int(not plain), 1) + bits(limits, 1)
        if not plain:
            out += bits(scale, 2) + bits(alter, 1) + bits(noise, 2)
        if limits:
            out += bits(limiter, 2) + bits(rng.randrange(4), 2) + bits(rng.randrange(2), 1) + bits(rng.randrange(2), 1)
        for side in self.sides:
            side.levels = side.floors = None
        return out

    def grid(self, late):
        """A time grid that starts `late` units in. Returns its bits, the resolutions, the number of
        noise floors, the step size and where the next frame starts."""
        rng = self.rng
        while True:
            kind = rng.choice([0, 0, 1, 2, 3] if late == 0 else [2, 3])
            if kind == 0:
                power = rng.randrange(3)
                fine = rng.randrange(2)
                count = 1 << power
                return "00" + bits(power, 2) + bits(fine, 1), [fine] * count, min(count, 2), self.coarse if count > 1 else 0, 0
            after = 0 if kind == 2 else rng.randrange(4)
            ahead = 0 if kind == 1 else rng.randrange(4)
            behind = 0 if kind == 2 else rng.randrange(4)
            count = ahead + behind + 1
            if count > 5:
                continue
            first = [rng.randrange(4) for _ in range(ahead)]
            last = [rng.randrange(4) for _ in range(behind)]
            if late + sum(2 * v + 2 for v in first) >= 16 + after - sum(2 * v + 2 for v in last):
                continue
            out = bits(kind, 2)
            out += bits(late, 2) if kind != 1 else ""
            out += bits(after, 2) if kind != 2 else ""
            out += bits(ahead, 2) if kind != 1 else ""
            out += bits(behind, 2) if kind != 2 else ""
            out += "".join(bits(v, 2) for v in first + last)
            out += bits(rng.randrange(count + 1), {1: 1, 2: 2, 3: 2}.get(count, 3))
            fine = [rng.randrange(2) for _ in range(count)]
            sent = fine[::-1] if kind == 1 else fine
            return out + "".join(map(str, sent)), fine, min(count, 2), self.coarse, after

    def coded(self, side, fine, coarse, directions, balance):
        """`sbr_envelope`: levels that wander around a moving center."""
        rng = self.rng
        high, low, _ = self.counts
        unit = 2 if balance else 1
        most = 24 // (1 + coarse) if balance else (63 if coarse else 127) // 2
        center = most // 2 if balance else min(most * 2, self.loud * (1 if coarse else 2))
        suffix = ("_BAL" if balance else "") + ("_3" if coarse else "")
        zero = {"": 60, "_BAL": 24, "_3": 31, "_BAL_3": 12}[suffix]
        out = ""
        for e, res in enumerate(fine):
            count = high if res else low
            spread = rng.choice([1, 3, 8])
            goal = [max(0, min(most if balance else 2 * most, center + rng.randint(-spread, spread))) for _ in range(count)]
            if directions[e]:
                was, before = side.fine, side.levels
                odd = high % 2
                for j in range(count):
                    at = j if was == res else (j + odd) // 2 if res else 0 if j == 0 else 2 * j - odd
                    step = max(-zero, min(zero, goal[j] - before[at]))
                    goal[j] = before[at] + step
                    out += BOOKS["SBR_T_ENV" + suffix][step + zero]
            else:
                out += bits(goal[0], 7 - coarse - int(balance))
                for j in range(1, count):
                    out += BOOKS["SBR_F_ENV" + suffix][goal[j] - goal[j - 1] + zero]
            side.levels, side.fine = goal, res
        return out

    def noise(self, side, count, directions, balance):
        rng = self.rng
        most = 12 if balance else 30
        out = ""
        for e in range(count):
            goal = [rng.randint(0, most) for _ in range(self.counts[2])]
            zero = 12 if balance else 31
            tail = "_BAL" if balance else ""
            if directions[e]:
                for value, before in zip(goal, side.floors):
                    out += BOOKS["SBR_T_NOISE" + tail][value - before + zero]
            else:
                out += bits(goal[0], 5)
                for a, b in zip(goal, goal[1:]):
                    out += BOOKS["SBR_F_ENV" + tail + "_3"][b - a + zero]
            side.floors = goal
        return out

    def frame(self):
        rng = self.rng
        fresh = self.frames == 0 or rng.random() < 0.08
        out = "1" + self.header() if fresh else "0"
        self.frames += 1
        high = self.counts[0]
        out += "1" + "0" * (4 * self.channels) if rng.random() < 0.1 else "0"
        coupled = False
        if self.channels == 2:
            coupled = rng.random() < 0.5 and self.sides[0].late == self.sides[1].late
            out += str(int(coupled))
        if coupled != self.coupled:
            for side in self.sides:
                side.levels = side.floors = None
        self.coupled = coupled
        grids = []
        for c, side in enumerate(self.sides):
            if c and coupled:
                grids.append(grids[0])
            else:
                text, *rest = self.grid(side.late)
                out += text
                grids.append(rest)
        turns = []
        for side, (fine, floors, _, _) in zip(self.sides, grids):
            a = [rng.randrange(2) if e or side.levels else 0 for e in range(len(fine))]
            b = [rng.randrange(2) if e or side.floors else 0 for e in range(floors)]
            turns.append((a, b))
            out += "".join(map(str, a + b))
        whiten = lambda: "".join(bits(rng.randrange(4), 2) for _ in range(self.counts[2]))
        level = lambda c, bal=False: self.coded(self.sides[c], grids[c][0], grids[c][2], turns[c][0], bal)
        floor = lambda c, bal=False: self.noise(self.sides[c], grids[c][1], turns[c][1], bal)
        if self.channels == 1:
            out += whiten() + level(0) + floor(0)
        elif coupled:
            out += whiten() + level(0) + floor(0) + level(1, True) + floor(1, True)
        else:
            out += whiten() + whiten() + level(0) + level(1) + floor(0) + floor(1)
        for side, (_, _, _, after) in zip(self.sides, grids):
            side.late = after
        for _ in self.sides:
            if self.with_tones and rng.random() < 0.4:
                out += "1" + "".join(str(int(rng.random() < 0.1)) for _ in range(high))
            else:
                out += "0"
        if self.stereo is None:
            return out + "0"
        body = "10" + self.stereo.frame()
        body += "0" * (-len(body) % 8)
        size = len(body) // 8
        if size > 270:
            return None
        return out + "1" + (bits(size, 4) if size < 15 else "1111" + bits(size - 15, 8)) + body


class Stereo:
    """Writes `ps_data`, frame after frame."""

    def __init__(self, seed, modes=range(6), phases=True):
        self.rng = random.Random(seed)
        self.modes, self.phases = list(modes), phases
        self.frames = 0
        self.last = {}

    def grid(self, name, count, bands, book, zero, low, high):
        """The values of one parameter for all envelopes, each coded in time or in frequency."""
        out = ""
        for e in range(count):
            goal = [self.rng.randint(low, high) for _ in range(bands)]
            before = self.last.get(name)
            time = int(before is not None and self.rng.random() < 0.5)
            past = before if time else [0, *goal]
            out += str(time)
            codes = BOOKS["PS_" + "FT"[time] + book]
            for value, was in zip(goal, past):
                step = value - was
                out += codes[step + zero if zero else step % 8]
            self.last[name] = goal
        return out

    def frame(self):
        rng = self.rng
        header = self.frames == 0 or rng.random() < 0.1
        self.frames += 1
        out = str(int(header))
        if header:
            self.level = rng.choice(self.modes)
            self.like = rng.choice(self.modes)
            self.extended = int(self.phases and rng.random() < 0.7)
            self.last = {}
            out += "1" + bits(self.level, 3) + "1" + bits(self.like, 3) + str(self.extended)
        if rng.random() < 0.5:
            count = rng.choice([1, 2, 4] if header else [0, 1, 2, 4])
            out += "0" + bits({0: 0, 1: 1, 2: 2, 4: 3}[count], 2)
        else:
            count = rng.randint(1, 4)
            ends = sorted(rng.sample(range(32), count))
            out += "1" + bits(count - 1, 2) + "".join(bits(v, 5) for v in ends)
        bands = [10, 20, 34, 10, 20, 34]
        fine = self.level > 2
        out += self.grid("level", count, bands[self.level], "_IID_FINE" if fine else "_IID",
                         30 if fine else 14, -15 if fine else -7, 15 if fine else 7)
        out += self.grid("like", count, bands[self.like], "_ICC", 7, 0, 7)
        if self.extended:
            body = "00" + "1"
            number = [5, 11, 17][self.level % 3]
            for _ in range(count):
                body += self.grid("between", 1, number, "_IPD", 0, 0, 7)
                body += self.grid("overall", 1, number, "_OPD", 0, 0, 7)
            body += "0"
            body += "0" * (-len(body) % 8)
            size = len(body) // 8
            out += (bits(size, 4) if size < 15 else "1111" + bits(size - 15, 8)) + body
        return out


def fill(data, checked=False, rng=None):
    """A fill element with replication data."""
    body = bits(13 + int(checked), 4) + (bits(rng.randrange(1024), 10) if checked else "") + data
    body += "0" * (-len(body) % 8)
    size = len(body) // 8
    assert 0 < size <= 269, size
    return "110" + (bits(size, 4) if size < 15 else "1111" + bits(size - 14, 8)) + body


def fitting(side):
    """The next frame of `side` that fits in one fill element, whose 269 bytes also hold a checksum."""
    for _ in range(1000):
        trial = copy.deepcopy(side)
        data = trial.frame()
        if data is not None and len(data) <= 2130:
            side.__dict__ = trial.__dict__
            return data
        side.rng.random()
        if side.stereo is not None:
            side.stereo.rng.random()
    raise AssertionError("no frame is small enough")


# ---- ADTS

def frames(data):
    """The packets of an ADTS file, as strings of bits."""
    out, at = [], 0
    while at < len(data):
        assert data[at] == 0xFF and data[at + 1] == 0xF1
        size = (data[at + 3] & 3) << 11 | data[at + 4] << 3 | data[at + 5] >> 5
        body = data[at + 7:at + size]
        out.append(bin(int.from_bytes(b"\1" + body, "big"))[3:])
        at += size
    return out


def element(packet):
    """The packet without its end element."""
    end = packet.rindex("1") - 2
    assert packet[end:end + 3] == "111"
    return packet[:end]


def adts(packets, rate, channels):
    out = bytearray()
    for packet in packets:
        packet += "0" * (-len(packet) % 8)
        body = int(packet, 2).to_bytes(len(packet) // 8, "big")
        size = len(body) + 7
        head = 0xFFF << 44 | 0x1 << 40 | 1 << 38 | RATES.index(rate) << 34 | (7 if channels == 8 else channels) << 30 | size << 13 | 0x7FF << 2
        out += head.to_bytes(7, "big") + body
    return bytes(out)


def core(work, rate, channels, count, seed, level=6000):
    """AAC-LC packets, as bits without the end element, of noise and tones."""
    rng = random.Random(seed)
    raw = array.array("h")
    for n in range(1024 * count):
        gate = 1.0 if (n // 3000) % 3 else 0.2
        for c in range(channels):
            v = gate * (rng.gauss(0, level / 3) + level * math.sin(n * (0.05 + 0.03 * c)) + level / 3 * math.sin(n * 0.9))
            raw.append(max(-32768, min(32767, round(v))))
    source, coded = Path(work, "core.s16"), Path(work, "core.aac")
    source.write_bytes(raw.tobytes())
    ffmpeg("-f", "s16le", "-ar", rate, "-ac", channels, "-i", source, "-c:a", "aac", "-b:a", 40000 * channels,
           "-flags", "+bitexact", "-fflags", "+bitexact", coded)
    return [element(p) for p in frames(coded.read_bytes())]


# ---- Comparison

def wav(path):
    """Channels, rate and samples of a 16-bit WAV file."""
    data = Path(path).read_bytes()
    at, form = 12, None
    while True:
        tag, size = data[at:at + 4], struct.unpack_from("<I", data, at + 4)[0]
        if tag == b"fmt ":
            form = struct.unpack_from("<HHI", data, at + 8)
        if tag == b"data":
            return form[1], form[2], array.array("h", data[at + 8:at + 8 + size])
        at += 8 + size + size % 2


worst = {}


def compare(work, source, name, extra=(), tolerance=TOLERANCE, form=None, quiet=False):
    mine, other = Path(work, "mine.wav"), Path(work, "other.wav")
    bmpeg("-i", source, *extra, mine)
    ffmpeg("-i", source, *extra, "-c:a", "pcm_s16le", other)
    a, b = wav(mine), wav(other)
    assert a[:2] == b[:2], (name, a[:2], b[:2])
    if form:
        assert a[:2] == form, (name, a[:2], form)
    assert len(a[2]) == len(b[2]), (name, len(a[2]), len(b[2]))
    gaps = [abs(x - y) for x, y in zip(a[2], b[2])]
    loud = max(map(abs, b[2]))
    top = max(gaps)
    if os.environ.get("BMPEG_MEASURE"):
        first = next((i for i, g in enumerate(gaps) if g > tolerance), None)
        wrong = sum(g > tolerance for g in gaps)
        print(name, "most", top, "loudest", loud, "over", wrong, "first", first, "of", len(gaps), flush=True)
        return
    assert quiet or loud > 1000, (name, "the sound is too quiet to compare", loud)
    assert top <= tolerance, (name, top, gaps.index(top))


def make(work, rate, channels, seed, count=40, checked=False, stereo=None, loud=14):
    """An HE-AAC file with a mono or stereo core of `rate` Hz."""
    side = Replication(2 * rate, channels, seed, loud=loud, stereo=stereo)
    rng = random.Random(seed + 1)
    packets = [p + fill(fitting(side), checked, rng) + "111" for p in core(work, rate, channels, count, seed)]
    path = Path(work, f"he{seed}.aac")
    path.write_bytes(adts(packets, rate, channels))
    return path


def named(packet, kind, tag):
    """The packet's only element with another type and number: 0 is mono, 1 a pair, 3 the LFE."""
    assert packet[:3] in ("000", "001"), packet[:3]
    return bits(kind, 3) + bits(tag, 4) + packet[7:]


def surround(work, rate, seed, count=30):
    """5.1 with replication for each element but the LFE, as encoders write it."""
    parts = [(1, 0, 0), (2, 1, 0), (2, 1, 1), (1, 3, 0)]
    cores = [core(work, rate, channels, count, seed + i) for i, (channels, _, _) in enumerate(parts)]
    sides = [Replication(2 * rate, channels, seed + 10 + i) for i, (channels, _, _) in enumerate(parts[:3])]
    packets = []
    for n in range(count):
        packet = ""
        for i, (_, kind, tag) in enumerate(parts):
            packet += named(cores[i][n], kind, tag)
            if i < 3:
                packet += fill(fitting(sides[i]))
        packets.append(packet + "111")
    path = Path(work, f"he{seed}.aac")
    path.write_bytes(adts(packets, rate, 6))
    return path


def gaps(work, rate, channels, seed, count=40):
    """Every fifth packet carries no replication data, whose high frequencies are then left out."""
    side = Replication(2 * rate, channels, seed)
    packets = []
    for n, p in enumerate(core(work, rate, channels, count, seed)):
        packets.append(p + ("" if n % 5 == 4 else fill(fitting(side))) + "111")
    path = Path(work, f"he{seed}.aac")
    path.write_bytes(adts(packets, rate, channels))
    return path


# ---- MP4

def boxed(source, target, config):
    """An M4A file of the ADTS file, with this AudioSpecificConfig, or FFmpeg's if it is None."""
    ffmpeg("-i", source, "-c", "copy", target)
    if config is None:
        return target
    config += "0" * (-len(config) % 8)
    new = int(config, 2).to_bytes(len(config) // 8, "big")
    data = bytearray(target.read_bytes())
    moov = data.rindex(b"moov")
    assert data.index(b"mdat") < moov, "the new size would move the packets"
    esds = data.index(b"esds", moov)
    # Descriptors 3, 4 and 5 lie in each other, with lengths of four bytes.
    lengths = [data.index(b"\x03\x80\x80\x80", esds) + 4, data.index(b"\x04\x80\x80\x80", esds) + 4,
               data.index(b"\x05\x80\x80\x80", esds) + 4]
    old = data[lengths[2]]
    for at in lengths:
        data[at] += len(new) - old
    for name in (b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stsd", b"mp4a", b"esds"):
        at = data.index(name, moov) - 4
        data[at:at + 4] = struct.pack(">I", struct.unpack_from(">I", data, at)[0] + len(new) - old)
    data[lengths[2] + 1:lengths[2] + 1 + old] = new
    target.write_bytes(data)
    return target


def copy_info(path):
    """The output clock, AAC configuration and exact packet payloads and times."""
    fields = ("stream=codec_name,profile,sample_rate,channels,channel_layout,time_base,start_pts,"
              "duration_ts,extradata_hash:packet=pts,dts,duration,data_hash")
    data = json.loads(command("ffprobe", "-v", "error", "-show_entries", fields,
                              "-show_data_hash", "sha256", "-of", "json", path))
    stream, = data["streams"]
    return stream, data["packets"]


def copy_sound(work, source, name, extra=()):
    """Check both kinds of audio file against FFmpeg, including the clock in the media header."""
    for ext in ("m4a", "mp4"):
        mine, other = Path(work, "mine." + ext), Path(work, "other." + ext)
        args = ["-i", source, "-c:a", "copy", *extra]
        ffmpeg(*args, other)
        bmpeg(*args, mine)
        a, packets = copy_info(mine)
        b, reference = copy_info(other)
        assert a == b, (name, ext, a, b)
        assert len(packets) == len(reference) > 0, (name, ext, len(packets), len(reference))
        for i, (got, want) in enumerate(zip(packets, reference)):
            assert got == want, (name, ext, i, got, want)
        # The decoder must still find the same SBR and stereo information.
        pcm = ["-f", "s16le", "-"]
        assert ffmpeg("-xerror", "-i", mine, *pcm) == ffmpeg("-xerror", "-i", other, *pcm), (name, ext)
    return 2


def matroska(work, source, name, form):
    """Keep the AAC packets, including their original signaling, beside H.264 B pictures."""
    path = Path(work, "film.mkv")
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=64x48:rate=25:duration=0.4", "-i", source,
           "-c:v", "libx264", "-bf", "2", "-pix_fmt", "yuv420p", "-c:a", "copy", path)
    compare(work, path, ("Matroska", name), ["-vn"], form=form)
    return 1


def mp4(work):
    """The ways in which an MP4 file says that it holds HE-AAC, or does not say it."""
    count = 0
    for rate, channels, seed in ((22050, 2, 4000), (24000, 1, 4001)):
        source = make(work, rate, channels, seed, stereo=Stereo(4100) if channels == 1 else None)
        count += matroska(work, source, ("ADTS", channels), (2, 2 * rate))
        count += matroska(work, Path(work, "core.aac"), ("AAC-LC", channels), (channels, rate))
        count += copy_sound(work, source, ("ADTS", channels))
        count += copy_sound(work, source, ("tagged ADTS", channels), ["-metadata", "title=HE-AAC"])
        low, high = bits(RATES.index(rate), 4), bits(RATES.index(2 * rate), 4)
        lc = bits(2, 5) + low + bits(channels, 4) + "000"
        note = bits(0x2B7, 11) + bits(5, 5)
        ways = {
            "silent": (None, 2 * rate, 2),
            "type 5": (bits(5, 5) + low + bits(channels, 4) + high + bits(2, 5) + "000", 2 * rate, 2),
            "type 29": (bits(29, 5) + low + bits(channels, 4) + high + bits(2, 5) + "000", 2 * rate, 2),
            "a rate in full": (bits(5, 5) + low + bits(channels, 4) + "1111" + bits(2 * rate, 24) + bits(2, 5) + "000", 2 * rate, 2),
            "note": (lc + note + "1" + high, 2 * rate, 2),
            "note without parametric stereo": (lc + note + "1" + high + bits(0x548, 11) + "0", 2 * rate, channels),
            "note that there is none": (lc + note + "0", rate, channels),
            "half the output rate": (bits(5, 5) + low + bits(channels, 4) + low + bits(2, 5) + "000", rate, 2),
        }
        for name, (config, out, heard) in ways.items():
            path = boxed(source, Path(work, "he.m4a"), config)
            if name in ("silent", "note", "a rate in full", "type 5" if channels == 2 else "type 29"):
                count += matroska(work, path, (name, channels), (heard, out))
            if name == "note":
                mp4_source = Path(work, "he.mp4")
                mp4_source.write_bytes(path.read_bytes())
                count += copy_sound(work, mp4_source, (name, channels))
            elif name in ("silent", "type 5", "type 29"):
                count += copy_sound(work, path, (name, channels))
            compare(work, path, f"MP4, {channels} channels, {name}", form=(heard, out))
            count += 1
        path = boxed(source, Path(work, "he.m4a"), ways["type 5"][0])
        compare(work, path, "MP4, cut", ["-ss", "0.3", "-t", "0.7"], form=(2, 2 * rate))
        count += 1
        # A different core type and an output rate that is no multiple.
        low_delay = boxed(source, Path(work, "he.m4a"), bits(5, 5) + low + bits(channels, 4) + high + bits(23, 5) + "000")
        bmpeg("-i", low_delay, Path(work, "no.wav"), reject="audio is not AAC-LC")
        odd = boxed(source, Path(work, "he.m4a"), bits(5, 5) + low + bits(channels, 4) + bits(RATES.index(32000), 4) + bits(2, 5) + "000")
        bmpeg("-i", odd, Path(work, "no.wav"), reject="for an output rate of 32000")
        count += 2
    return count


def damaged(work):
    """Broken side data either plays or is refused, but never ends the program in another way."""
    source = bytearray(make(work, 22050, 1, 5000, stereo=Stereo(5001)).read_bytes())
    rng = random.Random(5002)
    for n in range(40):
        data = bytearray(source)
        for _ in range(1 + n % 8):
            at = rng.randrange(len(data))
            data[at] ^= 1 << rng.randrange(8)
        path, out = Path(work, "bad.aac"), Path(work, "bad.wav")
        path.write_bytes(data)
        out.unlink(missing_ok=True)
        result = subprocess.run([binary, "-i", str(path), str(out)], capture_output=True, timeout=120)
        text = result.stderr.decode()
        assert result.returncode in (0, 1) and out.exists() == (result.returncode == 0), (n, result)
        assert "AAC" in text or "audio input" in text or "ADTS" in text or result.returncode == 0, (n, text)
    return 40


def main():
    count = 0
    with tempfile.TemporaryDirectory() as work:
        for i, rate in enumerate((24000, 22050, 16000, 8000, 12000, 11025, 32000, 44100, 48000)):
            for channels in (1, 2):
                seed = 100 * i + channels
                source = make(work, rate, channels, seed, checked=i % 2 == 1)
                compare(work, source, f"{rate} Hz, {channels} channels", form=(2, 2 * rate))
                count += 1
        for i in range(6):
            rate = (22050, 24000, 16000)[i % 3]
            source = make(work, rate, 1, 2000 + i, checked=i % 2 == 0, stereo=Stereo(3000 + i, [i], i > 2))
            compare(work, source, f"parametric stereo, mode {i}", form=(2, 2 * rate))
            count += 1
        for i in range(8):
            source = make(work, 22050, 1, 2100 + i, stereo=Stereo(3100 + i))
            compare(work, source, f"parametric stereo, mixed {i}", form=(2, 44100))
            count += 1
        for rate, seed in ((22050, 2200), (24000, 2201)):
            compare(work, surround(work, rate, seed), f"5.1 at {rate} Hz", form=(6, 2 * rate))
            count += 1
        count += matroska(work, surround(work, 24000, 2201), "5.1", (6, 48000))
        count += copy_sound(work, surround(work, 24000, 2201), "ADTS 5.1")
        count += copy_sound(work, make(work, 48000, 2, 802), "ADTS 96 kHz")
        source = gaps(work, 22050, 2, 2300)
        compare(work, source, "packets without replication", form=(2, 44100))
        compare(work, source, "cut", ["-ss", "0.31", "-t", "0.6"], form=(2, 44100))
        count += 2 + mp4(work) + damaged(work)
    print(f"ok {count} cases")


if __name__ == "__main__":
    binary = str(Path(sys.argv[1]).resolve())
    main()
