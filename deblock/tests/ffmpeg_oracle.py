#!/usr/bin/env python3
"""Compares deblock.filter with ffmpeg on random H.264 Baseline and High streams.

Usage: ffmpeg_oracle.py BLOOD [CASES]

CASES is the number of streams of each profile. A Baseline stream is an I_PCM picture followed by a P
picture mixing 16x16 and 4x4 motion, coded and uncoded residual, Intra16x16 and I_PCM macroblocks at
varying QP. A High stream has three I_PCM pictures and then a B or P picture, which adds 8x8 partitions,
one or two references per block, reordered lists that can repeat a picture, and 8x8 transforms. ffmpeg
decodes each stream with and without the loop filter, which gives the input and the expected output.
Everything is built in a temporary folder.
"""
import pathlib, random, shutil, struct, subprocess, sys, tempfile
from concurrent.futures import ThreadPoolExecutor

PACKAGE = pathlib.Path(__file__).resolve().parent.parent
MAIN = """namespace oracle

fn int(d: [u8], at: u64) -> i64 {
    let v: u64 = 0
    for i in 0..8u64 { v = v | (d[at + i].to_u64() << (i * 8)) }
    v.to_i64()
}

pub fn main() fails { std.sys.IoError, deblock.Error } {
    provide { std.sys.Host } {
        let d = std.sys.Fs.read("in.bin")?
        let out: Vec<u8> = []
        let at: u64 = 0
        while at < d.len() {
            let w = int(d, at).to_u64()
            let h = int(d, at + 8).to_u64()
            let blocks: Vec<deblock.Info> = []
            let b = at + 40
            for _ in 0..w * h / 16 {
                blocks.push(deblock.Info {
                    intra: int(d, b) != 0, nonzero: int(d, b + 8) != 0, qp: int(d, b + 16),
                    mvx: int(d, b + 24), mvy: int(d, b + 32),
                    ref0: int(d, b + 40), ref1: int(d, b + 48),
                    mvx1: int(d, b + 56), mvy1: int(d, b + 64), eight: int(d, b + 72) != 0,
                })
                b = b + 80
            }
            let px = d.slice(b, b + w * h * 3 / 2)
            deblock.filter(mut px, w, h, blocks, int(d, at + 16), int(d, at + 24), int(d, at + 32))?
            for x in px { out.push(x) }
            at = b + px.len()
        }
        std.sys.Fs.write("out.bin", out)?
    }
}
"""


class Bits:
    def __init__(self): self.s = []
    def u(self, n, v): self.s.append(format(v, f"0{n}b"))
    def raw(self, s): self.s.append(s)
    def ue(self, v): b = format(v + 1, "b"); self.s.append("0" * (len(b) - 1) + b)
    def se(self, v): self.ue(2 * v - 1 if v > 0 else -2 * v)
    def align(self): s = "".join(self.s); self.s = [s + "0" * (-len(s) % 8)]
    def nal(self, head):
        self.raw("1"); self.align(); s = self.s[0]
        out, zeros = bytearray([head]), 0
        for b in (int(s[i:i + 8], 2) for i in range(0, len(s), 8)):
            if zeros >= 2 and b <= 3: out.append(3); zeros = 0
            out.append(b); zeros = zeros + 1 if b == 0 else 0
        return b"\0\0\0\1" + bytes(out)


# Block positions in decoding order, and a few coded_block_pattern values with their inter code numbers.
SCAN = [(x + i, y + j) for y in (0, 2) for x in (0, 2) for j in (0, 1) for i in (0, 1)]
CBP = {0: 0, 1: 2, 2: 3, 4: 4, 8: 5, 3: 7, 5: 8, 10: 9, 12: 10, 15: 11}
INTRA_CBP = {0: 3, 1: 29, 2: 30, 4: 31, 8: 32, 3: 17, 5: 18, 10: 19, 12: 20, 15: 2}
# What a Baseline block has for ref0, ref1, mvx1, mvy1 and eight.
BASELINE = (0, -1, 0, 0, 0)


def offsets(r):
    alpha, beta, chroma = r.randint(-6, 6), r.randint(-6, 6), r.randint(-12, 12)
    if r.random() < .5: alpha, beta = r.randint(0, 6), r.randint(0, 6)
    return alpha, beta, chroma


def first_qp(r): return r.choice([r.randint(0, 51), r.randint(20, 51), r.randint(28, 45)])


