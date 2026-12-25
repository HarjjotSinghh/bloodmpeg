"""Makes H.264 streams with field pictures (PAFF), which x264 cannot write.

x264 encodes small pictures, once at half the height for the fields and once at the full height for
the frames. A macroblock of a CAVLC field picture has the same syntax as one of a frame picture, so
the slice data can be copied behind new slice headers that call the pictures fields. The pictures that
come out are not pretty, as vectors and coefficients now mean something else, but the streams are valid
and use every kind of macroblock. The new headers choose the order counts, references, weights and
marks freely.
"""
import copy
import random
import struct
import subprocess

P, B, I = 0, 1, 2


class Bits:
    def __init__(self, data=b""):
        self.s = "".join(f"{b:08b}" for b in data)
        self.at = 0

    def u(self, n):
        v = int(self.s[self.at:self.at + n] or "0", 2)
        self.at += n
        return v

    def ue(self):
        n = self.s.index("1", self.at) - self.at
        self.at += n
        return self.u(n + 1) - 1

    def se(self):
        v = self.ue()
        return (v + 1) // 2 if v % 2 else -(v // 2)

    def put(self, n, v):
        if n:
            self.s += f"{v:0{n}b}"

    def put_ue(self, v):
        b = f"{v + 1:b}"
        self.s += "0" * (len(b) - 1) + b

    def put_se(self, v):
        self.put_ue(2 * v - 1 if v > 0 else -2 * v)

    def data(self):
        s = self.s + "0" * (-len(self.s) % 8)
        return bytes(int(s[i:i + 8], 2) for i in range(0, len(s), 8))


def unescape(nal):
    return nal.replace(b"\0\0\3", b"\0\0")


def escape(raw):
    out = bytearray()
    zeros = 0
    for b in raw:
        if zeros >= 2 and b <= 3:
            out.append(3)
            zeros = 0
        out.append(b)
        zeros = zeros + 1 if b == 0 else 0
    return bytes(out)


def nals(stream):
    for part in stream.split(b"\0\0\1")[1:]:
        yield part.rstrip(b"\0")


def nal(kind, idc, bits):
    return b"\0\0\0\1" + bytes([idc << 5 | kind]) + escape(bits.data())


def stop(bits):
    bits.put(1, 1)
    return bits


def x264(width, height, frames, options, pix="yuv420p", source="mandelbrot"):
    """An Annex B stream of `frames` pictures."""
    noise = f",noise=alls=12:allf=t,format={pix}"
    command = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"{source}=size={width}x{height}:rate=25{noise}",
               "-frames:v", str(frames), "-c:v", "libx264", "-x264-params", options, "-f", "h264", "-"]
    return subprocess.run(command, check=True, capture_output=True).stdout


