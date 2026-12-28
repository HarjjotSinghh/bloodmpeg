"""Writes random but valid MPEG-1 and MPEG-2 video streams.

FFmpeg's encoder never makes field pictures, 16x8 or dual prime prediction, concealment vectors,
whole-sample vectors or stuffing, but old discs and recordings have them. This writer makes
streams that use all of them, with vectors that stay inside the reference pictures as the standard
asks, so that two decoders can be compared. It has no picture content: the samples are noise.

The code tables come from mpeg2/src/tables.blood. An error in them cannot hide, because FFmpeg
reads the same streams with its own tables.
"""
import random
import re
from pathlib import Path

SOURCE = Path(__file__).resolve().parent.parent / "mpeg2/src/tables.blood"
TOP, BOTTOM, WHOLE = 1, 2, 3
SINGLE, HALVES, DUAL = 1, 2, 3


def tables():
    """Every code table as {value: bits}, and the scans as lists."""
    found = {}
    for name, body in re.findall(r"const (\w+): \[.*?; \d+\] = \[(.*?)\]", SOURCE.read_text(), re.S):
        triples = re.findall(r"\((\d+), (\d+), (\d+)\)", body)
        if triples:
            found[name] = {int(v): format(int(c), f"0{n}b") for c, n, v in triples}
        else:
            found[name] = [int(v) for v in re.findall(r"\d+", body)]
    return found


T = tables()