def painter(r):
    """Returns a function that codes the samples of an I_PCM macroblock in the style of this stream."""
    step, noise = r.choice([0, 4, 12, 40]), r.choice([0, 1, 3, 8, 90])
    level, slope = r.choice([20, 128, 235]), r.choice([0, .3, 1])

    def pcm(b):
        b.align()
        for n in (16, 8, 8):
            tone = [r.randint(-step, step) for _ in range(16)]
            for y in range(n):
                for x in range(n):
                    v = level + tone[y * 4 // n * 4 + x * 4 // n] + slope * (x - y) + r.randint(-noise, noise)
                    b.u(8, min(254, max(1, int(v))))
    return pcm


def token(b, count, x, y, coded):
    """Codes coeff_token for no coefficient or a single trailing one."""
    near = [count[p] for p in ((x - 1, y), (x, y - 1)) if p in count]
    nc = (sum(near) + 1) >> 1 if len(near) == 2 else sum(near)
    assert nc < 2 or nc >= 8
    b.raw(("01" if coded else "1") if nc < 2 else ("000001" if coded else "000011"))


def residual(r, b, count, cells, cbp):
    """Codes the luma blocks and returns whether each one has a coefficient."""
    flags = []
    for i, c in enumerate(cells):
        coded = 0
        if cbp >> (i // 4) & 1:
            coded = r.randint(0, 1); token(b, count, *c, coded)
            if coded: b.u(1, r.randint(0, 1)); b.raw("1")
        count[c] = coded; flags.append(coded)
    return flags


def stream(r, mw, mh):
    """Returns the bitstream, (alpha, beta, chroma) and the block info of both pictures."""
    alpha, beta, chroma = offsets(r)
    sps = Bits(); sps.u(8, 66); sps.u(8, 0); sps.u(8, 40)
    for v in (0, 0, 2, 1): sps.ue(v)
    sps.u(1, 0); sps.ue(mw - 1); sps.ue(mh - 1); sps.u(4, 0b1100)
    pps = Bits(); pps.ue(0); pps.ue(0); pps.u(2, 0); pps.ue(0); pps.ue(0); pps.ue(0); pps.u(3, 0)
    pps.se(0); pps.se(0); pps.se(chroma); pps.u(3, 0b100)
    qp = first_qp(r)

    def header(idr):
        b = Bits(); b.ue(0); b.ue(7 if idr else 5); b.ue(0); b.u(4, 0 if idr else 1)
        if idr: b.ue(0); b.u(2, 0)
        else: b.u(3, 0)
        b.se(qp - 26); b.ue(0); b.se(alpha); b.se(beta)
        return b

    pcm = painter(r)
    first = header(True)
    for _ in range(mw * mh): first.ue(25); pcm(first)

    b, w, h = header(False), mw * 4, mh * 4
    info, count = {}, {}   # by block position: (intra, nonzero, qp, mvx, mvy) and total_coeff

    def vector(x, y, size, target):
        """Codes a motion vector difference against the median predictor."""
        def at(px, py):
            v = info.get((px, py))
            return (False, 0, (0, 0)) if v is None else (True, 0, (0, 0)) if v[0] else (True, 1, v[3:])
        left, up, corner = at(x - 1, y), at(x, y - 1), at(x + size, y - 1)
        if not corner[0]: corner = at(x - 1, y - 1)
        refs = [v for v in (left, up, corner) if v[1]]
        if left[0] and not up[0] and not corner[0]: pred = left[2]
        elif len(refs) == 1: pred = refs[0][2]
        else: pred = tuple(sorted(v[2][i] for v in (left, up, corner))[1] for i in (0, 1))
        for i in (0, 1): b.se(target[i] - pred[i])

    def delta():
        nonlocal qp
        d = r.choice([0, 0, r.randint(-4, 4), r.randint(-26, 25)])
        b.se(d); qp = (qp + d) % 52

    spread = r.choice([0, 3, 5, 20])
    for my in range(mh):
        for mx in range(mw):
            cells = [(mx * 4 + x, my * 4 + y) for x, y in SCAN]
            kind = r.choices(["whole", "split", "intra", "pcm"], [4, 4, 1, .5])[0]
            b.ue(0)
            if kind == "pcm":
                b.ue(30); pcm(b)
                for c in cells: info[c] = (1, 1, 0, 0, 0); count[c] = 16
                continue
            if kind == "intra":
                b.ue(8); b.ue(0); delta(); token(b, count, *cells[0], False)
                for c in cells: info[c] = (1, 0, qp, 0, 0); count[c] = 0
                continue
            move = lambda: (r.randint(-spread, spread), r.randint(-spread, spread))
            if kind == "whole":
                v = move(); b.ue(0); vector(*cells[0], 4, v)
                for c in cells: info[c] = (0, 0, qp, *v)
            else:
                b.ue(3)
                for _ in range(4): b.ue(3)
                for c in cells: v = move(); vector(*c, 1, v); info[c] = (0, 0, qp, *v)
            cbp = r.choice([0, 0, *CBP]); b.ue(CBP[cbp])
            if cbp: delta()
            for c, coded in zip(cells, residual(r, b, count, cells, cbp)): info[c] = (0, coded, qp, *info[c][3:])
    grid = [info[x, y] + BASELINE for y in range(h) for x in range(w)]
    data = sps.nal(0x67) + pps.nal(0x68) + first.nal(0x65) + b.nal(0x61)
    return data, (alpha * 2, beta * 2, chroma), [[(1, 1, 0, 0, 0) + BASELINE] * (w * h), grid]


def high_stream(r, mw, mh):
    """Returns the bitstream, the offsets, the name of the last picture's type and its block info."""
    alpha, beta, chroma = offsets(r)
    is_b, transform8 = r.random() < .75, r.random() < .8
    sps = Bits(); sps.u(8, 100); sps.u(8, 0); sps.u(8, 40)
    for v in (0, 1, 0, 0): sps.ue(v)
    sps.u(2, 0)
    for v in (0, 2, 3): sps.ue(v)
    sps.u(1, 0); sps.ue(mw - 1); sps.ue(mh - 1); sps.u(4, 0b1100)
    pps = Bits(); pps.ue(0); pps.ue(0); pps.u(2, 0); pps.ue(0); pps.ue(0); pps.ue(0); pps.u(3, 0)
    pps.se(0); pps.se(0); pps.se(chroma); pps.u(3, 0b100); pps.u(1, transform8); pps.u(1, 0); pps.se(chroma)
    data = sps.nal(0x67) + pps.nal(0x68)

    # Three unfiltered reference pictures, numbered 0 to 2 in decoding and output order.
    qp, pcm = first_qp(r), painter(r)
    for n in range(3):
        b = Bits(); b.ue(0); b.ue(7); b.ue(0); b.u(4, n)
        if n == 0: b.ue(0); b.u(2, 0)
        else: b.u(1, 0)
        b.se(0); b.ue(1)
        for _ in range(mw * mh): b.ue(25); pcm(b)
        data += b.nal(0x61 if n else 0x65)

    # Reference index to picture number for each list. The defaults differ in their first two entries.
    lists = [[2, 1, 0], [1, 2, 0]][:2 if is_b else 1]
    b = Bits(); b.ue(0); b.ue(6 if is_b else 5); b.ue(0); b.u(4, 3)
    if is_b: b.u(1, 1)
    changed = [r.random() < .6 for _ in lists]
    for i, new in enumerate(changed):
        if new: lists[i] = [r.randrange(3) for _ in range(r.choice([3, 4]))]
    b.u(1, 1)
    for pictures in lists: b.ue(len(pictures) - 1)
    for pictures, new in zip(lists, changed):
        b.u(1, new)
        if not new: continue
        last = 3
        for n in pictures:
            if n > last: b.ue(1); b.ue(n - last - 1)
            else: b.ue(0); b.ue((last - n or 16) - 1)
            last = n
        b.ue(3)
    b.se(qp - 26); b.ue(0); b.se(alpha); b.se(beta)

    w, h = mw * 4, mh * 4
    info, count = {}, {}
    motion = [{}, {}]   # for each list, by block position: (reference index or -1, vector)

    def vector(known, x, y, size, ref, target):
        left, up = known.get((x - 1, y)), known.get((x, y - 1))
        corner = known.get((x + size, y - 1)) or known.get((x - 1, y - 1))
        near = [v or (-1, (0, 0)) for v in (left, up, corner)]
        same = [v for v in near if v[0] == ref]
        if left and not up and not corner: pred = left[1]
        elif len(same) == 1: pred = same[0][1]
        else: pred = tuple(sorted(v[1][i] for v in near)[1] for i in (0, 1))
        for i in (0, 1): b.se(target[i] - pred[i])

    def delta():
        nonlocal qp
        d = r.choice([0, 0, r.randint(-4, 4), r.randint(-26, 25)])
        b.se(d); qp = (qp + d) % 52

    spread, usual = r.choice([0, 3, 5, 20]), r.choices(range(3), k=2)

    def index(pictures):
        """Mostly picks one of two favourite pictures, so that neighbours often share them."""
        good = [i for i, n in enumerate(pictures) if n in usual]
        return r.choice(good) if good and r.random() < .85 else r.randrange(len(pictures))

    for my in range(mh):
        for mx in range(mw):
            cells = [(mx * 4 + x, my * 4 + y) for x, y in SCAN]
            kind = r.choices(["whole", "split", "large", "small", "pcm"], [4, 6, .5, 1, .3])[0]
            b.ue(0)
            if kind in ("large", "small", "pcm"):
                base, eight, flags = 23 if is_b else 5, 0, [0] * 16
                if kind == "pcm": b.ue(base + 25); pcm(b); flags = [1] * 16
                elif kind == "large":
                    b.ue(base + 3); b.ue(0); delta(); token(b, count, *cells[0], False)
                else:
                    b.ue(base)
                    if transform8: eight = r.randint(0, 1); b.u(1, eight)
                    b.raw("1" * (4 if eight else 16)); b.ue(0)
                    cbp = r.choice([*INTRA_CBP]); b.ue(INTRA_CBP[cbp])
                    if cbp: delta()
                    flags = residual(r, b, count, cells, cbp)
                for i, c in enumerate(cells):
                    if kind != "small": count[c] = 16 if kind == "pcm" else 0
                    coded = any(flags[i // 4 * 4:i // 4 * 4 + 4]) if eight else flags[i]
                    # Vectors and references of intra blocks are junk that the filter has to ignore.
                    info[c] = (1, coded, 0 if kind == "pcm" else qp, 99, -99, -1, -1, 99, -99, eight)
                    motion[0][c] = motion[1][c] = (-1, (0, 0))
                continue

            # Partitions as (first block, size, used lists), grouped by what shares a reference index.
            if kind == "whole": groups = [[(cells[0], 4)]]
            else: groups = [[(cells[i], 2)] if r.random() < .6 else [(c, 1) for c in cells[i:i + 4]] for i in (0, 4, 8, 12)]
            used = [r.choice([1, 2, 3, 3]) if is_b else 1 for _ in groups]
            if kind == "whole": b.ue(used[0] if is_b else 0)
            else:
                b.ue(22 if is_b else 3)
                for g, u in zip(groups, used):
                    small = len(g) > 1
                    b.ue((9 if small else 0) + u if is_b else 3 if small else 0)
            refs = [[index(pictures) if u >> n & 1 else -1 for u in used] for n, pictures in enumerate(lists)]
            for row in refs:
                for ref in row:
                    if ref >= 0: b.ue(ref)
            for known, row in zip(motion, refs):
                for g, ref in zip(groups, row):
                    for (x, y), size in g:
                        v = (0, 0)
                        if ref >= 0:
                            v = r.randint(-spread, spread), r.randint(-spread, spread)
                            vector(known, x, y, size, ref, v)
                        for j in range(size):
                            for i in range(size): known[x + i, y + j] = (ref, v)
            cbp, eight = r.choice([0, 0, *CBP]), 0
            b.ue(CBP[cbp])
            if cbp and transform8 and all(len(g) == 1 for g in groups): eight = r.randint(0, 1); b.u(1, eight)
            if cbp: delta()
            flags = residual(r, b, count, cells, cbp)
            for i, c in enumerate(cells):
                coded = any(flags[i // 4 * 4:i // 4 * 4 + 4]) if eight else flags[i]
                # An unused list gets picture -1 and a junk vector.
                found = []
                for n in (0, 1):
                    ref, v = motion[n].get(c, (-1, (0, 0)))
                    found.append((lists[n][ref], v) if ref >= 0 else (-1, (r.randint(-99, 99), 0)))
                (ref0, v0), (ref1, v1) = found
                info[c] = (0, coded, qp, *v0, ref0, ref1, *v1, eight)
    grid = [info[x, y] for y in range(h) for x in range(w)]
    return data + b.nal(0x01), (alpha * 2, beta * 2, chroma), "B" if is_b else "P", grid


def decode(path, skip):
    p = subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-skip_loop_filter", skip, "-i", path, "-f", "rawvideo",
                        "-pix_fmt", "yuv420p", "-fps_mode", "passthrough", "-"], capture_output=True)
    if p.returncode or p.stderr: sys.exit(f"ffmpeg: {p.stderr.decode()}")
    return p.stdout


def cases(seed, tmp):
    """Yields (label, width, height, offsets, info, before, expected) for both pictures of one stream."""
    r = random.Random(seed)
    mw, mh = r.randint(1, 6), r.randint(1, 5)
    data, offsets, infos = stream(r, mw, mh)
    path = tmp / f"{seed}.264"; path.write_bytes(data)
    size = mw * mh * 384
    # "nokey" leaves only the P picture unfiltered, so its reference is still right.
    raw, partial, full = (decode(path, s) for s in ("all", "nokey", "none"))
    if not len(raw) == len(partial) == len(full) == 2 * size: sys.exit(f"seed {seed}: unexpected decoded size")
    yield f"seed {seed} I", mw * 16, mh * 16, offsets, infos[0], raw[:size], full[:size]
    yield f"seed {seed} P", mw * 16, mh * 16, offsets, infos[1], partial[size:], full[size:]


def high_cases(seed, tmp):
    """Yields the last picture of one High stream in the same form."""
    r = random.Random(f"high {seed}")
    mw, mh = r.randint(1, 6), r.randint(1, 5)
    data, offsets, kind, info = high_stream(r, mw, mh)
    path = tmp / f"high{seed}.264"; path.write_bytes(data)
    size = mw * mh * 384
    raw, full = (decode(path, s) for s in ("all", "none"))
    if not len(raw) == len(full) == 4 * size: sys.exit(f"high seed {seed}: unexpected decoded size")
    if raw[:3 * size] != full[:3 * size]: sys.exit(f"high seed {seed}: a reference picture was filtered")
    yield f"high seed {seed} {kind}", mw * 16, mh * 16, offsets, info, raw[3 * size:], full[3 * size:]


def main():
    blood, total = pathlib.Path(sys.argv[1]).resolve(), int(sys.argv[2]) if len(sys.argv) > 2 else 200
    with tempfile.TemporaryDirectory() as t:
        tmp = pathlib.Path(t)
        shutil.copytree(PACKAGE, tmp / "deblock", ignore=shutil.ignore_patterns(".blood"))
        (tmp / "oracle/src").mkdir(parents=True)
        (tmp / "workspace.blood").write_text('Workspace { members: ["deblock", "oracle"] }\n')
        (tmp / "oracle/package.blood").write_text('Package { name: "oracle", entry: "oracle.main", deps: [Dep { name: "deblock" }] }\n')
        (tmp / "oracle/src/oracle.blood").write_text(MAIN)
        subprocess.run([blood, "check"], cwd=tmp, check=True)
        subprocess.run([blood, "build", "oracle.main", "--release", "-o", "oracle.out"], cwd=tmp, check=True)
        with ThreadPoolExecutor(4) as pool:
            every = [c for make in (cases, high_cases)
                     for group in pool.map(lambda seed: list(make(seed, tmp)), range(total)) for c in group]
        with open(tmp / "in.bin", "wb") as f:
            for _, w, h, offsets, info, before, _ in every:
                f.write(struct.pack("<5q", w, h, *offsets))
                for i in info: f.write(struct.pack("<10q", *i))
                f.write(before)
        subprocess.run([tmp / "oracle.out"], cwd=tmp, check=True)
        out, at, bad, changed = (tmp / "out.bin").read_bytes(), 0, 0, 0
        for label, w, h, offsets, _, before, want in every:
            got = out[at:at + len(want)]; at += len(want)
            changed += sum(a != b for a, b in zip(before, want))
            if got != want:
                bad += 1
                i = next(i for i, (a, b) in enumerate(zip(got, want)) if a != b)
                print(f"{label}: {w}x{h} offsets {offsets}: byte {i} is {got[i]}, ffmpeg has {want[i]}, input {before[i]}")
        print(f"{len(every) - bad}/{len(every)} pictures match ffmpeg; the filter changed {changed} samples")
        sys.exit(bad > 0 or at != len(out) or changed == 0)


if __name__ == "__main__": main()
