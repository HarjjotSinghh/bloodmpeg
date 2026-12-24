#!/usr/bin/env python3
"""Compares high8.predict and high8.add with ffmpeg on random H.264 High profile streams.

Usage: ffmpeg_oracle.py BLOOD [CASES]

Each stream is one CAVLC I picture that mixes I_PCM macroblocks with 8x8 intra macroblocks of random mode,
residual and QP, without the loop filter. The Blood program gets the I_PCM samples, noise everywhere else and
the block list, and must rebuild the luma plane that ffmpeg decodes. The CAVLC code tables are read from the
cavlc package next to this one. Everything is built in a temporary folder.
"""
import collections, pathlib, random, re, shutil, struct, subprocess, sys, tempfile
from concurrent.futures import ThreadPoolExecutor

PACKAGE = pathlib.Path(__file__).resolve().parent.parent
MAIN = """namespace oracle

fn int(d: [u8], mut at: u64) -> i64 {
    let v: u32 = 0
    for i in 0..4u64 { v = v | (d[at + i].to_u32() << (i * 8).to_u32()) }
    at += 4
    v.to_i64() - 1000000
}

pub fn main() fails { std.sys.IoError, high8.Error } {
    provide { std.sys.Host } {
        let d = std.sys.Fs.read("in.bin")?
        let out: Vec<u8> = []
        let at: u64 = 0
        while at < d.len() {
            let w = int(d, mut at).to_u64()
            let h = int(d, mut at).to_u64()
            let blocks = int(d, mut at)
            let px = d.slice(at, at + w * h)
            at += w * h
            for _ in 0..blocks {
                let x = int(d, mut at).to_u64()
                let y = int(d, mut at).to_u64()
                let mode = int(d, mut at).to_u64()
                let qp = int(d, mut at)
                let coded = int(d, mut at) != 0
                high8.predict(mut px, w, x, y, mode)?
                if coded {
                    let scan: Vec<i64> = []
                    for _ in 0..64 { scan.push(int(d, mut at)) }
                    high8.add(mut px, w, y * w + x, scan, qp)?
                }
            }
            for v in px { out.push(v) }
        }
        std.sys.Fs.write("out.bin", out)?
    }
}
"""


def tables():
    """Reads the code tables of the cavlc package as bit strings."""
    text = re.sub(r"//.*", "", (PACKAGE.parent / "cavlc/src/tables.blood").read_text())
    def table(name):
        body = re.search(rf"const {name}: [^=]*= \[(.*?)\n\]", text, re.S)[1]
        return [bin(int(v.replace("_", ""), 0))[3:] for v in re.findall(r"\b0b[01_]+|\b0\b", body)]
    def rows(name, n):
        flat = table(name)
        return [flat[i:i + n] for i in range(0, len(flat), n)]
    return [table(f"TOKEN_{n}") for n in (0, 2, 4)], rows("ZEROS", 16), rows("RUNS", 15)


TOKENS, ZEROS, RUNS = tables()
assert [len(t) for t in TOKENS] == [62] * 3 and len(ZEROS) == 15 and len(RUNS) == 7

# coded_block_pattern to code number for intra macroblocks, luma bits only.
CBP = {15: 2, 0: 3, 7: 8, 11: 9, 13: 10, 14: 11, 3: 17, 5: 18, 10: 19, 12: 20, 1: 29, 2: 30, 4: 31, 8: 32}
# Largest scaling factor for each qp % 6. It only bounds the size of random residuals.
LARGEST = (32, 35, 42, 45, 51, 58)


class Bits:
    def __init__(self): self.s = []
    def u(self, n, v): self.s.append(format(v, f"0{n}b") if n else "")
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


def residual(b, coeff, nc):
    """Codes 16 levels with CAVLC and returns how many are not zero."""
    at = [i for i, v in enumerate(coeff) if v]
    total, levels = len(at), [coeff[i] for i in reversed(at)]
    ones = 0
    while ones < min(3, total) and abs(levels[ones]) == 1: ones += 1
    if nc >= 8: b.u(6, (total - 1) * 4 + ones if total else 3)
    else:
        index = 0 if not total else 1 + ones if total == 1 else 3 + ones if total == 2 else 6 + (total - 3) * 4 + ones
        b.raw(TOKENS[0 if nc < 2 else 1 if nc < 4 else 2][index])
    if not total: return 0
    for v in levels[:ones]: b.u(1, v < 0)
    size = 1 if total > 10 and ones < 3 else 0
    for i, v in enumerate(levels[ones:]):
        code = 2 * abs(v) - 2 + (v < 0) - (2 if i == 0 and ones < 3 else 0)
        if size == 0 and 14 <= code < 30: b.u(15, 1); b.u(4, code - 14)
        elif code < (14 if size == 0 else 15 << size): b.u((code >> size) + 1, 1); b.u(size, code & (1 << size) - 1)
        else:
            rest = code - (30 if size == 0 else 15 << size); assert rest < 4096
            b.u(16, 1); b.u(12, rest)
        size = max(size, 1)
        if abs(v) > 3 << (size - 1) and size < 6: size += 1
    left = at[-1] + 1 - total
    if total < 16: b.raw(ZEROS[total - 1][left])
    for i in range(total - 1, 0, -1):
        if not left: break
        run = at[i] - at[i - 1] - 1
        b.raw(RUNS[min(left, 7) - 1][run]); left -= run
    return total


