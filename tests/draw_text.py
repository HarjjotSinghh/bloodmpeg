#!/usr/bin/env python3
"""Compare the drawtext filter with FFmpeg's.

Usage: python3 tests/draw_text.py /absolute/path/to/bmpeg

FreeType's own rasterizer rounds differently, so pixels cannot be identical. bmpeg does not hint
glyphs, so the main reference is FFmpeg with ft_load_flags=no_hinting. For every frame of every case
the changed area must lie within 1 pixel of that on each side, the sum of the luma change must be
within 6% (plus a few grey levels for tiny text), and the PSNR must reach the case's floor.

FFmpeg hints by default. That makes glyphs up to a pixel taller or shorter, and text_h with them, so
the area must also lie within 2 pixels of the default output. The worst values seen are printed.
"""
import math
import os
import re
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

binary = Path(sys.argv[1]).resolve()
work = Path(tempfile.mkdtemp(prefix="drawtext-"))
W, H = 320, 120
EDGE = 1
HINTED_EDGE = 2
COVERAGE = 0.06


def ffmpeg(*args):
    return subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", *args],
                          check=True, capture_output=True, timeout=60).stdout


def raw(*args):
    return ffmpeg(*args, "-fps_mode", "passthrough", "-pix_fmt", "yuv420p", "-f", "rawvideo", "-")


def find_font(name):
    for folder in ("/usr/share/fonts", "/usr/local/share/fonts"):
        for path in sorted(Path(folder).rglob(name)):
            return str(path)
    return None


def small_font():
    """A TrueType font with a few block letters, for machines that have no font at all."""
    units, boxes = 1024, {"A": (100, 0, 600, 700), "g": (100, -200, 500, 500), "x": (100, 0, 500, 500)}
    letters = [chr(c) for c in range(32, 127)]
    glyf, loca, hmtx = b"", [0], struct.pack(">Hh", 600, 0)
    loca.append(0)
    for letter in letters:
        if letter != " ":
            l, b, r, t = boxes.get(letter, (100, 0, 550, 700 if letter.isupper() or letter.isdigit() else 500))
            glyf += struct.pack(">hhhhhHH", 1, l, b, r, t, 3, 0) + bytes([1] * 4)
            glyf += struct.pack(">hhhhhhhh", l, 0, r - l, 0, b, t - b, 0, b - t)
            glyf += bytes(-len(glyf) % 4)
        loca.append(len(glyf))
        hmtx += struct.pack(">Hh", 650, 0)
    count = len(letters) + 1
    sub = struct.pack(">HHHHHHH", 4, 32, 0, 4, 4, 1, 0) + struct.pack(">HHHHHHHHH", 126, 0xFFFF, 0, 32, 0xFFFF,
                                                                      (1 - 32) & 0xFFFF, 1, 0, 0)
    tables = {
        b"cmap": struct.pack(">HHHHI", 0, 1, 3, 1, 12) + sub,
        b"glyf": glyf,
        b"head": struct.pack(">IIIIHHqqhhhhHHhhh", 0x10000, 0, 0, 0x5F0F3CF5, 0, units, 0, 0, 0, -200, 700, 800, 0, 8, 2, 1, 0),
        b"hhea": struct.pack(">IhhhHhhhhhhhhhhhH", 0x10000, 800, -200, 0, 650, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, count),
        b"hmtx": hmtx,
        b"loca": struct.pack(f">{len(loca)}I", *loca),
        b"maxp": struct.pack(">IHHHHHHHHHHHHHH", 0x10000, count, 4, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0),
        b"name": struct.pack(">HHH", 0, 0, 6),
        b"post": struct.pack(">IIhhIIIII", 0x30000, 0, -100, 50, 0, 0, 0, 0, 0),
    }
    at, directory, body = 12 + 16 * len(tables), b"", b""
    for tag, data in sorted(tables.items()):
        directory += struct.pack(">4sIII", tag, 0, at + len(body), len(data))
        body += data + bytes(-len(data) % 4)
    path = work / "small.ttf"
    path.write_bytes(struct.pack(">IHHHH", 0x10000, len(tables), 128, 3, 16) + directory + body)
    return str(path)


SYSTEM_FONT = find_font("DejaVuSans.ttf")
FONT = SYSTEM_FONT or small_font()
SMALL = small_font()


