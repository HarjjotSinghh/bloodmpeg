#!/usr/bin/env python3
"""Prints the test cases of src/interpred_tests.blood, with FFmpeg as the oracle.

Each case is an H.264 Baseline stream of two frames: I_PCM noise, then a P slice of random
macroblock types and mvds without residual or deblocking. FFmpeg decodes it, and the case keeps a
hash of its second frame. The printed bits hold the P macroblocks alone, without PCM samples.
Usage: make_vectors.py WIDTH HEIGHT SEED [WIDTH HEIGHT SEED ...]
"""
import random
import subprocess
import sys


class Bits:
    def __init__(self):
        self.s = []

    def u(self, n, v):
        self.s.append(format(v, f"0{n}b"))

    def ue(self, v):
        n = (v + 1).bit_length()
        self.u(2 * n - 1, v + 1)

    def se(self, v):
        self.ue(2 * v - 1 if v > 0 else -2 * v)

    def pcm(self, samples):
        self.s = ["".join(self.s)]
        self.s.append("0" * (-len(self.s[0]) % 8))
        for v in samples:
            self.u(8, v)

    def done(self):
        s = "".join(self.s) + "1"
        s += "0" * (-len(s) % 8)
        return bytes(int(s[i:i + 8], 2) for i in range(0, len(s), 8))


def nal(head, bits):
    out, zeros = bytearray(b"\0\0\0\1" + bytes([head])), 0
    for b in bits.done():
        if zeros >= 2 and b <= 3:
            out.append(3)
            zeros = 0
        out.append(b)
        zeros = zeros + 1 if b == 0 else 0
    return bytes(out)


def noise(n, seed):
    out = bytearray()
    for _ in range(n):
        seed = (seed * 1103515245 + 12345) % 2**31
        out.append(seed >> 16 & 255)
    return out


def case(w, h, seed):
    rng = random.Random(seed)
    area = w * h
    frame = noise(area * 3 // 2, seed)
    sps, pps, intra, p, kept = Bits(), Bits(), Bits(), Bits(), Bits()
    for n, v in ((8, 66), (8, 0), (8, 40)):
        sps.u(n, v)
    for v in (0, 0, 2, 1):
        sps.ue(v)
    sps.u(1, 0)
    sps.ue(w // 16 - 1)
    sps.ue(h // 16 - 1)
    sps.u(4, 0b1100)
    sps.u(1, 0)
    pps.ue(0)
    pps.ue(0)
    pps.u(2, 0)
    for v in (0, 0, 0):
        pps.ue(v)
    pps.u(3, 0)
    for v in (0, 0, 0):
        pps.se(v)
    pps.u(3, 0b100)

    for v in (0, 7, 0):
        intra.ue(v)
    intra.u(4, 0)
    intra.ue(0)
    intra.u(2, 0)
    intra.se(0)
    intra.ue(1)
    for y in range(0, h, 16):
        for x in range(0, w, 16):
            intra.ue(25)
            intra.pcm([frame[(y + j) * w + x + i] for j in range(16) for i in range(16)] + [
                frame[base + (y // 2 + j) * w // 2 + x // 2 + i]
                for base in (area, area * 5 // 4) for j in range(8) for i in range(8)])

    for v in (0, 5, 0):
        p.ue(v)
    p.u(4, 1)
    p.u(3, 0)
    p.se(0)
    p.ue(1)
    skipped = 0

    def mvd():
        for _ in range(2):
            pick = rng.random()
            v = 0 if pick < .3 else rng.randint(-9, 9) if pick < .95 else rng.randint(-300, 300)
            p.se(v)
            kept.se(v)

    for mb in range(area // 256):
        kind = rng.choice([0, 1, 2, 3, 3, 4, 5, 5, 30])
        if kind == 5:
            skipped += 1
            continue
        for b in (p, kept):
            b.ue(skipped)
            b.ue(kind)
        skipped = 0
        if kind == 30:
            p.pcm([mb * 37 + i * 11 & 255 for i in range(384)])
            continue
        parts = [1, 2, 2][kind] if kind < 3 else 0
        if kind >= 3:
            for _ in range(4):
                sub = rng.randrange(4)
                p.ue(sub)
                kept.ue(sub)
                parts += [1, 2, 2, 4][sub]
        for _ in range(parts):
            mvd()
        p.ue(0)
        kept.ue(0)
    if skipped:
        p.ue(skipped)
        kept.ue(skipped)

    stream = nal(0x67, sps) + nal(0x68, pps) + nal(0x65, intra) + nal(0x41, p)
    run = subprocess.run(
        ["ffmpeg", "-v", "warning", "-xerror", "-f", "h264", "-i", "-", "-fps_mode", "passthrough",
         "-pix_fmt", "yuv420p", "-f", "rawvideo", "-"], input=stream, capture_output=True, check=True)
    size = area * 3 // 2
    if run.stderr or len(run.stdout) != 2 * size or run.stdout[:size] != frame:
        sys.exit(f"FFmpeg did not decode {w}x{h} seed {seed}: {run.stderr.decode()}")
    want = 0
    for b in run.stdout[size:]:
        want = (want * 65599 + b) % 1099511627689
    text = kept.done().hex()
    print(f'    check_stream({w}, {h}, {seed}, "{text}", {want})?')


args = [int(a) for a in sys.argv[1:]]
for at in range(0, len(args), 3):
    case(*args[at:at + 3])
