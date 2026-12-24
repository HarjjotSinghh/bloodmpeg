#!/usr/bin/env python3
"""Compares deblock.filter with ffmpeg on random H.264 Baseline streams.

Usage: ffmpeg_oracle.py BLOOD [CASES]

Each stream is an I_PCM picture followed by a P picture mixing 16x16 and 4x4 motion, coded and uncoded
residual, Intra16x16 and I_PCM macroblocks at varying QP. ffmpeg decodes it with and without the loop
filter, which gives the input and the expected output. Everything is built in a temporary folder.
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
                })
                b = b + 40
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


def stream(r, mw, mh):
    """Returns the bitstream, (alpha, beta, chroma) and the block info of both pictures."""
    alpha, beta, chroma = r.randint(-6, 6), r.randint(-6, 6), r.randint(-12, 12)
    if r.random() < .5: alpha, beta = r.randint(0, 6), r.randint(0, 6)
    sps = Bits(); sps.u(8, 66); sps.u(8, 0); sps.u(8, 40)
    for v in (0, 0, 2, 1): sps.ue(v)
    sps.u(1, 0); sps.ue(mw - 1); sps.ue(mh - 1); sps.u(4, 0b1100)
    pps = Bits(); pps.ue(0); pps.ue(0); pps.u(2, 0); pps.ue(0); pps.ue(0); pps.ue(0); pps.u(3, 0)
    pps.se(0); pps.se(0); pps.se(chroma); pps.u(3, 0b100)
    qp = r.choice([r.randint(0, 51), r.randint(20, 51), r.randint(28, 45)])

    def header(idr):
        b = Bits(); b.ue(0); b.ue(7 if idr else 5); b.ue(0); b.u(4, 0 if idr else 1)
        if idr: b.ue(0); b.u(2, 0)
        else: b.u(3, 0)
        b.se(qp - 26); b.ue(0); b.se(alpha); b.se(beta)
        return b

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

    first = header(True)
    for _ in range(mw * mh): first.ue(25); pcm(first)

    b, w, h = header(False), mw * 4, mh * 4
    info, count = {}, {}   # by block position: (intra, nonzero, qp, mvx, mvy) and total_coeff

    def token(x, y, coded):
        near = [count[p] for p in ((x - 1, y), (x, y - 1)) if p in count]
        nc = (sum(near) + 1) >> 1 if len(near) == 2 else sum(near)
        assert nc < 2 or nc >= 8
        b.raw(("01" if coded else "1") if nc < 2 else ("000001" if coded else "000011"))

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
                b.ue(8); b.ue(0); delta(); token(*cells[0], False)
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
            for i, c in enumerate(cells):
                coded = 0
                if cbp >> (i // 4) & 1:
                    coded = r.randint(0, 1); token(*c, coded)
                    if coded: b.u(1, r.randint(0, 1)); b.raw("1")
                count[c] = coded; info[c] = (0, coded, qp, *info[c][3:])
    grid = [info[x, y] for y in range(h) for x in range(w)]
    data = sps.nal(0x67) + pps.nal(0x68) + first.nal(0x65) + b.nal(0x61)
    return data, (alpha * 2, beta * 2, chroma), [[(1, 1, 0, 0, 0)] * (w * h), grid]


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
            every = [c for group in pool.map(lambda seed: list(cases(seed, tmp)), range(total)) for c in group]
        with open(tmp / "in.bin", "wb") as f:
            for _, w, h, offsets, info, before, _ in every:
                f.write(struct.pack("<5q", w, h, *offsets))
                for i in info: f.write(struct.pack("<5q", *i))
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