class Bits:
    def __init__(self):
        self.parts = []

    def put(self, value, count):
        self.parts.append(format(value, f"0{count}b") if count else "")

    def code(self, text):
        self.parts.append(text)

    def bytes(self):
        text = "".join(self.parts)
        text += "0" * (-len(text) % 8)
        return int(text, 2).to_bytes(len(text) // 8, "big") if text else b""


class Maker:
    def __init__(self, seed, mpeg2=True, columns=8, rows=6, tall=False):
        """`tall` makes 4:2:2 chroma, with two more blocks in every macroblock."""
        self.r = random.Random(seed)
        self.tall = tall
        self.mpeg2, self.columns, self.rows = mpeg2, columns, rows
        self.out = bytearray()

    def start(self, code, bits):
        self.out += b"\0\0\1" + bytes([code]) + bits.bytes()

    def sequence(self):
        b = Bits()
        b.put(self.columns * 16, 12)
        b.put(self.rows * 16, 12)
        b.put(2 if self.mpeg2 else 1, 4)
        b.put(3, 4)
        b.put(10000, 18)
        b.put(1, 1)
        b.put(112, 10)
        b.put(0, 1)
        b.put(0, 1)
        custom = self.r.random() < 0.5
        b.put(custom, 1)
        if custom:
            for _ in range(64):
                b.put(self.r.randint(8, 60), 8)
        self.start(0xB3, b)
        if self.mpeg2:
            b = Bits()
            for value, count in [(1, 4), (0x48, 8), (0, 1), (2 if self.tall else 1, 2), (0, 2), (0, 2), (0, 12), (1, 1), (0, 8), (0, 1),
                                 (0, 2), (0, 5)]:
                b.put(value, count)
            self.start(0xB5, b)

    def picture(self, kind, structure=WHOLE, second=False):
        """One picture with random coding choices. `kind` is 1 for I, 2 for P and 3 for B."""
        r = self.r
        self.kind, self.structure, self.second = kind, structure, second
        framed = structure == WHOLE
        self.range = [r.randint(1, 3) for _ in range(4)]
        self.whole = [0, 0]
        b = Bits()
        b.put(0, 10)
        b.put(kind, 3)
        b.put(0xFFFF, 16)
        for way in range(kind - 1):
            if not self.mpeg2:
                self.whole[way] = r.randint(0, 1)
                self.range[way * 2 + 1] = self.range[way * 2]
            b.put(self.whole[way], 1)
            b.put(7 if self.mpeg2 else self.range[way * 2], 3)
        b.put(0, 1)
        self.start(0, b)
        self.precision = r.randint(0, 3) if self.mpeg2 else 0
        self.plain = not self.mpeg2 or (framed and r.random() < 0.25)
        self.hiding = self.mpeg2 and r.random() < 0.4
        self.uneven = self.mpeg2 and r.random() < 0.5
        self.second_table = self.mpeg2 and r.random() < 0.5
        self.alternate = self.mpeg2 and r.random() < 0.5
        self.top_first = r.randint(0, 1) if framed else 0
        if self.mpeg2:
            b = Bits()
            b.put(8, 4)
            for v in self.range:
                b.put(v, 4)
            for value, count in [(self.precision, 2), (structure, 2), (self.top_first, 1), (self.plain, 1),
                                 (self.hiding, 1), (self.uneven, 1), (self.second_table, 1), (self.alternate, 1),
                                 (0, 1), (0, 1), (0, 1), (0, 1)]:
                b.put(int(value), count)
            self.start(0xB5, b)
        rows = self.rows if framed else self.rows // 2
        for row in range(rows):
            self.slice(row)

    # Vectors

    def lines(self, field):
        return self.rows * 16 // (1 if field == WHOLE else 2)

    def fits(self, x, y, column, line, height, field):
        """Whether a vector in half samples keeps luma and chroma inside the reference."""
        left, top = column * 32 + x, line * 2 + y
        return 0 <= left <= (self.columns * 16 - 16) * 2 and 0 <= top <= (self.lines(field) - height) * 2

    def write_axis(self, b, value, past, size):
        bits = size - 1
        span = 32 << bits
        delta = (value - past + span // 2) % span - span // 2
        if delta == 0:
            b.code(T["MOTION"][0])
            return
        amount = abs(delta) - 1
        b.code(T["MOTION"][(amount >> bits) + 1])
        b.put(delta < 0, 1)
        b.put(amount & ((1 << bits) - 1), bits)

    def choose(self, way, column, line, height, field, unit=1):
        """A random vector in range that fits."""
        reach = [16 << (self.range[way * 2 + axis] - 1) for axis in range(2)]
        while True:
            x, y = (self.r.randint(-n, n - 1) for n in reach)
            if self.r.random() < 0.2:
                x, y = x // 8, y // 8
            if self.fits(x * unit, y * unit, column, line, height, field):
                return x, y

    def vectors(self, b, way, form, column, row):
        framed = self.structure == WHOLE
        rx, ry = self.range[way * 2:way * 2 + 2]
        past = self.past
        if form == HALVES:
            for part in range(2):
                field = self.r.choice([TOP, BOTTOM])
                line = row * 8 if framed else row * 16 + part * 8
                x, y = self.choose(way, column, line, 8, field)
                b.put(field - 1, 1)
                self.write_axis(b, x, past[part][way][0], rx)
                self.write_axis(b, y, past[part][way][1] >> 1 if framed else past[part][way][1], ry)
                past[part][way] = [x, y * 2 if framed else y]
            return
        if form == DUAL:
            line, height = (row * 8, 8) if framed else (row * 16, 16)
            while True:
                x, y = self.choose(way, column, line, height, TOP)
                dx, dy = self.r.randint(-1, 1), self.r.randint(-1, 1)
                if framed:
                    m = 1 if self.top_first else 3
                    others = [(m, -1), (4 - m, 1)]
                else:
                    others = [(1, -1 if self.structure == TOP else 1)]
                if all(self.fits(((x * n + (x > 0)) >> 1) + dx, ((y * n + (y > 0)) >> 1) + dy + shift, column, line,
                                 height, TOP) for n, shift in others):
                    break
            for axis, (value, extra) in enumerate([(x, dx), (y, dy)]):
                before = past[0][way][axis]
                self.write_axis(b, value, before >> 1 if framed and axis else before, [rx, ry][axis])
                b.code({0: "0", 1: "10", -1: "11"}[extra])
            past[0][way] = [x, y * 2 if framed else y]
            past[1][way] = list(past[0][way])
            return
        field = WHOLE if framed else self.r.choice([TOP, BOTTOM])
        x, y = self.choose(way, column, row * 16, 16, field, 2 if self.whole[way] else 1)
        if not framed:
            b.put(field - 1, 1)
        self.write_axis(b, x, past[0][way][0], rx)
        self.write_axis(b, y, past[0][way][1], ry)
        past[0][way] = [x, y]
        past[1][way] = [x, y]

    # Macroblocks

    def scale(self, b):
        code = self.r.randint(1, 31 if not self.uneven else 24)
        b.put(code, 5)

    def coefficients(self, b, intra):
        table = T["AC_TWO"] if intra and self.second_table else T["AC_ONE"]
        at = 1 if intra else 0
        count = self.r.choice([0, 1, 2, 3, 8, 20])
        if not intra:
            count = max(count, 1)
        for i in range(count):
            run = self.r.choice([0, 0, 0, 1, 2, 5, 12, 31])
            if at + run > 63:
                run = 0
            if at > 63:
                break
            level = self.r.choice([1, 1, 1, 2, 3, 7, 18, 40, 130] if self.r.random() < 0.3 else [1, 1, 2])
            sign = self.r.randint(0, 1)
            if not intra and i == 0 and run == 0 and level == 1:
                b.code("1" + str(sign))
            elif level < 64 and run * 64 + level in table and self.r.random() < 0.97:
                b.code(table[run * 64 + level] + str(sign))
            else:
                b.code(table[4094])
                b.put(run, 6)
                value = -level if sign else level
                if self.mpeg2:
                    b.put(value & 0xFFF, 12)
                elif level < 128:
                    b.put(value & 0xFF, 8)
                else:
                    b.put(128 if sign else 0, 8)
                    b.put(value & 0xFF, 8)
            at += run + 1
        b.code(table[4095])

    def dc(self, b, part, luma):
        top = (256 << self.precision) - 1
        value = min(max(self.last_dc[part] + self.r.randint(-60, 60), 0), top)
        delta = value - self.last_dc[part]
        self.last_dc[part] = value
        size = abs(delta).bit_length()
        b.code(T["DC_LUMA" if luma else "DC_CHROMA"][size])
        if size:
            b.put(delta if delta > 0 else delta + (1 << size) - 1, size)

    def reset_dc(self):
        self.last_dc = [128 << self.precision] * 3

    def forget(self):
        self.past = [[[0, 0], [0, 0]], [[0, 0], [0, 0]]]

    def macroblock(self, b, column, row):
        types = T[["TYPE_I", "TYPE_P", "TYPE_B"][self.kind - 1]]
        kind = self.r.choice([k for k in types if not k & 1] * 3 + [k for k in types if k & 1])
        b.code(types[kind])
        framed = self.structure == WHOLE
        moving = kind & 12
        form = SINGLE
        if moving and not (framed and self.plain):
            form = self.r.choice([SINGLE, HALVES] + ([DUAL, DUAL] if self.kind == 2 else []))
            # Frame pictures number the types the other way around.
            b.put({SINGLE: 2, HALVES: 1, DUAL: 3}[form] if framed else form, 2)
        if framed and not self.plain and kind & 3:
            b.put(self.r.randint(0, 1), 1)
        if kind & 16:
            self.scale(b)
        self.skippable = moving if self.kind == 3 else 0
        if kind & 1:
            if self.hiding:
                self.vectors(b, 0, SINGLE, column, row)
                b.put(1, 1)
            else:
                self.forget()
            for n in range(8 if self.tall else 6):
                self.dc(b, 0 if n < 4 else 1 + n % 2, n < 4)
                self.coefficients(b, True)
            return
        self.reset_dc()
        if kind & 8:
            self.vectors(b, 0, form, column, row)
        if kind & 4:
            self.vectors(b, 1, form, column, row)
        if not moving:
            self.forget()
        if kind & 2:
            pattern = self.r.randint(1, 63)
            b.code(T["PATTERN"][pattern])
            more = self.r.randint(0, 3) if self.tall else 0
            if self.tall:
                b.put(more, 2)
            for n in range(6):
                if pattern & (32 >> n):
                    self.coefficients(b, False)
            for n in range(2):
                if more & (2 >> n):
                    self.coefficients(b, False)

    def can_skip(self, column, row):
        if self.kind == 2:
            return True
        if self.kind == 1 or not self.skippable:
            return False
        for way, flag in enumerate([8, 4]):
            x, y = self.past[0][way]
            unit = 2 if self.whole[way] else 1
            # FFmpeg does not double whole-sample vectors for skipped macroblocks.
            if self.skippable & flag and (unit == 2 or not self.fits(x, y, column, row * 16, 16, self.structure)):
                return False
        return True

    def slice(self, row):
        b = Bits()
        self.scale(b)
        b.put(0, 1)
        self.reset_dc()
        self.forget()
        self.skippable = 0
        gap = 1
        for column in range(self.columns):
            if 0 < column < self.columns - 1 and self.r.random() < 0.25 and self.can_skip(column, row):
                gap += 1
                self.reset_dc()
                if self.kind == 2:
                    self.forget()
                continue
            if not self.mpeg2 and self.r.random() < 0.1:
                b.code(T["INCREMENT"][35])
            b.code(T["INCREMENT"][gap])
            gap = 1
            self.macroblock(b, column, row)
        self.start(row + 1, b)

    def frame(self, kind, fields):
        if not fields:
            self.picture(kind)
            return
        first = self.r.choice([TOP, BOTTOM])
        self.picture(kind, first)
        # The second field of an intra frame may refer to the first one.
        self.picture(2 if kind == 1 and self.r.random() < 0.5 else kind, 3 - first, True)

    def stream(self, frames, fields):
        """`fields` is the share of frames that are coded as two field pictures."""
        self.sequence()
        for i in range(frames):
            kind = 1 if i == 0 else self.r.choice([2, 2, 3, 3, 3, 1])
            if i == 1:
                kind = 2
            self.frame(kind, self.mpeg2 and self.r.random() < fields)
        self.out += b"\0\0\1\xb7"
        return bytes(self.out)


if __name__ == "__main__":
    import sys
    # The kind is 1 or 2 for MPEG-1 and MPEG-2, or 422 for MPEG-2 with 4:2:2 chroma.
    seed, kind, share, path = int(sys.argv[1]), sys.argv[2], float(sys.argv[3]), sys.argv[4]
    Path(path).write_bytes(Maker(seed, kind != "1", tall=kind == "422").stream(12, share))