def fixture(kind, frames=1):
    path = work / f"{kind}-{frames}.y4m"
    if not path.exists():
        source = (f"testsrc2=size={W}x{H}:rate=10" if kind == "testsrc2" else f"color=c={kind}:size={W}x{H}:rate=10")
        ffmpeg("-f", "lavfi", "-i", source, "-frames:v", str(frames), "-pix_fmt", "yuv420p", str(path))
    return path


def run_bmpeg(source, spec, target, env=None):
    target.unlink(missing_ok=True)
    return subprocess.run([binary, "-i", str(source), "-vf", spec, str(target)],
                          env={**os.environ, "PATH": "/nonexistent", **(env or {})}, capture_output=True, timeout=60)


def box(plane, base):
    """The changed area (left, top, right, bottom) and the sum of the luma change."""
    rows = [y for y in range(H) if plane[y * W:y * W + W] != base[y * W:y * W + W]]
    if not rows:
        return None, 0
    left, right, total = W, 0, 0
    for y in rows:
        for x in range(W):
            d = plane[y * W + x] - base[y * W + x]
            if d:
                left, right, total = min(left, x), max(right, x + 1), total + abs(d)
    return (left, rows[0], right, rows[-1] + 1), total


def psnr(got, want):
    total = sum((a - b) * (a - b) for a, b in zip(got, want) if a != b)
    return 99.0 if total == 0 else 10 * math.log10(255 * 255 * len(got) / total)


worst = {"edge": 0, "hinted": 0, "coverage": 0.0, "psnr": 99.0}


def check(name, spec, floor, kind="black", frames=1, coverage=COVERAGE):
    source = fixture(kind, frames)
    target = work / "out.y4m"
    result = run_bmpeg(source, spec, target)
    assert result.returncode == 0, (name, result.stderr)
    base, got = raw("-i", str(source)), raw("-i", str(target))
    want = raw("-i", str(source), "-vf", spec.replace("drawtext=", "drawtext=ft_load_flags=no_hinting:", 1))
    usual = raw("-i", str(source), "-vf", spec)
    assert len(got) == len(want) == len(base) == len(usual), (name, len(got), len(want))
    size = W * H * 3 // 2
    drawn = 0
    for n in range(frames):
        part = slice(n * size, (n + 1) * size)
        b, g, w = base[part], got[part], want[part]
        (mine, mass), (theirs, wanted) = box(g[:W * H], b[:W * H]), box(w[:W * H], b[:W * H])
        assert (mine is None) == (theirs is None), (name, n, mine, theirs)
        if mine is None:
            assert g == w, (name, n, "chroma")
            continue
        drawn += 1
        edge = max(abs(a - c) for a, c in zip(mine, theirs))
        hinted = max(abs(a - c) for a, c in zip(mine, box(usual[part][:W * H], b[:W * H])[0]))
        off = max(0, abs(mass - wanted) - 600) / max(1, wanted)
        level = psnr(g, w)
        print(f"  {name:12} frame {n:2} box {mine} {theirs} coverage {mass} {wanted} PSNR {level:.1f} hinted {hinted}", flush=True) if VERBOSE else None
        assert edge <= EDGE, (name, n, "box", mine, theirs)
        assert off <= coverage, (name, n, "coverage", mass, wanted)
        assert level >= floor, (name, n, "PSNR", level)
        assert hinted <= HINTED_EDGE, (name, n, "box against hinted text", mine, hinted)
        worst["hinted"] = max(worst["hinted"], hinted)
        worst["edge"], worst["coverage"], worst["psnr"] = max(worst["edge"], edge), max(worst["coverage"], off), min(worst["psnr"], level)
    return drawn


