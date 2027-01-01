"""Check GIF files as input: every way a frame can be drawn, and the times of the frames.

Usage: python3 tests/gif_input.py out/bmpeg [CHECK]
Needs ffmpeg. The GIF files are made here, byte by byte. FFmpeg reads the same files and gives the
pictures, their number and their times.
"""
import random
import re

import old_tools as t

W, H = 34, 22
PALETTE = [(0, 0, 0), (255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0), (0, 255, 255), (255, 0, 255), (250, 250, 250)]


def lzw(pixels, depth):
    """The LZW codes of a frame, with a full table and clear codes."""
    clear, out, bits, count = 1 << depth, bytearray(), 0, 0
    table, size, last = {}, depth + 1, ()

    def put(code):
        nonlocal bits, count
        bits |= code << count
        count += size
        while count >= 8:
            out.append(bits & 255)
            bits >>= 8
            count -= 8

    def reset():
        nonlocal table, size
        table = {(i,): i for i in range(clear)}
        size = depth + 1
    reset()
    put(clear)
    used = clear + 2
    for p in pixels:
        if last + (p,) in table:
            last += (p,)
            continue
        put(table[last])
        if used < 4096:
            table[last + (p,)] = used
            if used == 1 << size and size < 12:
                size += 1
            used += 1
        else:
            put(clear)
            reset()
            used = clear + 2
        last = (p,)
    put(table[last])
    if used == 1 << size and size < 12:
        size += 1
    put(clear + 1)
    if count:
        out.append(bits & 255)
    body = b"".join(bytes([len(out[i:i + 255])]) + out[i:i + 255] for i in range(0, len(out), 255))
    return bytes([depth]) + body + b"\0"


def colours(table):
    return b"".join(bytes(c) for c in table)


def frame(delay, pixels, box=(0, 0, W, H), dispose=0, clear=None, table=None, interlaced=False, control=True):
    x, y, w, h = box
    out = b""
    if control:
        out += b"\x21\xf9\x04" + bytes([dispose << 2 | (clear is not None)]) + delay.to_bytes(2, "little") + bytes([clear or 0, 0])
    flags = (0x40 if interlaced else 0) | (0x82 if table else 0)
    out += b"\x2c" + b"".join(v.to_bytes(2, "little") for v in box) + bytes([flags]) + (colours(table) if table else b"")
    if interlaced:
        rows = [r for first, step in ((0, 8), (4, 8), (2, 4), (1, 2)) for r in range(first, h, step)]
        pixels = [p for r in rows for p in pixels[r * w:r * w + w]]
    return out + lzw(pixels, 3)


def gif(frames, back=0, size=(W, H), table=PALETTE, loop=None, end=b"\x3b"):
    out = b"GIF89a" + size[0].to_bytes(2, "little") + size[1].to_bytes(2, "little") + bytes([0xF2 if table else 0x70, back, 0])
    out += colours(table) if table else b""
    if loop is not None:
        out += b"\x21\xff\x0bNETSCAPE2.0\x03\x01" + loop.to_bytes(2, "little") + b"\0"
    return out + b"".join(frames) + end


def noise(seed, count=W * H, top=8):
    rng = random.Random(seed)
    return [rng.randrange(top) for _ in range(count)]


def plain(delays):
    return gif([frame(d, [(i % 7) + 1] * (W * H)) for i, d in enumerate(delays)])


def pictures(run, src, folder, name, *options):
    """The files a command makes as numbered PNG files, as RGBA."""
    out = folder / name
    out.mkdir(exist_ok=True)
    for old in out.iterdir():
        old.unlink()
    run("-i", src, *options, out / "p_%04d.png")
    return [t.ffmpeg("-i", p, "-pix_fmt", "rgba", "-f", "rawvideo", "-") for p in sorted(out.iterdir())]


def same_pictures(src, folder, name, *options):
    want = pictures(t.ffmpeg, src, folder, "want", *options)
    got = pictures(t.bmpeg, src, folder, "got", *options)
    assert len(got) == len(want), (name, "pictures", len(got), len(want))
    for i, (a, b) in enumerate(zip(got, want)):
        assert a == b, (name, "picture", i, sum(x != y for x, y in zip(a, b)))
    return len(want)


