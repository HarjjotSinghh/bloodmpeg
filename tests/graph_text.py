#!/usr/bin/env python3
"""Compare drawtext, subtitles and ass inside -filter_complex graphs with -vf and with FFmpeg.

Usage: python3 tests/graph_text.py /absolute/path/to/bmpeg
Needs ffmpeg and ffprobe on PATH.

A graph with one text filter must give exactly the pixels of the same filter in -vf. Against FFmpeg
the packet times must be equal and the PSNR must reach the stated floor, because glyph edges are
rasterized without FreeType's hinting; tests/draw_text.py and tests/ass_subtitles.py measure that.

A machine without DejaVu Sans gets a font of block letters, and the subtitles name that font, so both
programs draw with the same file there too.
"""
from pathlib import Path

import graphs
from block_font import block_font
import multi_input as base

FONTS = [p for folder in ("/usr/share/fonts", "/usr/local/share/fonts") for p in sorted(Path(folder).rglob("DejaVuSans.ttf"))]
MADE = "fonts/Blocks.ttf"  # written by `fixtures` when there is no DejaVu Sans
T = f"drawtext=fontfile={FONTS[0] if FONTS else MADE}:ft_load_flags=no_hinting:"
OURS = T.replace("ft_load_flags=no_hinting:", "")
SRT = "1\n00:00:00,100 --> 00:00:00,700\nHello, graph\n\n2\n00:00:00,500 --> 00:00:01,200\n<b>Two</b> lines\nhere\n"
FOLDER = "" if FONTS else ":fontsdir=fonts"
SUBS = "subtitles=s.srt" + ("" if FONTS else f"{FOLDER}:force_style='FontName=Blocks'")
ASS = "ass=s.ass" + FOLDER


def fixtures():
    base.make("a.mp4", 0, rate=25, seconds=1.4)
    base.make("b.mp4", 1, rate=25, seconds=1.0, bframes=2)
    base.make("t.mp4", 2, rate=25, seconds=1.0, tone=440)
    Path("s.srt").write_text(SRT)
    base.ffmpeg("-i", "s.srt", "s.ass")
    if not FONTS:
        print("no DejaVu Sans here: the text is drawn with a font of block letters")
        Path("fonts").mkdir()
        block_font(Path(MADE), "Blocks")
        Path("s.ass").write_text(Path("s.ass").read_text().replace("Arial", "Blocks"))
    Path("odd [1],2;.srt").write_text(SRT)


def both(label, args, graph, floor):
    """The graph through both programs. Only FFmpeg gets the option that turns hinting off."""
    ref, out = f"ref_{label}.mkv", f"out_{label}.mkv"
    base.ffmpeg(*args, "-filter_complex", graph, "-an", "-c:v", "ffv1", "-pix_fmt", "yuv420p", ref)
    base.convert(*args, "-filter_complex", graph.replace(T, OURS), "-an", "-c:v", "ffv1", out)
    base.differ_times(label, base.times(out), base.times(ref))
    a, b = base.pixels(out), base.pixels(ref)
    assert len(a) == len(b), (label, "length", len(a), len(b))
    level, worst = graphs.psnr(a, b)
    assert level >= floor, (label, "PSNR", round(level, 1), "below", floor, "largest error", worst)
    return level


def equal_to_vf():
    """One filter, once as a graph and once as -vf."""
    cases = {
        "time": OURS + r"text='%{pts\:hms} %{n}':fontsize=16:fontcolor=white:x=4+n:y=20+10*t",
        "box": OURS + "text='a,b;c[d]':fontsize=20:fontcolor=yellow@0.7:box=1:boxcolor=red@0.4:boxborderw=5:x=(w-tw)/2:y=(h-th)/2",
        "enable": OURS + "text=on:fontsize=30:fontcolor=white:enable='between(t,0.2,0.6)'",
        "alpha": OURS + "text=on:fontsize=30:fontcolor=white:alpha='min(1,t)':borderw=2:shadowx=3:shadowy=3",
        "srt": SUBS,
        "ass": ASS,
        "style": f"subtitles=s.srt{FOLDER}:force_style='{'' if FONTS else 'FontName=Blocks,'}FontSize=30,PrimaryColour=&H0000FFFF'",
        "name": r"subtitles='odd [1],2;.srt'" + SUBS.removeprefix("subtitles=s.srt"),
        "chain": "hflip," + OURS + "text=x:fontsize=30:fontcolor=white,fps=10,negate",
    }
    for name, spec in cases.items():
        base.convert("-i", "a.mp4", "-vf", spec, "-an", "-c:v", "ffv1", f"vf_{name}.mkv")
        base.convert("-i", "a.mp4", "-filter_complex", spec, "-an", "-c:v", "ffv1", f"fc_{name}.mkv")
        base.convert("-i", "a.mp4", "-filter_complex", f"[0:v]{spec}[v]", "-map", "[v]", "-c:v", "ffv1", f"map_{name}.mkv")
        base.differ_times(name, base.times(f"fc_{name}.mkv"), base.times(f"vf_{name}.mkv"))
        want = base.pixels(f"vf_{name}.mkv")
        assert want != base.pixels("a.mp4"), (name, "nothing was drawn")
        assert base.pixels(f"fc_{name}.mkv") == want, (name, "graph and -vf differ")
        assert base.pixels(f"map_{name}.mkv") == want, (name, "mapped graph and -vf differ")
    print(f"PASS {len(cases)} text filters give the pixels of -vf")