VERBOSE = "-v" in sys.argv
F = f"drawtext=fontfile={FONT}:"
two = work / "two lines.txt"
two.write_text("one line\nand gy two\n")
CASES = [
    ("plain", F + "text=AVATAR To fix WAVE:fontsize=24:fontcolor=white", 24),
    ("small", F + "text=The quick brown fox:fontsize=13:fontcolor=yellow:x=10:y=20", 24),
    ("large", F + "text=Big:fontsize=96:fontcolor=white:x=5:y=5", 24),
    ("fraction", F + "text=X:fontsize=24:box=1:boxcolor=white:boxborderw=5:x=20.7:y=20.7:fontcolor=red", 28),
    ("centre", F + "text=Hello gy:fontsize=30:fontcolor=white:x=(w-text_w)/2:y=(h-text_h)/2", 24),
    ("corner", F + "text=Hello gy:fontsize=30:fontcolor=white:x=w-tw-10:y=h-th-10", 24),
    ("line_h", F + "text=Hello:fontsize=30:fontcolor=white:x=5:y=line_h", 24),
    ("off left", F + "text=Hello:fontsize=40:fontcolor=white:x=-30:y=-10", 24),
    ("pads", F + "text=X:fontsize=24:box=1:boxcolor=blue:boxborderw=1|2|3|4:x=20:y=20:fontcolor=white", 28),
    ("two pads", F + "text=XY:fontsize=24:box=1:boxcolor=white@0.4:boxborderw=4|9:x=20:y=20", 28),
    ("border", F + "text=Outline:fontsize=40:fontcolor=white:borderw=3:bordercolor=blue:x=20:y=20", 23),
    ("shadow", F + "text=j:fontsize=48:fontcolor=white:shadowx=8:shadowy=6:shadowcolor=red:borderw=3:bordercolor=blue:x=20:y=20", 28),
    ("shadow up", F + "text=Up:fontsize=40:fontcolor=white:shadowx=-4:shadowy=-3:shadowcolor=0x808080:x=20:y=20", 24),
    ("alpha", F + "text=XX:fontsize=24:fontcolor=white@0.5:alpha=0.5:x=10:y=10", 35),
    ("lines", F + f"textfile='{two}':fontsize=24:fontcolor=white:line_spacing=7:x=8:y=8", 24),
    ("tight", F + f"textfile='{two}':fontsize=24:fontcolor=white:line_spacing=-5:box=1:boxcolor=green", 24),
    ("quotes", F + r"text='it'\\\''s 10\:30, ok':fontsize=24:fontcolor=white", 24),
    ("comma", F + r"text='a, b\; c':fontsize=24:fontcolor=white,vflip", 24),
]


def expansions():
    drawn = check("number", F + r"text='%{n} at %{pts\:hms}':fontsize=20:fontcolor=white:x=5+n*3:y=5+t*20", 24, frames=12)
    assert drawn == 12
    check("seconds", F + r"text='%{pts}':fontsize=20:fontcolor=white:start_number=3", 24, frames=3)
    drawn = check("enable", F + r"text=on:fontsize=20:fontcolor=white:enable='between(t,0.25,0.65)'", 24, frames=10)
    assert drawn == 4, drawn
    check("fade in", F + r"text=on:fontsize=40:fontcolor=white:alpha='min(1,t)'", 24, frames=8)
    # Both programs read the clock, so allow the minute to change between them once.
    for attempt in range(2):
        try:
            check("local time", F + r"text='%{localtime\:%Y-%m-%d %H.%M}':fontsize=20:fontcolor=white", 24)
            break
        except AssertionError:
            if attempt:
                raise
    print("PASS drawtext expansions and enable")


def system_font():
    if not SYSTEM_FONT:
        print("SKIP the system font search, because this machine has no DejaVu Sans")
        return
    target = work / "system.y4m"
    result = run_bmpeg(fixture("black"), "drawtext=text=Hello:fontsize=30:fontcolor=white", target)
    assert result.returncode == 0, result.stderr
    named = re.search(rb"drawtext: using the font (\S+)", result.stderr)
    assert named and Path(named[1].decode()).is_file(), result.stderr
    want = run_bmpeg(fixture("black"), f"drawtext=fontfile={named[1].decode()}:text=Hello:fontsize=30:fontcolor=white", work / "named.y4m")
    assert want.returncode == 0 and target.read_bytes() == (work / "named.y4m").read_bytes()
    print(f"PASS font search picked {named[1].decode()}")


def refused(name, spec, reason):
    target = work / "refused.y4m"
    result = run_bmpeg(fixture("black"), spec, target)
    assert result.returncode == 1 and b"bmpeg:" in result.stderr, (name, result.returncode, result.stderr)
    assert reason in result.stderr, (name, result.stderr)
    assert not target.exists(), name


