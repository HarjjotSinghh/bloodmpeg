"""Rewrites the headers of H.264 streams made by libx264, for features that x264 does not use.

`h264_streams.py` uses it. x264 never keeps long-term references, never counts pictures with order
type 1 and never leaves frame numbers out. The slice data stays as x264 wrote it, so a stream with
other references decodes to other pictures, but to the same ones in every decoder that follows the
standard. Handles what x264 writes for progressive 4:2:0 frames without scaling matrices.
"""
import struct


class Bits:
    """Reads bits from a NAL unit without emulation prevention."""

    def __init__(self, data):
        self.data, self.pos = data, 0

    def u(self, count):
        value = 0
        for _ in range(count):
            value = value << 1 | (self.data[self.pos >> 3] >> (7 - (self.pos & 7))) & 1
            self.pos += 1
        return value

    def ue(self):
        zeros = 0
        while not self.u(1):
            zeros += 1
        return (1 << zeros) - 1 + self.u(zeros)

    def se(self):
        value = self.ue()
        return (value + 1) // 2 if value & 1 else -(value // 2)

    def rest(self):
        """The bits up to the stop bit, as a string."""
        text = "".join(f"{byte:08b}" for byte in self.data)
        return text[self.pos:text.rindex("1")]


class Pen:
    def __init__(self):
        self.bits = []

    def u(self, count, value):
        if count:
            self.bits.append(f"{value:0{count}b}")

    def ue(self, value):
        text = f"{value + 1:b}"
        self.bits.append("0" * (len(text) - 1) + text)

    def se(self, value):
        self.ue(2 * value - 1 if value > 0 else -2 * value)

    def close(self):
        """The bytes with a stop bit."""
        text = "".join(self.bits) + "1"
        text += "0" * (-len(text) % 8)
        return int(text, 2).to_bytes(len(text) // 8, "big")


def unescape(nal):
    return nal.replace(b"\0\0\3", b"\0\0")


def escape(data):
    out, zeros = bytearray(), 0
    for byte in data:
        if zeros >= 2 and byte <= 3:
            out.append(3)
            zeros = 0
        out.append(byte)
        zeros = zeros + 1 if byte == 0 else 0
    return bytes(out)


class Sps:
    def __init__(self, nal):
        b = Bits(unescape(nal))
        self.head = b.u(32)
        self.id = b.ue()
        self.high = self.head >> 16 & 255 in (100, 244)
        if self.high:
            assert (b.ue(), b.ue(), b.ue()) == (1, 0, 0), "only 8-bit 4:2:0"
            self.bypass = b.u(1)
            assert b.u(1) == 0, "scaling matrices are not handled"
        self.frame_bits = b.ue() + 4
        self.poc_type = b.ue()
        self.poc_bits = b.ue() + 4 if self.poc_type == 0 else 0
        self.refs, self.gaps = b.ue(), b.u(1)
        self.tail = b.rest()
        # Order type 1: offsets for pictures that are not references, for the bottom field, and
        # for each reference picture of the cycle.
        self.poc_non_ref, self.poc_bottom, self.poc_cycle = 0, 0, []

    def nal(self):
        p = Pen()
        p.u(32, self.head)
        p.ue(self.id)
        if self.high:
            p.ue(1), p.ue(0), p.ue(0), p.u(1, self.bypass), p.u(1, 0)
        p.ue(self.frame_bits - 4)
        p.ue(self.poc_type)
        if self.poc_type == 0:
            p.ue(self.poc_bits - 4)
        elif self.poc_type == 1:
            p.u(1, 0)
            p.se(self.poc_non_ref), p.se(self.poc_bottom), p.ue(len(self.poc_cycle))
            for step in self.poc_cycle:
                p.se(step)
        p.ue(self.refs), p.u(1, self.gaps)
        p.bits.append(self.tail)
        return escape(p.close())


class Pps:
    def __init__(self, nal):
        b = Bits(unescape(nal))
        b.u(8), b.ue(), b.ue()
        self.cabac, self.order = b.u(1), b.u(1)
        assert b.ue() == 0, "slice groups"
        self.refs = [b.ue() + 1, b.ue() + 1]
        self.weighted, self.bipred = b.u(1), b.u(2)
        b.se(), b.se(), b.se()
        self.deblock = b.u(1)
        b.u(1)
        assert b.u(1) == 0, "redundant pictures"


class Slice:
    """A slice header in fields that can be changed, and the slice data."""

    def __init__(self, nal, sps, pps):
        self.sps, self.pps = sps, pps
        data = unescape(nal)
        b = Bits(data)
        b.u(1)
        self.ref_idc, self.type = b.u(2), b.u(5)
        self.idr = self.type == 5
        self.first, self.kind, self.pps_id = b.ue(), b.ue(), b.ue()
        self.p, self.b = self.kind % 5 == 0, self.kind % 5 == 1
        self.frame_num = b.u(sps.frame_bits)
        self.idr_id = b.ue() if self.idr else 0
        self.lsb = b.u(sps.poc_bits) if sps.poc_type == 0 else 0
        self.delta = [b.se(), 0] if sps.poc_type == 0 and pps.order else [0, 0]
        self.spatial = b.u(1) if self.b else 0
        # The number of references in use, and the changes to each list as (command, value).
        self.refs = list(pps.refs)
        self.mods = [[], []]
        lists = 2 if self.b else 1 if self.p else 0
        if lists and b.u(1):
            for n in range(lists):
                self.refs[n] = b.ue() + 1
        for n in range(lists):
            if b.u(1):
                while (op := b.ue()) != 3:
                    self.mods[n].append((op, b.ue()))
        self.weights = self.read_weights(b, lists) if pps.weighted and self.p or pps.bipred == 1 and self.b else None
        # Marking: None for the sliding window, or commands as tuples. (0, 1) is (no output, long-term) for IDR.
        self.marks, self.idr_marks = None, (0, 0)
        if self.ref_idc:
            if self.idr:
                self.idr_marks = b.u(1), b.u(1)
            elif b.u(1):
                self.marks = []
                while op := b.ue():
                    self.marks.append((op, *[b.ue() for _ in range({1: 1, 2: 1, 3: 2, 4: 1, 5: 0, 6: 1}[op])]))
        self.init = b.ue() if pps.cabac and lists else None
        self.qp = b.se()
        self.filter = None
        if pps.deblock:
            self.filter = b.ue(), 0, 0
            if self.filter[0] != 1:
                self.filter = self.filter[0], b.se(), b.se()
        if pps.cabac:
            self.data = data[(b.pos + 7) // 8:]
        else:
            self.data = b.rest()

    def read_weights(self, b, lists):
        """The weight table as bits. Its length depends on the reference counts, which must stay."""
        from_ = b.pos
        b.ue(), b.ue()
        for n in range(lists):
            for _ in range(self.refs[n]):
                for values in (2, 4):
                    if b.u(1):
                        for _ in range(values):
                            b.se()
        text = "".join(f"{byte:08b}" for byte in b.data[from_ // 8:b.pos // 8 + 1])
        return text[from_ % 8:from_ % 8 + b.pos - from_]

    def nal(self):
        p, sps, pps = Pen(), self.sps, self.pps
        p.u(1, 0), p.u(2, self.ref_idc), p.u(5, self.type)
        p.ue(self.first), p.ue(self.kind), p.ue(self.pps_id)
        p.u(sps.frame_bits, self.frame_num % (1 << sps.frame_bits))
        if self.idr:
            p.ue(self.idr_id)
        if sps.poc_type == 0:
            p.u(sps.poc_bits, self.lsb % (1 << sps.poc_bits))
            if pps.order:
                p.se(self.delta[0])
        elif sps.poc_type == 1:
            p.se(self.delta[0])
            if pps.order:
                p.se(self.delta[1])
        lists = 2 if self.b else 1 if self.p else 0
        if self.b:
            p.u(1, self.spatial)
        if lists:
            p.u(1, 1)
            for n in range(lists):
                p.ue(self.refs[n] - 1)
        for n in range(lists):
            p.u(1, 1 if self.mods[n] else 0)
            if self.mods[n]:
                for op, value in self.mods[n]:
                    p.ue(op), p.ue(value)
                p.ue(3)
        if self.weights is not None:
            p.bits.append(self.weights)
        if self.ref_idc:
            if self.idr:
                p.u(1, self.idr_marks[0]), p.u(1, self.idr_marks[1])
            else:
                p.u(1, 0 if self.marks is None else 1)
                if self.marks is not None:
                    for mark in self.marks:
                        for value in mark:
                            p.ue(value)
                    p.ue(0)
        if self.init is not None:
            p.ue(self.init)
        p.se(self.qp)
        if self.filter:
            p.ue(self.filter[0])
            if self.filter[0] != 1:
                p.se(self.filter[1]), p.se(self.filter[2])
        if not pps.cabac:
            p.bits.append(self.data)
            return escape(p.close())
        text = "".join(p.bits)
        text += "1" * (-len(text) % 8)
        return escape(int(text, 2).to_bytes(len(text) // 8, "big") + self.data)


def boxes(data, start, end):
    """The boxes in a part of an MP4 file: (type, start, end) with the header included."""
    while start < end:
        size, kind = struct.unpack_from(">I4s", data, start)
        yield kind, start, start + size
        start += size


CONTAINERS = (b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stsd", b"avc1")
SKIP = {b"stsd": 16, b"avc1": 86}


def find(data, name, start=0, end=None):
    for kind, a, b in boxes(data, start, len(data) if end is None else end):
        if kind == name:
            return a, b
        if kind in CONTAINERS:
            found = find(data, name, a + SKIP.get(kind, 8), b)
            if found:
                return found
    return None


def replace(data, start, end, changes):
    """The boxes from `start` to `end` with the bodies in `changes` put in and all sizes right."""
    out = b""
    for kind, a, b in boxes(data, start, end):
        if kind in changes:
            body = changes[kind]
        elif kind in CONTAINERS:
            skip = SKIP.get(kind, 8)
            body = data[a + 8:a + skip] + replace(data, a + skip, b, changes)
        else:
            body = data[a + 8:b]
        out += struct.pack(">I4s", len(body) + 8, kind) + body
    return out


class Movie:
    """An MP4 file with one H.264 track and `moov` after `mdat`, as FFmpeg writes it. Timing stays as
    it is when pictures are changed."""

    def __init__(self, path):
        self.data = data = path.read_bytes()
        a, b = find(data, b"avcC")
        record = data[a + 8:b]
        size = struct.unpack_from(">H", record, 6)[0]
        self.sps = Sps(record[8:8 + size])
        self.pps_nal = record[11 + size:11 + size + struct.unpack_from(">H", record, 9 + size)[0]]
        self.pps = Pps(self.pps_nal)
        self.record = record[:4]

        def table(name, skip):
            a, b = find(data, name)
            return struct.unpack(f">{(b - a - skip) // 4}I", data[a + skip:b])

        sizes = table(b"stsz", 20)
        chunks = table(b"stco", 16)
        runs = table(b"stsc", 16)
        self.samples, self.per_chunk, n = [], [], 0
        for i, at in enumerate(chunks):
            count = next(runs[j + 1] for j in range(len(runs) - 3, -1, -3) if runs[j] <= i + 1)
            self.per_chunk.append(count)
            for size in sizes[n:n + count]:
                self.samples.append(data[at:at + size])
                at += size
            n += count
        assert n == len(sizes)

    def pictures(self):
        """Every picture as (other NAL units, slices)."""
        for sample in self.samples:
            others, slices, at = [], [], 0
            while at < len(sample):
                size = struct.unpack_from(">I", sample, at)[0]
                nal = sample[at + 4:at + 4 + size]
                at += 4 + size
                if nal[0] & 31 in (1, 5):
                    slices.append(Slice(nal, self.sps, self.pps))
                else:
                    others.append(nal)
            yield others, slices

    def write(self, path, pictures):
        """Writes the same number of pictures back with the parameter sets as they are now."""
        samples = [b"".join(struct.pack(">I", len(nal)) + nal for nal in others + [s.nal() for s in slices])
                   for others, slices in pictures]
        assert len(samples) == len(self.samples)
        a, b = find(self.data, b"ftyp")
        out = self.data[a:b]
        at, chunks, n = len(out) + 8, [], 0
        for count in self.per_chunk:
            chunks.append(at)
            at += sum(map(len, samples[n:n + count]))
            n += count
        body = b"".join(samples)
        sps = self.sps.nal()
        record = self.record + b"\xff\xe1" + struct.pack(">H", len(sps)) + sps \
            + b"\1" + struct.pack(">H", len(self.pps_nal)) + self.pps_nal
        if self.sps.high:
            record += b"\xfd\xf8\xf8\0"
        a, b = find(self.data, b"moov")
        moov = replace(self.data, a, b, {
            b"avcC": record,
            b"stsz": struct.pack(f">III{len(samples)}I", 0, 0, len(samples), *map(len, samples)),
            b"stco": struct.pack(f">II{len(chunks)}I", 0, len(chunks), *chunks),
        })
        path.write_bytes(out + struct.pack(">I4s", len(body) + 8, b"mdat") + body + moov)


def order_counts(movie, pictures):
    """The picture order count of every picture from its IDR picture on, for types 0 and 2."""
    counts, high, low, n = [], 0, 0, 0
    span = 1 << movie.sps.poc_bits
    for _, slices in pictures:
        s = slices[0]
        if s.idr:
            high = low = n = 0
        if movie.sps.poc_type == 2:
            assert s.ref_idc, "every picture is a reference without B pictures"
            counts.append(2 * n)
            n += 1
            continue
        if s.lsb < low and low - s.lsb >= span // 2:
            step = high + span
        elif s.lsb > low and s.lsb - low > span // 2:
            step = high - span
        else:
            step = high
        counts.append(step + s.lsb)
        if s.ref_idc:
            high, low = step, s.lsb
    return counts


class Kept:
    """A reference picture. `number` is its frame number without wrapping, `long` its long-term index.
    A `filler` stands for a frame number that was left out, and a `blank` one has no samples."""

    def __init__(self, number, count, filler=False, blank=False):
        self.number, self.count, self.filler, self.blank, self.long = number, count, filler, blank, None


class Rewriter:
    """Gives the pictures of a movie other references, in a way that every decoder must follow.

    It keeps its own model of the reference pictures, so it knows which ones a slice may name.
    marks    how often a reference picture gets marking commands, from 0 to 1
    lists    how often a slice names its references one by one instead of taking the initial order
    reset    allow command 5, which starts all numbers again; not for streams with B pictures
    gaps     how often frame numbers are left out before a picture
    order    the picture order count type of the result, or None to keep it
    spare    how much longer than needed the reference counts are, where the syntax allows it
    """

    def __init__(self, movie, rng, capacity=4, marks=0.0, lists=0.0, reset=False, gaps=0.0, order=None, spare=0,
                 long_idr=False):
        self.movie, self.rng, self.capacity = movie, rng, capacity
        self.marks, self.lists, self.reset, self.gaps, self.spare = marks, lists, reset, gaps, spare
        self.long_idr = long_idr
        self.pictures = list(movie.pictures())
        self.counts = order_counts(movie, self.pictures)
        self.held, self.top = [], 0
        sps = movie.sps
        # A temporal direct block takes over what its co-located block refers to, so that picture has to
        # stay in list 0. Such a movie keeps the pictures of every list, under other names.
        temporal = any(s.b and not s.spatial for _, slices in self.pictures for s in slices)
        self.recent = sps.refs if temporal else 0
        self.capacity = capacity = max(capacity, self.recent + 2)
        sps.refs, sps.frame_bits, sps.gaps = capacity, 4, 1 if gaps else 0
        self.limit = 16
        self.order = sps.poc_type if order is None else order
        self.seen = {"long": 0, "reset": 0, "filler": 0, "list": 0, "past end": 0}
        if self.order == 0 and sps.poc_type != 0:
            sps.poc_bits = 6
        if self.order == 1:
            sps.poc_cycle, sps.poc_non_ref, sps.poc_bottom = [2, 5, 3], -3, 1
        sps.poc_type = self.order

    def run(self):
        number, step, base = 0, 0, 0
        for (_, slices), count in zip(self.pictures, self.counts):
            first = slices[0]
            if first.idr:
                number, base, self.held, self.top = 0, 0, [], 0
            else:
                number += step
                missing = self.rng.randint(1, 3)
                # FFmpeg counts order types 1 and 2 wrongly when the numbers wrap inside of a gap,
                # and then drops pictures.
                if self.order and (number - 1) // self.limit != (number + missing - 1) // self.limit:
                    missing = 0
                if step and self.rng.random() < self.gaps:
                    for _ in range(missing):
                        # FFmpeg gives a filler the picture of the short-term reference before it.
                        blank = all(k.long is not None or k.blank for k in self.held)
                        self.slide()
                        self.held.append(Kept(number, None, filler=True, blank=blank))
                        self.seen["filler"] += 1
                        number += 1
            count -= base
            for s in slices:
                self.number(s, number, count)
                self.point(s, number, count)
            step = 1 if first.ref_idc else 0
            if first.ref_idc and self.keep(slices, number, count):
                number, base = 0, base + count
        return self.pictures

    def number(self, s, number, count):
        s.frame_num = number
        if self.order == 0:
            s.lsb = count
        elif self.order == 1:
            cycle = self.movie.sps.poc_cycle
            n = number - (0 if s.ref_idc else 1) if number else 0
            expected = 0
            if n > 0:
                expected = (n - 1) // len(cycle) * sum(cycle) + sum(cycle[:(n - 1) % len(cycle) + 1])
            if not s.ref_idc:
                expected += self.movie.sps.poc_non_ref
            s.delta = [count - expected, 0]

    def point(self, s, number, count):
        """Chooses the reference lists of a slice."""
        s.mods = [[], []]
        if not (s.p or s.b):
            return
        unfit = any(k.blank or k.filler and s.b for k in self.held)
        # One index is not coded, so a list of one picture stays that way. Weights fix the length too.
        fixed = s.weights is not None
        for n in range(2 if s.b else 1):
            if s.refs[n] > len(self.held) or unfit or self.recent or self.rng.random() < self.lists:
                s.mods[n] = self.name(self.choose(s, n, count), number)
                self.seen["list"] += 1
            elif s.refs[n] > 1 and self.spare and not fixed:
                s.refs[n] = len(self.held) + self.spare
                self.seen["past end"] += 1

    def choose(self, s, n, count):
        real = [k for k in self.held if not k.filler]
        if not self.recent:
            return [self.rng.choice(real) for _ in range(s.refs[n])]
        real = real[-self.recent:][::-1]
        if s.b:
            real.sort(key=lambda k: ((k.count > count) != bool(n), abs(k.count - count)))
        assert s.refs[n] <= len(real)
        return real[:s.refs[n]]

    def needed(self):
        """The pictures that must stay after the next one is added."""
        return self.held[-self.recent + 1:] if self.recent > 1 else []

    def name(self, chosen, number):
        """The commands that put the chosen pictures at the front of a list."""
        out, last = [], number
        for k in chosen:
            if k.long is not None:
                out.append((2, k.long))
                continue
            step = k.number - last
            if step > 0:
                out.append((1, step - 1))
            else:
                out.append((0, (-step or self.limit) - 1))
            last = k.number
        return out

    def slide(self):
        if len(self.held) >= self.capacity:
            self.held.remove(min((k for k in self.held if k.long is None), key=lambda k: k.number))

    def free(self, long):
        self.held = [k for k in self.held if k.long != long]

    def keep(self, slices, number, count):
        """Marks the picture and the ones before it. True if all numbers start again."""
        rng, kept = self.rng, Kept(number, count)
        if slices[0].idr:
            for s in slices:
                s.idr_marks = 0, int(self.long_idr)
            if self.long_idr:
                kept.long, self.top = 0, 1
            self.held = [kept]
            return False
        # Frame numbers wrap at 16, so no short-term picture may stay that long.
        old = [k for k in self.held if k.long is None and number - k.number > 10]
        short = [k for k in self.held if k.long is None]
        marks = None
        if self.reset and rng.random() < self.marks / 6:
            marks, kept.number, kept.count = [(5,)], 0, 0
            self.held, self.top = [], 0
            self.seen["reset"] += 1
            if rng.random() < 0.5:
                marks += [(4, 2), (6, 1)]
                self.top, kept.long = 2, 1
        elif old or not short or short[0] in self.needed() or rng.random() < self.marks:
            marks = self.commands(old, number, kept)
        else:
            self.slide()
        self.held.append(kept)
        assert len(self.held) <= self.capacity
        for s in slices:
            s.marks = marks
        return bool(marks) and marks[0] == (5,)

    def commands(self, old, number, kept):
        rng, marks = self.rng, []

        def drop(k):
            self.held.remove(k)
            marks.append((2, k.long) if k.long is not None else (1, number - k.number - 1))

        if self.top == 0 or rng.random() < 0.2:
            kept_long = [k.long + 1 for k in self.needed() if k.long is not None]
            self.top = rng.randint(max(kept_long, default=1), self.capacity - 1)
            marks.append((4, self.top))
            self.held = [k for k in self.held if k.long is None or k.long < self.top]
        for k in old:
            drop(k)
        short = [k for k in self.held if k.long is None and not k.filler]
        free = [n for n in range(self.top) if all(k.long != n for k in self.needed())]
        if short and free and rng.random() < 0.6:
            k, long = rng.choice(short), rng.choice(free)
            self.free(long)
            k.long = long
            marks.append((3, number - k.number - 1, long))
            self.seen["long"] += 1
        while len(self.held) >= self.capacity:
            drop(rng.choice([k for k in self.held if k not in self.needed()]))
        spare = [k for k in self.held if k not in self.needed()]
        if len(self.held) > 1 and spare and rng.random() < 0.3:
            drop(rng.choice(spare))
        free = [n for n in range(self.top) if all(k.long != n for k in self.needed())]
        if free and rng.random() < 0.3:
            kept.long = rng.choice(free)
            self.free(kept.long)
            marks.append((6, kept.long))
            self.seen["long"] += 1
        return marks