def check_drawing(work):
    """Disposal, transparency, palettes of their own, interlacing, small frames and frames past the edge."""
    box = (5, 3, 20, 11)
    n = box[2] * box[3]
    green = [(0, i * 30, 90) for i in range(8)]
    src = work / "a.gif"
    seen = 0
    for back in (0, 3):
        for clear in (None, 2):
            for dispose in range(4):
                files = {
                    "whole": [frame(5, noise(1), dispose=dispose, clear=clear), frame(5, noise(2), dispose=dispose, clear=2)],
                    "part": [frame(5, noise(1), clear=clear), frame(5, noise(3, n), box, dispose, clear),
                             frame(5, noise(4, 36), (20, 15, 6, 6), dispose, 1), frame(5, noise(5, n), box, 0, 4)],
                    "first small": [frame(5, noise(3, n), box, dispose, clear), frame(5, noise(4, 36), (1, 1, 6, 6), dispose, 1)],
                    "own colours": [frame(5, noise(1), dispose=dispose, clear=clear, table=green),
                                    frame(5, noise(6, n), box, dispose, 5, table=green, interlaced=True), frame(5, noise(7, n), box)],
                }
                for name, frames in files.items():
                    src.write_bytes(gif(frames, back))
                    seen += same_pictures(src, work, (name, back, clear, dispose))
    for h in (1, 2, 3, 5, 9, 22):
        src.write_bytes(gif([frame(5, noise(8, W * h), (0, 0, W, h), interlaced=True)]))
        same_pictures(src, work, ("interlaced", h))
    assert seen > 100


def check_shapes(work):
    """Files without a global palette, a loop count or an end, frames without a delay block, tiny files."""
    src = work / "a.gif"
    own = [(9, 9, i * 20) for i in range(8)]
    cases = {
        "no global palette": gif([frame(5, noise(1), table=own), frame(5, noise(2), clear=1, table=own)], table=None),
        "no control": gif([frame(5, noise(1), control=False)]),
        "loop": gif([frame(5, noise(1)), frame(5, noise(2))], loop=3),
        "no end": gif([frame(5, noise(1)), frame(5, noise(2))], end=b""),
        "comment": gif([b"\x21\xfe\x05hello\0", frame(5, noise(1))]),
        "one pixel": gif([frame(5, [3], (0, 0, 1, 1))], size=(1, 1)),
        "odd": gif([frame(5, noise(4, 35), (0, 0, 7, 5))], size=(7, 5)),
    }
    for name, data in cases.items():
        src.write_bytes(data)
        same_pictures(src, work, name)
    t.ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x96:rate=10:duration=1.5", src)
    assert same_pictures(src, work, "made by ffmpeg") == 15


TIMES = [[4] * 6, [3, 4] * 3, [10, 10, 50], [30], [5, 5, 5, 100], [2] * 20, [7, 11, 13, 9, 5], [0, 1, 1, 1, 4], [0, 0, 0],
         [100, 100], [3] * 10, [6, 7, 7] * 4, [1] * 12, [8, 8, 3], [25, 10], [3, 3, 4] * 8]


def check_times(work):
    """The rate FFmpeg guesses from the delays, and the frames it repeats to keep it."""
    src, got, want = work / "a.gif", work / "got.y4m", work / "want.y4m"
    for delays in TIMES:
        src.write_bytes(plain(delays))
        same_pictures(src, work, delays)
        got.unlink(missing_ok=True)
        t.bmpeg("-i", src, "-an", got)
        t.ffmpeg("-i", src, "-pix_fmt", "yuv420p", want)
        a, b = got.read_bytes(), want.read_bytes()
        # The header of a Y4M file gets its rate from the length of a frame in whole nanoseconds.
        rate = [int(n) / int(d) for n, d in (re.search(rb" F(\d+):(\d+)", x[:80]).groups() for x in (a, b))]
        assert abs(rate[0] / rate[1] - 1) < 1e-7, (delays, rate)
        size = len(b"FRAME\n") + W * H * 3 // 2
        assert a.count(b"FRAME\n") == b.count(b"FRAME\n"), (delays, a.count(b"FRAME\n"), b.count(b"FRAME\n"))
        for i in range(a.count(b"FRAME\n")):
            x, y = (d[len(d) - size * (i + 1) + 6:][:W * H] for d in (a, b))
            assert max(abs(p - q) for p, q in zip(x, y)) <= 1, (delays, "frame from the end", i)