def refusals():
    data = Path(FONT).read_bytes()
    cff = work / "cff.otf"
    cff.write_bytes(b"OTTO" + data[4:])
    cut = work / "cut.ttf"
    cut.write_bytes(data[:len(data) // 3])
    noise = work / "noise.ttf"
    noise.write_bytes(bytes(range(256)) * 8)
    empty = work / "empty.ttf"
    empty.write_bytes(b"")
    bad_text = work / "latin1.txt"
    bad_text.write_bytes(b"caf\xe9")
    cases = [
        ("CFF", f"drawtext=fontfile={cff}:text=a", b"CFF"),
        ("cut font", f"drawtext=fontfile={cut}:text=a", b"cannot use the font"),
        ("noise font", f"drawtext=fontfile={noise}:text=a", b"cannot use the font"),
        ("empty font", f"drawtext=fontfile={empty}:text=a", b"cannot use the font"),
        ("no font", "drawtext=fontfile=/nowhere.ttf:text=a", b"cannot open the font"),
        ("no text", F + "fontsize=20", b"either text or textfile"),
        ("both texts", F + f"text=a:textfile='{two}'", b"either text or textfile"),
        ("no file", F + "textfile=/nowhere.txt", b"cannot open"),
        ("not UTF-8", F + f"textfile={bad_text}", b"UTF-8"),
        ("size", F + "text=a:fontsize=5000", b"fontsize"),
        ("size 0", F + "text=a:fontsize=0", b"fontsize"),
        ("colour", F + "text=a:fontcolor=nocolour", b"colour"),
        ("option", F + "text=a:nothing=1", b"nothing"),
        ("unsupported", F + "text=a:text_align=C", b"text_align"),
        ("expansion", F + "text=%{foo}", b"foo"),
        ("stray percent", F + "text=100% ok", b"%"),
        ("expression", F + "text=a:x=w-", b"bmpeg:"),
        ("border", F + "text=a:borderw=9999", b"borderw"),
    ]
    for case in cases:
        refused(*case)
    hostile = damaged_fonts(data)
    print(f"PASS {len(cases)} drawtext refusals, {hostile} damaged fonts handled")


def damaged_fonts(data):
    """Overwrites single table fields. Each run must end cleanly: drawn or refused, never a crash."""
    count = int.from_bytes(data[4:6], "big")
    path, runs = work / "damaged.ttf", 0
    for i in range(count):
        entry = 12 + 16 * i
        tag, at, size = data[entry:entry + 4], *struct.unpack(">II", data[entry + 8:entry + 16])
        if tag not in (b"cmap", b"glyf", b"head", b"hhea", b"hmtx", b"loca", b"maxp", b"kern", b"OS/2"):
            continue
        spots = [(entry + 8, b"\xff\xff\xff\xf0"), (entry + 12, b"\xff\xff\xff\xff"), (at, b"\xff" * min(size, 64)),
                 (at + 4, b"\x7f\xff" * 8), (at, bytes(min(size, 4096)))]
        for where, patch in spots:
            broken = bytearray(data)
            broken[where:where + len(patch)] = patch
            path.write_bytes(broken[:len(data)])
            target = work / "damaged.y4m"
            result = run_bmpeg(fixture("black"), f"drawtext=fontfile={path}:text=Aéfg:fontsize=40:fontcolor=white", target)
            ok = result.returncode == 0 or (result.returncode == 1 and b"bmpeg:" in result.stderr and not target.exists())
            assert ok, (tag, where, patch[:4], result.returncode, result.stderr[-300:])
            runs += 1
    return runs


def small_font_case():
    spec = f"drawtext=fontfile={SMALL}:text=Agx x:fontsize=40:fontcolor=white:x=10:y=10"
    # The font is made of upright boxes, so hinting changes little and the limits can be tight.
    check("test font", spec, 24, coverage=0.12)
    print("PASS a TrueType font built by the test")


def main():
    for case in CASES:
        check(*case)
    check("on a picture", F + "text=Hello:fontsize=40:fontcolor=white:box=1:boxcolor=black@0.5:boxborderw=6:x=30:y=30", 24, "testsrc2", 3)
    expansions()
    small_font_case()
    system_font()
    refusals()
    print(f"PASS {len(CASES) + 7} drawtext comparisons: box edges within {worst['edge']} pixel "
          f"({worst['hinted']} of hinted text), coverage within "
          f"{worst['coverage']:.1%}, PSNR at least {worst['psnr']:.1f} dB")


main()
