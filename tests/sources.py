"""Compare the sources color, nullsrc, smptebars, pal75bars, pal100bars, testsrc and testsrc2 with FFmpeg, as inputs
(`-f lavfi -i`) and at the start of filter graphs.

Usage: python3 tests/sources.py /absolute/path/to/bmpeg
Both programs write FFV1 in MKV, and times and pixels must be equal. On processors other than x86 the
cases that scale or start in RGB may be 1 away: see SCALED in graphs.py.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import graphs
from graphs import base, i, table

# Made in RGB or scaled: see SCALED in graphs.py.
ROUNDED = ("test", "test_small", "test_wide", "test_digits", "test_tall", "ends", "skip", "format", "chain")
# The chroma of a crossfade is scaled up and down, and on processors other than x86 both can add up.
FADED = {} if graphs.SAME_ROUNDING else {"chroma": 1}

SOURCES = [
    ("color", "color=d=1"), ("color_red", "color=c=red:s=64x48:r=10:d=1"), ("color_code", "color=0x336699:64x48:30:0.5"),
    ("pal75", "pal75bars=s=64x48:r=10:d=0.3"), ("pal75_narrow", "pal75bars=s=34x32:d=0.2"),
    ("pal100", "pal100bars=s=638x360:d=0.2"), ("pal100_small", "pal100bars=s=18x32:d=0.2"),
    ("bars", "smptebars=d=0.4"), ("bars_small", "smptebars=s=64x48:d=0.4"), ("bars_wide", "smptebars=s=638x360:d=0.2"),
    ("test", "testsrc=d=2"), ("test_small", "testsrc=s=64x48:r=10:d=3"), ("test_wide", "testsrc=s=640x360:r=30000/1001:d=1.2"),
    ("test_digits", "testsrc=s=320x180:r=30:d=1.5:n=3"), ("test_tall", "testsrc=size=180x320:rate=50:duration=0.7"),
    ("motion", "testsrc2=d=2"), ("motion_small", "testsrc2=s=64x48:r=10:d=3"), ("motion_wide", "testsrc2=s=640x360:r=30000/1001:d=1.2"),
    ("motion_tall", "testsrc2=s=182x320:r=60:d=1.5"), ("motion_named", "testsrc2=size=hd720:rate=ntsc:duration=0.2"),
]


def both(label, args, extra=()):
    """The same command through both programs."""
    ref, out = f"ref_{label}.mkv", f"out_{label}.mkv"
    base.ffmpeg(*args, *extra, "-c:v", "ffv1", "-pix_fmt", "yuv420p", ref)
    base.convert(*args, *extra, "-c:v", "ffv1", out)
    if label in ROUNDED and not graphs.SAME_ROUNDING:
        graphs.near_chroma(label, out, ref, 0)
    else:
        base.same_video(label, out, ref)
    assert len(base.times(ref)) > 0, (label, "FFmpeg wrote no frames")


def lavfi(*specs):
    return [part for spec in specs for part in ("-f", "lavfi", "-i", spec)]


def every(title, cases):
    """Run every case even when one fails."""
    bad = []
    for label, args, extra in cases:
        if graphs.ONLY and graphs.ONLY not in label:
            continue
        try:
            both(label, args, extra)
        except Exception as problem:
            bad.append(label)
            print("FAIL", label, str(problem)[:400], flush=True)
    assert not bad, (title, len(bad), "of", len(cases), "failed", bad)
    print(f"PASS {len(cases)} {title}", flush=True)


def inputs():
    every("sources as inputs", [(name, lavfi(spec), ()) for name, spec in SOURCES]
          + [("cut", lavfi("testsrc2=s=160x96"), ("-t", "0.7")), ("ends", lavfi("testsrc=s=160x96:r=30"), ("-frames:v", "7")),
             ("front", ["-t", "0.5", *lavfi("testsrc2=s=160x96")], ()), ("later", ["-ss", "0.4", *lavfi("testsrc2=s=160x96:d=1")], ()),
             ("skip", lavfi("testsrc=s=160x96:d=1"), ("-ss", "0.4")), ("format", lavfi("testsrc=s=160x96:d=1,format=yuv420p"), ()),
             ("chain", lavfi("testsrc2=s=160x96:d=1,format=yuv420p"), ("-vf", "hflip,scale=128:64"))])


def graph():
    films = i("a.mp4")
    table("graphs with sources", [
        ("alone", [], "testsrc2=s=160x96:d=1"), ("named", [], "testsrc=s=160x96:d=1[v]", {"extra": ("-map", "[v]"), **graphs.SCALED}),
        ("under", films, "color=c=blue:s=200x120:r=25:d=1.6[bg];[bg][0:v]overlay=20:12"),
        ("veil", films, "color=c=red@0.5:s=80x48:r=25:d=1.6,format=yuva420p[top];[0:v][top]overlay=20:12"),
        ("join", films, "testsrc2=s=160x96:d=1,setsar=1[b];[0:v]setsar=1[a];[a][b]concat=n=2:v=1:a=0"),
        ("stack", lavfi("testsrc=s=160x96:d=1,format=yuv420p", "testsrc2=s=160x96:d=1,format=yuv420p"), "[0:v][1:v]hstack", graphs.SCALED),
        ("pair", [], "testsrc=s=160x96:d=1,format=yuv420p[a];smptebars=s=160x96:d=1,format=yuv420p[b];[a][b]vstack", graphs.SCALED),
        ("blend", [], "testsrc2=s=160x96:d=1,format=yuv420p[a];smptebars=s=160x96:d=1,format=yuv420p[b];[a][b]blend=all_mode=multiply"),
        ("fade", [], "testsrc2=s=160x96:d=1,format=yuv420p[a];color=s=160x96:d=1,format=yuv420p[b];[a][b]xfade=duration=0.4:offset=0.4", FADED),
        ("drawn", [], "nullsrc=s=64x48:d=0.4,geq=lum=X+Y:cb=128:cr=128+N"),
        ("trimmed", [], "testsrc2=s=160x96,trim=duration=0.5"),
    ])


def refusals():
    bad = ["pal75bars=c=red:d=1", "pal100bars=s=12x12:d=1", "nosuch=d=1", "testsrc=s=161x96:d=1", "testsrc=s=8x8:d=1", "testsrc=s=5000x96:d=1", "testsrc=s=x:d=1", "testsrc=r=0:d=1",
           "testsrc=r=x:d=1", "testsrc=d=0", "testsrc=n=18:d=1", "testsrc=bogus=1:d=1", "color=c=nosuch:d=1", "testsrc2=alpha=128:d=1",
           "color=sar=2:d=1", "testsrc=d=100000", "testsrc=d=1,hflip", ""]
    for spec in bad:
        base.refuse(*lavfi(spec), "bad.mkv", output="bad.mkv")
    base.refuse(*lavfi("testsrc2"), "bad.mkv", output="bad.mkv", text="never ends")
    base.refuse("-loop", "1", *lavfi("testsrc2=d=1"), "bad.mkv", output="bad.mkv")
    base.refuse("-framerate", "10", *lavfi("testsrc2=d=1"), "bad.mkv", output="bad.mkv")
    base.refuse("-filter_complex", "nosuch=d=1", "bad.mkv", output="bad.mkv")
    print(f"PASS {len(bad) + 4} wrong sources are refused", flush=True)


if __name__ == "__main__":
    graphs.main((inputs, graph, refusals))