def check_mp4(work):
    """An MP4 file has the frames and times of FFmpeg."""
    src, got, want = work / "a.gif", work / "got.mp4", work / "want.mp4"
    for delays in ([7, 11, 13, 9, 5], [10] * 8, [3, 4] * 3):
        src.write_bytes(plain(delays))
        got.unlink(missing_ok=True)
        t.bmpeg("-i", src, got)
        t.ffmpeg("-i", src, "-pix_fmt", "yuv420p", "-c:v", "libx264", "-bf", "0", want)
        a, b = t.frames(got), t.frames(want)
        assert len(a) == len(b), (delays, len(a), len(b))
        assert max(abs(x[0] - y[0]) for x, y in zip(a, b)) <= 1.01, (delays, a, b)


def check_windows(work):
    """`-ss`, `-t`, `-frames:v` and the fps filter."""
    src = work / "a.gif"
    for delays in ([7, 11, 13, 9, 5], [10, 10, 50], [4] * 6):
        src.write_bytes(plain(delays))
        for options in (["-ss", "0.05"], ["-t", "0.05"], ["-t", "0.15"], ["-t", "0.25"], ["-ss", "0.08", "-t", "0.1"], ["-frames:v", "2"],
                        ["-vf", "fps=12"], ["-vf", "fps=50"]):
            want = pictures(t.ffmpeg, src, work, "want", *options)
            if not want:
                continue
            got = pictures(t.bmpeg, src, work, "got", *options)
            assert len(got) == len(want), (delays, options, len(got), len(want))
            for a, b in zip(got, want):
                assert max(abs(x - y) for x, y in zip(a, b)) <= 6, (delays, options)


def check_sizes(work):
    """A GIF whose size video cannot have needs a scale filter."""
    src = work / "a.gif"
    src.write_bytes(gif([frame(5, noise(4, 35 * 21), (0, 0, 35, 21))] * 2, size=(35, 21)))
    t.bmpeg("-i", src, work / "odd.mp4", reject="scale=")
    assert not (work / "odd.mp4").exists()
    t.bmpeg("-i", src, "-vf", "scale=64:48", work / "scaled.mp4")
    assert t.streams(work / "scaled.mp4")[0]["width"] == 64
    src.write_bytes(plain([10, 10]))
    t.bmpeg("-i", src, work / "again.gif")
    assert len(t.frames(work / "again.gif")) == 2


def check_damage(work):
    """Cut and damaged files are read as far as they go or refused."""
    src, bad = work / "a.gif", work / "bad.gif"
    data = gif([frame(5, noise(i), dispose=i % 4, clear=i % 8, interlaced=i % 2 == 1) for i in range(6)], loop=0)
    src.write_bytes(data)
    kept = [t.survives(p, work / "o_%03d.png") for p in cuts(data, bad)]
    assert 0 in kept and 1 in kept
    for p in list(work.glob("o_*.png")):
        p.unlink()
    for _ in t.damage(src, bad, 60, 3):
        t.survives(bad, work / "o.y4m")
    for name, content in {"empty": b"", "text": b"GIF89a", "other": b"GIF90a" + data[6:], "none": gif([]),
                          "no size": gif([frame(5, [1], (0, 0, 1, 1))], size=(0, 5)),
                          "huge": gif([frame(5, noise(1))], size=(65535, 65535))}.items():
        bad.write_bytes(content)
        t.bmpeg("-i", bad, work / "o.y4m", reject="GIF")
        assert not (work / "o.y4m").exists(), name
    # Frames that would last for days once repeated.
    bad.write_bytes(plain([1, 65535] * 140))
    t.bmpeg("-i", bad, work / "o.y4m", reject="-t")
    t.bmpeg("-i", bad, "-frames:v", "3", work / "o.y4m")


def cuts(data, path):
    for i in range(0, 40):
        path.write_bytes(data[:len(data) * i // 40])
        for p in path.parent.glob("o_*.png"):
            p.unlink()
        yield path


if __name__ == "__main__":
    t.main([check_drawing, check_shapes, check_times, check_mp4, check_windows, check_sizes, check_damage], __doc__)
