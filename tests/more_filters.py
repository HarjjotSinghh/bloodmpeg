#!/usr/bin/env python3
"""Compare the bmpeg colour, rotation and passthrough filters with FFmpeg on decoded frames.

Usage: python3 tests/more_filters.py /absolute/path/to/bmpeg

`curves`, `colorchannelmixer` and `rotate` work on RGB or on interpolated samples in FFmpeg, so
each case states the largest error and the smallest PSNR that are accepted, and the worst values
seen are printed. `setrange`, `yadif` on progressive input and the `format` names that keep
4:2:0 samples must be byte exact.
"""
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path

binary = Path(sys.argv[1]).resolve()
work = Path(tempfile.mkdtemp(prefix="more-filters-"))
SIZES = [(34, 18), (50, 30), (98, 66), (64, 48)]


def ffmpeg(*args):
    return subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", *args],
                          check=True, capture_output=True, timeout=60).stdout


def fixture(kind, size):
    path = work / f"{kind}-{size[0]}x{size[1]}.y4m"
    if not path.exists():
        w, h = size
        source = {"testsrc2": f"testsrc2=size={w}x{h}:rate=5",
                  "smooth": f"gradients=size={w}x{h}:rate=5:c0=0x4060a0:c1=0xc09040:x0=0:y0=0:x1={w}:y1={h}:seed=3"}[kind]
        ffmpeg("-f", "lavfi", "-i", source, "-frames:v", "2", "-pix_fmt", "yuv420p", str(path))
    return path


def raw(path, vf=None):
    args = ["-filter_threads", "1", "-i", str(path)] + (["-vf", vf] if vf else [])
    return ffmpeg(*args, "-fps_mode", "passthrough", "-pix_fmt", "yuv420p", "-f", "rawvideo", "-")


def run(source, spec):
    target = work / "out.y4m"
    target.unlink(missing_ok=True)
    result = subprocess.run([binary, "-i", str(source), "-vf", spec, str(target)],
                            env={**os.environ, "PATH": "/nonexistent"}, capture_output=True, timeout=60)
    return result, target


def compare(got, want):
    assert len(got) == len(want), f"size {len(got)} != {len(want)}"
    worst = total = 0
    for a, b in zip(got, want):
        d = abs(a - b)
        worst = max(worst, d)
        total += d * d
    mse = total / max(1, len(got))
    return worst, (99.0 if mse == 0 else 10 * math.log10(255 * 255 / mse))