def levels(r, qp):
    """64 random levels in zigzag order, small enough that every intermediate value fits in 16 bits."""
    step = LARGEST[qp % 6] * 2 ** (qp / 6 - 2)
    room = r.choice([200, 1500, 5000, 13000]) / step
    spread = r.choice([1, 4, 16, 64])
    out = [0] * 64
    for _ in range(r.choice([1, 2, 5, 20, 64, 200])):
        most = int(min(room, 1500))
        if most < 1: break
        v = r.randint(1, most) if r.random() < .3 else 1
        i = r.randrange(spread); room -= v
        out[i] += r.choice((-v, v))
    if not any(out): out[r.randrange(64)] = r.choice((-1, 1))
    return out


def stream(r, mw, mh, seen):
    """Returns the bitstream, the starting plane and the blocks (x, y, mode, qp, levels or None)."""
    sps = Bits(); sps.u(8, 100); sps.u(8, 0); sps.u(8, 40)
    for v in (0, 1, 0, 0): sps.ue(v)          # id, 4:2:0, 8-bit luma and chroma
    sps.u(2, 0)                               # no lossless bypass, flat scaling lists
    for v in (0, 2, 1): sps.ue(v)
    sps.u(1, 0); sps.ue(mw - 1); sps.ue(mh - 1); sps.u(4, 0b1100)
    pps = Bits(); pps.ue(0); pps.ue(0); pps.u(2, 0); pps.ue(0); pps.ue(0); pps.ue(0); pps.u(3, 0)
    pps.se(0); pps.se(0); pps.se(0); pps.u(3, 0b100)
    pps.u(2, 0b10); pps.se(0)                 # 8x8 transform allowed, flat scaling lists

    qp = r.choice([r.randint(0, 51), r.randint(0, 12), r.randint(20, 40)])
    b = Bits(); b.ue(0); b.ue(7); b.ue(0); b.u(4, 0); b.ue(0); b.u(2, 0); b.se(qp - 26); b.ue(1)

    w, h = mw * 16, mh * 16
    plane = bytearray(r.randrange(256) for _ in range(w * h))
    pcm_rate, hard = r.choice([.05, .3, .6]), r.random() < .3
    count, modes, blocks = {}, {}, []         # by 4x4 and by 8x8 position
    for my in range(mh):
        for mx in range(mw):
            if r.random() < pcm_rate:
                b.ue(25); b.align()
                for n in (16, 8, 8):
                    for y in range(n):
                        for x in range(n):
                            v = r.choice((1, 254)) if hard else r.randint(1, 254)
                            b.u(8, v)
                            if n == 16: plane[(my * 16 + y) * w + mx * 16 + x] = v
                for i in range(16): count[mx * 4 + i % 4, my * 4 + i // 4] = 16
                for i in range(4): modes[mx * 2 + i % 2, my * 2 + i // 2] = 2
                continue
            b.ue(0); b.u(1, 1)
            cells = [(mx * 2 + i % 2, my * 2 + i // 2) for i in range(4)]
            for bx, by in cells:
                allowed = [2] + [0, 3, 7] * (by > 0) + [1, 8] * (bx > 0) + [4, 5, 6] * (bx > 0 and by > 0)
                mode = r.choice(allowed)
                near = [modes.get((bx - 1, by)), modes.get((bx, by - 1))]
                guess = 2 if None in near else min(near)
                if mode == guess: b.u(1, 1)
                else: b.u(1, 0); b.u(3, mode - (mode > guess))
                modes[bx, by] = mode
                right = by > 0 and bx + 1 < mw * 2 and (by % 2 == 0 or bx % 2 == 0)
                seen[mode, bx > 0, by > 0, right] += 1
            b.ue(0)
            cbp = r.choice([0, 15, *CBP]); b.ue(CBP[cbp])
            if cbp:
                d = r.choice([0, 0, r.randint(-4, 4), r.randint(-26, 25)])
                b.se(d); qp = (qp + d) % 52
            for i, (bx, by) in enumerate(cells):
                scan = levels(r, qp) if cbp >> i & 1 else None
                blocks.append((bx * 8, by * 8, modes[bx, by], qp, scan))
                for k in range(4):
                    x, y = bx * 2 + k % 2, by * 2 + k // 2
                    near = [count[p] for p in ((x - 1, y), (x, y - 1)) if p in count]
                    nc = (sum(near) + 1) >> 1 if len(near) == 2 else sum(near)
                    count[x, y] = residual(b, scan[k::4], nc) if scan else 0
    return sps.nal(0x67) + pps.nal(0x68) + b.nal(0x65), bytes(plane), blocks


def case(seed, tmp):
    r, seen = random.Random(seed), collections.Counter()
    mw, mh = r.randint(1, 6), r.randint(1, 5)
    data, plane, blocks = stream(r, mw, mh, seen)
    path = tmp / f"{seed}.264"; path.write_bytes(data)
    p = subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", path, "-f", "rawvideo", "-pix_fmt", "yuv420p",
                        "-fps_mode", "passthrough", "-"], capture_output=True)
    if p.returncode or p.stderr: sys.exit(f"seed {seed}: ffmpeg: {p.stderr.decode()}")
    if len(p.stdout) != mw * mh * 384: sys.exit(f"seed {seed}: unexpected decoded size")
    return seed, mw * 16, mh * 16, plane, blocks, p.stdout[:mw * mh * 256], seen


def main():
    blood, total = pathlib.Path(sys.argv[1]).resolve(), int(sys.argv[2]) if len(sys.argv) > 2 else 300
    with tempfile.TemporaryDirectory() as t:
        tmp = pathlib.Path(t)
        shutil.copytree(PACKAGE, tmp / "high8", ignore=shutil.ignore_patterns(".blood"))
        (tmp / "oracle/src").mkdir(parents=True)
        (tmp / "workspace.blood").write_text('Workspace { members: ["high8", "oracle"] }\n')
        (tmp / "oracle/package.blood").write_text('Package { name: "oracle", entry: "oracle.main", deps: [Dep { name: "high8" }] }\n')
        (tmp / "oracle/src/oracle.blood").write_text(MAIN)
        subprocess.run([blood, "check"], cwd=tmp, check=True)
        subprocess.run([blood, "build", "oracle.main", "--release", "-o", "oracle.out"], cwd=tmp, check=True)
        with ThreadPoolExecutor(4) as pool: every = list(pool.map(lambda seed: case(seed, tmp), range(total)))
        ints = lambda *v: struct.pack(f"<{len(v)}I", *(i + 1000000 for i in v))
        with open(tmp / "in.bin", "wb") as f:
            for _, w, h, plane, blocks, _, _ in every:
                f.write(ints(w, h, len(blocks)) + plane)
                for x, y, mode, qp, scan in blocks: f.write(ints(x, y, mode, qp, scan is not None, *(scan or [])))
        subprocess.run([tmp / "oracle.out"], cwd=tmp, check=True)
        out, at, bad, seen, coded = (tmp / "out.bin").read_bytes(), 0, 0, collections.Counter(), collections.Counter()
        for seed, w, h, _, blocks, want, cover in every:
            got = out[at:at + w * h]; at += w * h
            seen += cover
            coded.update(qp for *_, qp, scan in blocks if scan)
            if got != want:
                bad += 1
                x, y, mode, qp, scan = next(b for b in blocks if any(
                    got[i:i + 8] != want[i:i + 8] for i in range(b[1] * w + b[0], (b[1] + 8) * w + b[0], w)))
                print(f"seed {seed}: {w}x{h}: first wrong block at {x},{y} mode {mode} qp {qp} coded {scan is not None}")
        blocks = sum(seen.values())
        print(f"{len(every) - bad}/{len(every)} pictures match ffmpeg: {blocks} blocks, {sum(coded.values())} with "
              f"residual, {len(coded)}/52 QPs, {len(seen)} mode and neighbour combinations")
        # A block in the first column always sees above right. That leaves 5 neighbour combinations for DC, 3 for
        # the modes that need one side and 2 for the modes that need both.
        full = len(seen) == 5 + 5 * 3 + 3 * 2 and len(coded) == 52
        if not full: print("coverage is incomplete, run more cases")
        sys.exit(bad > 0 or at != len(out) or not full)


if __name__ == "__main__": main()