class Source:
    """The coded pictures of an x264 stream, sorted by type."""

    def __init__(self, stream):
        self.pools = {P: [], B: [], I: []}
        self.next = {P: 0, B: 0, I: 0}
        self.pps = self.sps = None
        for one in nals(stream):
            kind, idc = one[0] & 31, one[0] >> 5
            bits = Bits(unescape(one[1:]))
            if kind == 7:
                self.read_sps(bits)
            elif kind == 8:
                self.read_pps(bits)
            elif kind in (1, 5):
                self.read_slice(bits, kind, idc)

    def read_sps(self, b):
        s = {"profile": b.u(8), "flags": b.u(8), "level": b.u(8)}
        b.ue()
        assert s["profile"] in (66, 77, 100), "only 8-bit 4:2:0 sources"
        if s["profile"] == 100:
            assert [b.ue(), b.ue(), b.ue(), b.u(1), b.u(1)] == [1, 0, 0, 0, 0]
        s["frame_bits"] = b.ue() + 4
        assert b.ue() == 0, "order type 0"
        s["poc_bits"] = b.ue() + 4
        s["refs"] = b.ue()
        b.u(1)
        s["cols"], s["rows"] = b.ue() + 1, b.ue() + 1
        s["frame_only"] = b.u(1)
        s["mbaff"] = 0 if s["frame_only"] else b.u(1)
        assert b.u(1) == 1, "direct_8x8_inference"
        self.sps = s

    def read_pps(self, b):
        b.ue(), b.ue()
        p = {"cabac": b.u(1), "order": b.u(1), "groups": b.ue(), "n0": b.ue() + 1, "n1": b.ue() + 1}
        p["weighted"], p["bipred"] = b.u(1), b.u(2)
        p["qp"], p["qs"], p["offset"] = b.se(), b.se(), b.se()
        p["deblock"], p["constrained"], p["redundant"] = b.u(1), b.u(1), b.u(1)
        p["eight"] = 0
        if "1" in b.s[b.at:b.s.rindex("1")]:
            p["eight"] = b.u(1)
            assert b.u(1) == 0
            assert b.se() == p["offset"]
        self.pps = p

    def read_slice(self, b, kind, idc):
        s, p = self.sps, self.pps
        h = {"first": b.ue(), "type": b.ue() % 5}
        b.ue(), b.u(s["frame_bits"])
        if not s["frame_only"]:
            assert b.u(1) == 0
        if kind == 5:
            b.ue()
        b.u(s["poc_bits"])
        if p["order"]:
            b.se()
        t = h["type"]
        if t == B:
            b.u(1)
        h["n"] = [p["n0"] if t != I else 0, p["n1"] if t == B else 0]
        if t != I:
            if b.u(1):
                h["n"][0] = b.ue() + 1
                if t == B:
                    h["n"][1] = b.ue() + 1
            for _ in range(2 if t == B else 1):
                if b.u(1):
                    while b.ue() != 3:
                        b.ue()
        if t == P and p["weighted"]:
            b.ue(), b.ue()
            for _ in range(h["n"][0]):
                for parts in (1, 2):
                    if b.u(1):
                        for _ in range(2 * parts):
                            b.se()
        assert not (t == B and p["bipred"] == 1)
        if idc:
            if kind == 5:
                b.u(2)
            elif b.u(1):
                while (op := b.ue()) != 0:
                    b.ue()
                    if op == 3:
                        b.ue()
        h["cabac_init"] = b.ue() if p["cabac"] and t != I else None
        h["qp"] = b.se()
        h["deblock"] = [b.ue()] if p["deblock"] else [0]
        if p["deblock"] and h["deblock"][0] != 1:
            h["deblock"] += [b.se(), b.se()]
        if p["cabac"]:
            b.at = -(-b.at // 8) * 8
        h["data"] = b.s[b.at:b.s.rindex("1") + 1]
        pool = self.pools[t]
        if h["first"] == 0:
            pool.append([])
        pool[-1].append(h)

    def take(self, kind, room):
        """The next picture of a type that needs no more references than `room` in each list."""
        pool = self.pools[kind]
        for _ in pool:
            picture = pool[self.next[kind] % len(pool)]
            self.next[kind] += 1
            if all(n <= r for s in picture for n, r in zip(s["n"], room)):
                return picture
        raise ValueError(f"no picture of type {kind} for {room} references")


class Held:
    """A reference frame of the decoder: which fields are short-term and long-term references."""

    def __init__(self, number):
        self.number, self.short, self.long, self.index = number, 0, 0, None


class Maker:
    """Writes a stream. `fields` and `frames` are sources for the two kinds of pictures."""

    def __init__(self, fields, frames=None, refs=4, seed=1, poc_type=0, weights=0, bipred=0, order_flip=False, reorder=0.0, turn=16):
        self.fields, self.frames = fields, frames
        self.rng = random.Random(seed)
        self.refs, self.poc_type, self.weights, self.bipred = refs, poc_type, weights, bipred
        self.flip, self.reorder = order_flip, reorder
        # Frame numbers wrap here. A reference must not stay that long.
        self.turn = turn
        self.out = bytearray()
        self.held = []
        self.number = 0
        self.last_ref = False
        self.idr = 0
        # Every coded frame as (display key, IDR, start, end), for `mp4`.
        self.units, self.epoch = [], 0
        # Where the second field starts, by the start of its frame.
        self.middle = {}
        self.long_ready = False
        self.headers()

    # Parameter sets.

    def headers(self):
        s = self.fields.sps
        b = Bits()
        b.put(8, 100), b.put(8, 0), b.put(8, 40)
        for v in (0, 1, 0, 0):
            b.put_ue(v)
        b.put(2, 0)
        b.put_ue(self.turn.bit_length() - 5)
        b.put_ue(self.poc_type)
        if self.poc_type == 0:
            b.put_ue(4)
        elif self.poc_type == 1:
            b.put(1, 0), b.put_se(-3), b.put_se(1), b.put_ue(2), b.put_se(2), b.put_se(4)
        b.put_ue(self.refs)
        b.put(1, 0)
        b.put_ue(s["cols"] - 1), b.put_ue(s["rows"] - 1)
        mbaff = self.frames.sps["mbaff"] if self.frames else 0
        b.put(1, 0), b.put(1, mbaff), b.put(1, 1)
        b.put(1, 0), b.put(1, 1)
        # Of the usability information only the reordering limits, so that players know the delay.
        b.put(8, 1), b.put(1, 1), b.put_ue(2), b.put_ue(1), b.put_ue(11), b.put_ue(11)
        b.put_ue(min(2, self.refs)), b.put_ue(self.refs)
        self.out += nal(7, 3, stop(b))
        for i, source in enumerate([self.fields, self.frames]):
            if source:
                self.out += nal(8, 3, stop(self.pps(i, source.pps)))

    def pps(self, i, p):
        b = Bits()
        b.put_ue(i), b.put_ue(0)
        b.put(1, p["cabac"]), b.put(1, 1), b.put_ue(0), b.put_ue(0), b.put_ue(0)
        b.put(1, self.weights), b.put(2, self.bipred)
        b.put_se(p["qp"]), b.put_se(0), b.put_se(p["offset"])
        b.put(1, 1), b.put(1, p["constrained"]), b.put(1, 0)
        if p["eight"]:
            b.put(1, 1), b.put(1, 0), b.put_se(p["offset"])
        return b

    # The decoded picture buffer.

    def room(self, field):
        """How many entries the reference lists of the next picture have."""
        if field:
            return sum(bin(h.short).count("1") + bin(h.long).count("1") for h in self.held)
        return sum(h.short == 3 or h.long == 3 for h in self.held)

    def slide(self, mine):
        others = [h for h in self.held if h is not mine]
        if len(others) >= self.refs:
            short = [h for h in others if h.short]
            oldest = min(short, key=lambda h: h.number if h.number <= self.number else h.number - self.turn)
            oldest.short = 0
            self.sweep()

    def sweep(self):
        self.held = [h for h in self.held if h.short or h.long]

    def numbers(self, parity):
        """Picture numbers of the short-term and the long-term references, for a frame or a field."""
        short, long = [], []
        for h in self.held:
            wrap = h.number if h.number <= self.number else h.number - self.turn
            if parity == 3:
                if h.short == 3:
                    short.append(wrap)
                if h.long == 3:
                    long.append(h.index)
                continue
            for bit in (1, 2):
                same = 1 if bit == parity else 0
                if h.short & bit:
                    short.append(2 * wrap + same)
                if h.long & bit:
                    long.append(2 * h.index + same)
        return short, long

    # Pictures.

    def pair(self, first, second, at, ref=True, marks=(None, None), idr=False):
        """Two fields with order counts near `at`."""
        parities = (2, 1) if self.flip else (1, 2)
        start = self.begin(ref, idr)
        mine = Held(self.number)
        for i, (kind, parity) in enumerate(zip((first, second), parities)):
            if i:
                self.middle[start] = len(self.out)
            self.picture(self.fields, kind, parity, (2 * at + i,), ref, mine, marks[i], idr and i == 0)
        self.end(ref, idr, at, start)

    def single(self, kind, at, bottom=False, ref=True, idr=False):
        """One field whose partner is missing."""
        start = self.begin(ref, idr)
        self.picture(self.fields, kind, 2 if bottom else 1, (2 * at + bottom,), ref, Held(self.number), None, idr)
        self.end(ref, idr, at, start)

    def frame(self, kind, at, ref=True, marks=None, idr=False):
        start = self.begin(ref, idr)
        counts = (2 * at + 1, 2 * at) if self.flip else (2 * at, 2 * at + 1)
        self.picture(self.frames, kind, 3, counts, ref, Held(self.number), marks, idr)
        self.end(ref, idr, at, start)

    def begin(self, ref, idr):
        if idr:
            self.held, self.number, self.long_ready = [], 0, False
            self.idr += 1
            self.epoch += 1
        elif self.last_ref:
            self.number = (self.number + 1) % self.turn
        return len(self.out)

    def end(self, ref, idr, at, start):
        self.last_ref = ref
        self.units.append(((self.epoch, at), idr, start, len(self.out)))

    def picture(self, source, kind, parity, counts, ref, mine, marks, idr):
        if callable(marks):
            marks = marks(self, parity)
        room = self.room(parity != 3)
        slices = source.take(kind, (room, room))
        plan = self.plan(slices, kind, parity, room)
        for s in slices:
            b = Bits()
            self.header(b, source, s, plan, kind, parity, counts, ref, marks, idr)
            if source.pps["cabac"]:
                b.s += "1" * (-len(b.s) % 8)
            b.s += s["data"]
            self.out += nal(5 if idr else 1, 2 if ref else 0, b)
        if ref:
            self.mark(mine, parity, marks, idr)

    def plan(self, slices, kind, parity, room):
        """Choices that all slices of a picture share, so that the co-located ones agree."""
        plan = {"spatial": self.rng.randrange(2), "n": [], "moves": [], "tables": []}
        for list_ in range({I: 0, P: 1, B: 2}[kind]):
            n = slices[0]["n"][list_]
            same = all(s["n"][list_] == n for s in slices)
            # Three or more references have one code for the index, whatever their number.
            if n > 2 and same:
                n = min(room, 32)
            plan["n"].append(n)
            moves = []
            if self.rng.random() < self.reorder:
                short, long = self.numbers(parity)
                current = 2 * self.number + 1 if parity != 3 else self.number
                limit = self.turn * (2 if parity != 3 else 1)
                for _ in range(self.rng.randint(1, min(n, 4))):
                    if long and (not short or self.rng.random() < 0.3):
                        moves.append((2, self.rng.choice(long)))
                        continue
                    want = self.rng.choice(short)
                    delta = (want - current) % limit
                    current = want
                    moves.append((1, delta - 1) if 0 < delta <= limit // 2 else (0, (-delta) % limit - 1 if delta else limit - 1))
            plan["moves"].append(moves)
            table = []
            for _ in range(n):
                table.append([self.weight(1), self.weight(2)])
            plan["tables"].append(table)
        plan["denom"] = (self.rng.randrange(7), self.rng.randrange(7))
        return plan

    def weight(self, parts):
        if self.rng.random() < 0.4:
            return None
        return [(self.rng.randint(-20, 60), self.rng.randint(-30, 30)) for _ in range(parts)]

    def header(self, b, source, s, plan, kind, parity, counts, ref, marks, idr):
        b.put_ue(s["first"]), b.put_ue(kind), b.put_ue(1 if source is self.frames else 0)
        b.put(self.turn.bit_length() - 1, self.number)
        b.put(1, parity != 3)
        if parity != 3:
            b.put(1, parity == 2)
        if idr:
            b.put_ue(self.idr % 2)
        if self.poc_type == 0:
            b.put(8, counts[0] % 256)
            if parity == 3:
                b.put_se(counts[1] - counts[0])
        elif self.poc_type == 1:
            b.put_se(self.rng.randrange(2))
            if parity == 3:
                b.put_se(self.rng.randrange(2))
        if kind == B:
            b.put(1, plan["spatial"])
        if kind != I:
            b.put(1, 1)
            for n in plan["n"]:
                b.put_ue(n - 1)
            for moves in plan["moves"]:
                b.put(1, bool(moves))
                for op, v in moves:
                    b.put_ue(op), b.put_ue(v)
                if moves:
                    b.put_ue(3)
        if kind == P and self.weights or kind == B and self.bipred == 1:
            self.tables(b, plan)
        if ref:
            if idr:
                b.put(2, 0)
            else:
                b.put(1, marks is not None)
                if marks is not None:
                    for op in marks:
                        for v in op:
                            b.put_ue(v)
                    b.put_ue(0)
        if source.pps["cabac"] and kind != I:
            b.put_ue(s["cabac_init"])
        b.put_se(s["qp"])
        b.put_ue(s["deblock"][0])
        for v in s["deblock"][1:]:
            b.put_se(v)

    def tables(self, b, plan):
        for d in plan["denom"]:
            b.put_ue(d)
        for table in plan["tables"]:
            for luma, chroma in table:
                for d, w in ((plan["denom"][0], luma), (plan["denom"][1], chroma)):
                    b.put(1, w is not None)
                    for scale, offset in w or []:
                        b.put_se(scale), b.put_se(offset)

    def mark(self, mine, parity, marks, idr):
        """Follows the marking process, to know what the next picture may refer to."""
        self.long_now = False
        if not idr and marks is not None:
            for op in marks:
                self.apply(op, parity, mine)
        elif not idr and not (mine.short or mine.long):
            self.slide(mine)
        if mine not in self.held:
            self.held.append(mine)
        if not self.long_now:
            mine.short |= parity
        self.sweep()

    def find(self, kind, number, parity):
        """The frame and the fields of it that a picture number names."""
        for h in self.held:
            wrap = h.number if h.number <= self.number else h.number - self.turn
            value = wrap if kind == "short" else h.index
            if value is None:
                continue
            if parity == 3 and value == number:
                return h, 3
            if parity != 3 and value == number // 2 and getattr(h, kind):
                return h, parity if number % 2 else 3 - parity
        raise ValueError(f"no {kind} reference {number}")

    def apply(self, op, parity, mine):
        current = self.number if parity == 3 else 2 * self.number + 1
        if op[0] == 1:
            h, bits = self.find("short", current - op[1] - 1, parity)
            h.short &= ~bits
        elif op[0] == 2:
            h, bits = self.find("long", op[1], parity)
            h.long &= ~bits
        elif op[0] == 3:
            h, bits = self.find("short", current - op[1] - 1, parity)
            for other in self.held:
                if other is not h and other.index == op[2]:
                    other.long, other.index = 0, None
            h.short &= ~bits
            h.long |= bits
            h.index = op[2]
        elif op[0] == 4:
            for h in self.held:
                if h.index is not None and h.index >= op[1]:
                    h.long, h.index = 0, None
        elif op[0] == 5:
            self.held = []
            mine.short = mine.number = self.number = 0
        elif op[0] == 6:
            for other in self.held:
                if other is not mine and other.index == op[1]:
                    other.long, other.index = 0, None
            mine.long |= parity
            mine.index = op[1]
            self.long_now = True
        self.sweep()


def some_marks(current=0.0):
    """Marking commands for `Maker`, drawn when the picture is written: they drop short-term and
    long-term references and turn short-term ones into long-term ones. `current` is how often the
    picture itself becomes a long-term reference."""
    def draw(maker, parity):
        rng = maker.rng
        ops = []
        trial = copy.deepcopy((maker.held, maker.number))
        first = not any(h.number == maker.number and h.short | h.long for h in maker.held[-1:]) or parity == 3
        now = maker.number if parity == 3 else 2 * maker.number + 1
        if not maker.long_ready:
            ops.append((4, 2))
            maker.long_ready = True
        old = [h for h in maker.held if h.number != maker.number and h.index is None and h.short == 3]

        def names(h):
            wrap = h.number if h.number <= maker.number else h.number - maker.turn
            return [wrap] if parity == 3 else [2 * wrap + 1, 2 * wrap]

        full = first and len(maker.held) >= maker.refs
        if len(old) > 1 and (full or rng.random() < 0.3):
            gone = old.pop(rng.randrange(len(old)))
            ops += [(1, now - n - 1) for n in names(gone)]
            full = False
        if len(old) > 1 and rng.random() < 0.6:
            kept = old.pop(rng.randrange(len(old)))
            index = rng.randrange(2)
            ops += [(3, now - n - 1, index) for n in names(kept)]
        elif len(old) > 1 and parity != 3 and rng.random() < 0.3:
            ops.append((1, now - rng.choice(names(old[0])) - 1))
        maker.held, maker.number, saved = trial[0], trial[1], (maker.held, maker.number)
        try:
            for op in ops:
                maker.apply(op, parity, None)
            fits = not first or len(maker.held) < maker.refs
        except ValueError:
            fits = False
        maker.held, maker.number = saved
        # Without room the sliding window has to do the work.
        return ops if fits else None
    return draw


def box(name, *parts):
    body = b"".join(parts)
    return struct.pack(">I", len(body) + 8) + name + body


def full_box(name, version, flags, *parts):
    return box(name, bytes([version]) + flags.to_bytes(3, "big"), *parts)


def table(name, rows, version=0):
    return full_box(name, version, 0, struct.pack(">I", len(rows)), *rows)


def mp4(maker, width, height, step=1000, scale=25000, apart=False):
    """The stream in an MP4 file as a camera writes it: both fields of a frame in one sample. With
    `apart` each field is a sample of its own, half a frame after the one before."""
    out = bytes(maker.out)
    sets = [one for one in nals(out[:maker.units[0][2]])]
    sps = [one for one in sets if one[0] & 31 == 7]
    pps = [one for one in sets if one[0] & 31 == 8]
    ranks = {key: i for i, key in enumerate(sorted(key for key, _, _, _ in maker.units))}
    assert len(ranks) == len(maker.units), "two pictures are shown at the same time"
    delay = max(i - ranks[unit[0]] for i, unit in enumerate(maker.units))
    # Every sample as (where it starts and ends, IDR, how long it takes, how much later it is shown).
    parts = []
    for i, (key, idr, start, end) in enumerate(maker.units):
        later = (ranks[key] - i + delay) * step
        middle = maker.middle.get(start) if apart else None
        if middle is None:
            parts.append((start, end, idr, step, later))
        else:
            parts += [(start, middle, idr, step // 2, later), (middle, end, False, step - step // 2, later)]
    samples = [b"".join(struct.pack(">I", len(one)) + one for one in nals(out[p[0]:p[1]])) for p in parts]
    count = len(samples)
    matrix = struct.pack(">9I", 0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000)
    config = bytes([1, *sps[0][1:4], 0xFF, 0xE0 | len(sps)])
    config += b"".join(struct.pack(">H", len(one)) + one for one in sps) + bytes([len(pps)])
    config += b"".join(struct.pack(">H", len(one)) + one for one in pps) + bytes([0xFD, 0xF8, 0xF8, 0])
    entry = box(b"avc1", bytes(6), struct.pack(">H", 1), bytes(16), struct.pack(">HH", width, height),
                struct.pack(">II", 0x480000, 0x480000), bytes(4), struct.pack(">H", 1), bytes(32),
                struct.pack(">Hh", 24, -1), box(b"avcC", config))
    begin = 32
    stbl = box(b"stbl", table(b"stsd", [entry]), table(b"stts", [struct.pack(">II", 1, p[3]) for p in parts]),
               table(b"ctts", [struct.pack(">II", 1, p[4]) for p in parts]),
               table(b"stss", [struct.pack(">I", i + 1) for i, p in enumerate(parts) if p[2]]),
               table(b"stsc", [struct.pack(">III", 1, count, 1)]),
               full_box(b"stsz", 0, 0, struct.pack(">II", 0, count), *[struct.pack(">I", len(s)) for s in samples]),
               table(b"stco", [struct.pack(">I", begin + 8)]))
    span = len(maker.units) * step
    minf = box(b"minf", full_box(b"vmhd", 0, 1, bytes(8)),
               box(b"dinf", table(b"dref", [full_box(b"url ", 0, 1)])), stbl)
    mdia = box(b"mdia", full_box(b"mdhd", 0, 0, struct.pack(">IIIIHH", 0, 0, scale, span, 0x55C4, 0)),
               full_box(b"hdlr", 0, 0, bytes(4), b"vide", bytes(12), b"Video\0"), minf)
    tkhd = full_box(b"tkhd", 0, 3, struct.pack(">IIIII", 0, 0, 1, 0, span), bytes(16), matrix,
                    struct.pack(">II", width << 16, height << 16))
    edts = box(b"edts", table(b"elst", [struct.pack(">IiHH", span, delay * step, 1, 0)]))
    mvhd = full_box(b"mvhd", 0, 0, struct.pack(">IIIIIH", 0, 0, scale, span, 0x10000, 0x100), bytes(10), matrix,
                    bytes(24), struct.pack(">I", 2))
    head = box(b"ftyp", b"isom", struct.pack(">I", 512), b"isomiso2avc1mp41")
    assert len(head) == begin
    return head + box(b"mdat", *samples) + box(b"moov", mvhd, box(b"trak", tkhd, edts, mdia))