# (filter, max error on the smooth picture, min PSNR on the smooth picture, min PSNR on testsrc2).
# testsrc2 has saturated one-pixel edges, where chroma averaging makes single samples differ more.
CASES = [
    ("setrange=tv", 0, 99, 99), ("setrange=limited", 0, 99, 99), ("setrange=auto", 0, 99, 99),
    ("yadif=deint=interlaced", 0, 99, 99), ("yadif=0:-1:1", 0, 99, 99),
    ("format=yuv420p", 0, 99, 99), ("format=nv12", 0, 99, 99), ("format=yuva420p", 0, 99, 99),
    ("curves=preset=vintage", 4, 40, 28), ("curves=preset=lighter", 4, 40, 28),
    ("curves=darker", 4, 40, 28), ("curves=preset=increase_contrast", 4, 40, 28),
    ("curves=preset=strong_contrast", 5, 40, 28), ("curves=preset=linear_contrast", 4, 40, 28),
    ("curves=preset=medium_contrast", 4, 40, 28), ("curves=preset=negative", 4, 40, 28),
    ("curves=preset=color_negative", 5, 40, 28), ("curves=preset=cross_process", 4, 40, 28),
    ("curves=preset=none", 3, 42, 28),
    ("curves=master='0/0 0.5/0.7 1/1'", 4, 40, 28), ("curves=m='0/0.1 1/0.9':r='0/0 0.4/0.6 1/1'", 4, 40, 28),
    ("curves=all='0/0 0.5/0.4 1/1'", 4, 40, 28), ("curves=blue='0.2/0 0.8/1'", 4, 40, 28),
    ("colorchannelmixer=.3:.4:.3:0:.3:.4:.3:0:.3:.4:.3", 3, 42, 28),
    ("colorchannelmixer=.393:.769:.189:0:.349:.686:.168:0:.272:.534:.131", 4, 40, 28),
    ("colorchannelmixer=rr=0.5:gg=1.2:bb=0.8", 4, 40, 28), ("colorchannelmixer=rr=0:rb=1:br=1:bb=0", 4, 40, 28),
    ("vignette", 2, 45, 45), ("vignette=PI/4", 2, 45, 45), ("vignette=angle=PI/3:x0=w/3:y0=h/4", 2, 45, 45),
    ("vignette=mode=backward", 3, 44, 40),
    ("vignette=mode=backward:x0=0:y0=0", 3, 40, 28), ("vignette=PI/2:mode=backward:x0=0:y0=0:dither=0", 3, 40, 28),
    ("vignette=dither=0", 1, 48, 48), ("vignette=aspect=1/1", 2, 45, 45),
    ("rotate=PI/6", 2, 46, 46), ("rotate=45*PI/180", 2, 46, 46), ("rotate=a=-0.2:c=red", 2, 46, 46),
    ("rotate=0.3:c=none", 2, 46, 46), ("rotate=0.3:c=red@0.5", 2, 46, 46), ("rotate=PI/2", 2, 46, 46), ("rotate=PI", 2, 46, 46), ("rotate=0", 0, 99, 99),
    ("rotate=0.3:bilinear=0", 0, 99, 99), ("rotate=PI/6:ow=40:oh=36:c=white", 2, 46, 46),
    ("rotate=PI/2:ow=ih:oh=iw", 2, 46, 46), ("rotate=0.4:ow='2*trunc(rotw(0.4)/2)':oh='2*trunc(roth(0.4)/2)'", 2, 46, 46),
    ("fade=in:0:4:color=red", 4, 40, 28), ("fade=out:0:4:c=white", 4, 40, 28), ("fade=in:0:4:color=0x3366cc", 4, 40, 28),
]

REFUSALS = [
    "setrange=nope", "setrange=pc:tv", "yadif=9", "yadif=deint=some", "yadif=bogus=1", "format=rgb48",
    "curves=preset=nope", "curves=master='0/0 0/1'", "curves=master='0.5/0.5 0.2/1'", "curves=master='2/0'",
    "curves=master='0/0 abc'", "curves=bogus=1", "curves=interp=pchip:master='0/0 1/1'", "curves=psfile=/x.acv",
    "colorchannelmixer=rr=3", "colorchannelmixer=rr=x", "colorchannelmixer=bogus=1",
    "vignette=mode=sideways", "vignette=bogus=1", "vignette=angle=nope", "vignette=aspect=0",
    "rotate=nope", "rotate=1:ow=0", "rotate=1:ow=99999", "rotate=1:c=nosuchcolour", "rotate=1:bogus=1",
    "fade=in:color=nosuchcolour",
]


def main():
    failures, count = [], 0
    for size in SIZES:
        for spec, limit, floor, edge_floor in CASES:
            for kind in ("smooth", "testsrc2"):
                source = fixture(kind, size)
                want = raw(source, spec)
                result, target = run(source, spec)
                if result.returncode:
                    failures.append((kind, size, spec, result.stderr[-150:]))
                    continue
                worst, psnr = compare(raw(target), want)
                bad = (worst > limit or psnr < floor) if kind == "smooth" else psnr < edge_floor
                if bad:
                    failures.append((kind, size, spec, worst, round(psnr, 1)))
                count += 1
    for spec in REFUSALS:
        result, target = run(fixture("testsrc2", (50, 30)), spec)
        if result.returncode != 1 or b"bmpeg:" not in result.stderr or target.exists():
            failures.append(("refusal", spec, result.returncode, result.stderr[-150:]))
    for failure in failures:
        print("FAIL", *failure)
    assert not failures, f"{len(failures)} failures"
    print(f"PASS {count} comparisons, {len(REFUSALS)} refusals")


main()