def against_ffmpeg():
    ab = base.inputs("a.mp4", "b.mp4")
    cases = [
        ("branches", ab, f"[0:v]{T}text=left:fontsize=30:fontcolor=white[x];[1:v]{SUBS}[y];[x][y]hstack", 30),
        ("after", ab, f"[0:v][1:v]overlay=20:10,{T}text='%{{n}}':fontsize=40:fontcolor=white:borderw=2", 30),
        ("joined", ab, f"[0:v][1:v]concat=n=2:v=1:a=0,{T}text='%{{pts}}':fontsize=20:fontcolor=white", 30),
        ("shifted", base.inputs("a.mp4"), f"[0:v]setpts=PTS+0.3/TB,{SUBS},setpts=PTS-STARTPTS", 30),
        ("slowed", base.inputs("a.mp4"), f"[0:v]setpts=2*PTS,{T}text='%{{pts}}':fontsize=20:fontcolor=white:y=t*20", 30),
        ("split", base.inputs("a.mp4"), f"[0:v]split[x][y];[x]{T}text=A:fontsize=60:fontcolor=red[p];[y]{ASS}[q];[p][q]vstack", 30),
        ("clear", ab, f"[1:v]format=yuva420p,colorchannelmixer=aa=0.3,{T}text=Solid:fontsize=40:fontcolor=white:box=1:boxcolor=blue@0.5[y];[0:v][y]overlay", 30),
        ("clear_subs", ab, f"[1:v]format=yuva420p,colorchannelmixer=aa=0.5,{SUBS}[y];[0:v][y]overlay", 30),
        ("tiled", base.inputs("a.mp4"), f"{T}text='%{{n}}':fontsize=40:fontcolor=white,select='not(mod(n,5))',tile=3x2", 30),
    ]
    levels = [both(*case) for case in cases]
    print(f"PASS {len(cases)} graphs with text against FFmpeg, PSNR at least {min(levels):.1f} dB")


def chains():
    """-vf chains that need the engine for another filter."""
    for name, spec in {"tile": f"{OURS}text='%{{n}}':fontsize=40:fontcolor=white,tile=2x2",
                       "reverse": f"reverse,{OURS}text='%{{n}}':fontsize=40:fontcolor=white"}.items():
        base.convert("-i", "a.mp4", "-vf", spec, "-an", "-c:v", "ffv1", f"cv_{name}.mkv")
        base.convert("-i", "a.mp4", "-filter_complex", spec, "-an", "-c:v", "ffv1", f"cg_{name}.mkv")
        assert base.pixels(f"cv_{name}.mkv") == base.pixels(f"cg_{name}.mkv"), name
    print("PASS text next to filters of the graph engine in -vf")


def refusals():
    cases = [
        (f"[0:v]{OURS}fontsize=10[v]", "either text or textfile"),
        ("[0:v]drawtext=fontfile=/nowhere.ttf:text=a[v]", "cannot open the font"),
        ("[0:v]subtitles=nowhere.srt[v]", "cannot open"),
        ("[0:v]subtitles[v]", "no subtitle file"),
        ("[0:v]subtitles=s.srt:enable=1[v]", "enable"),
        (f"[0:v]crop=17:17,scale=17:17,{OURS}text=a[v]", "even"),
        (f"[0:v]{OURS}text=%{{foo}}[v]", "foo"),
        ("[0:a]drawtext=text=a[v]", "bmpeg:"),
    ]
    for graph, reason in cases:
        base.refuse("-i", "t.mp4", "-filter_complex", graph, "-map", "[v]", "refused.mkv", output="refused.mkv", text=reason)
    print(f"PASS {len(cases)} refusals of text in graphs")


if __name__ == "__main__":
    graphs.fixtures = fixtures
    graphs.main((equal_to_vf, against_ffmpeg, chains, refusals))
