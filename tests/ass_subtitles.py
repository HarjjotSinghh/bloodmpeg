#!/usr/bin/env python3
"""Compare ASS conversion and the subtitles filter with FFmpeg.

Usage: python3 tests/ass_subtitles.py /absolute/path/to/bmpeg

Conversion between SRT, WebVTT and ASS must give FFmpeg's text byte for byte, apart from the script's
comment lines and the hour that FFmpeg leaves out of WebVTT times.

libass uses its own rasterizer and outliner, so burned-in pixels cannot be identical. For every
event block the changed area must lie within 1 pixel of FFmpeg's on each side, the sum of the luma
change must be within 6% (plus a few grey levels), and the PSNR of the frame must be at
least 30 dB. The worst values seen are printed.
"""
import math
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

binary = Path(sys.argv[1]).resolve()
work = Path(tempfile.mkdtemp(prefix="ass-"))
VERBOSE = "-v" in sys.argv
EDGE = 1
COVERAGE = 0.06
FONT = next((p for f in ("/usr/share/fonts", "/usr/local/share/fonts") for p in Path(f).rglob("DejaVuSans.ttf")), None)


def ffmpeg(*args):
    return subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-y", *map(str, args)],
                          check=True, capture_output=True, timeout=60).stdout


def bmpeg(*args):
    return subprocess.run([binary, *map(str, args)], env={**os.environ, "PATH": "/nonexistent"},
                          capture_output=True, timeout=60)


# ---- conversion ----

SRT = """1
00:00:01,005 --> 00:00:02,994
Hello <i>world</i>, {plain} \\N back
second <b>bold <u>both</u></b> line

2
00:00:03,999 --> 00:00:04,000 X1:10 X2:20 Y1:5 Y2:9
<font color="#ff0000">red</font> <font color="blue" size="20" face="Arial">blue</font> <s>x</s>

3
00:00:05,000 --> 00:00:06,000
{\\an8}top <font color=yellow>a <font color=red>b</font> c</font> &amp; &lt;i> <unknown>x</unknown>

4
00:00:07,000 --> 01:10:08,015
<i>unclosed
{\\i1}ass{\\i0} \u65e5\u672c, a < b > c

5
00:00:09,000 --> 00:00:10,000
{\\an8\\pos(3,4)}p{\\b1}q <br>r <br/>s

6
00:00:11,000 --> 00:00:12,000
</i>stray <I>Upper</I> <font size=30>big</font> <font face=Foo>f</font>
"""

VTT = """WEBVTT - title

STYLE
::cue { color: red }

NOTE hi

id1
00:01.005 --> 00:02.995 align:start line:10%
Hello <i>world</i> <b>b</b> <u>u</u> {x} \\N
<v Bob>Hi</v> <c.red>c</c> <00:01.500>k &amp; &lt; &gt; &nbsp;| &lrm;| &quot; &#65;

01:00:03.000 --> 01:00:04.000
- a
- <i.foo>b</i> <ruby>x<rt>y</rt></ruby> <lang en>z</lang>
"""

HEAD = """[Script Info]
; my comment
Title: Test
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
{x}

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
{styles}

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

SCRIPT = HEAD.format(w=640, h=360, x="WrapStyle: 0", styles="""\
Style: Default,DejaVu Sans,30,&H0000FFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,2,1,2,10,10,10,1
Style: Top,DejaVu Sans,20,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,0,-1,0,0,100,100,0,0,1,2,1,8,10,10,10,1""") + """\
Comment: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,a comment
Dialogue: 1,0:00:03.00,0:00:04.00,Top,Bob,1,2,3,fx,later, with comma {\\i1}it{\\i0}
Dialogue: 0,0:00:01.00,0:00:02.55,Default,,0,0,0,,{\\b1}bold{\\b0} {\\pos(10,20)}one\\Ntwo\\nthree\\hfour {\\c&H0000FF&}red{\\c} {\\fs40}x{\\r}y <i>
Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,{\\an8}{\\u1}u{\\u0}{\\s1}s{\\s0}{\\fnArial}f{\\p1}m 0 0{\\p0}t & <

[Fonts]
fontname: x.ttf
"""


def plain(text):
    """Drops script comments and writes WebVTT times with hours."""
    text = re.sub(r"^;.*\n", "", text, flags=re.M)
    return re.sub(r"(?<![\d:])(\d\d:\d\d\.\d{3})", r"00:\1", text) if text.startswith("WEBVTT") else text


def convert(source, target, *options):
    target.unlink(missing_ok=True)
    result = bmpeg("-i", source, *options, target)
    assert result.returncode == 0, (source.name, target.name, options, result.stderr)
    return target.read_bytes().decode()


def conversion():
    count = 0
    for name, text in (("a.srt", SRT), ("b.vtt", VTT), ("c.ass", SCRIPT)):
        source = work / name
        source.write_text(text, encoding="utf-8")
        for kind in ("ass", "srt", "vtt"):
            # SRT and WebVTT keep their own markup between each other. workflows.py covers that.
            if kind != "ass" and name != "c.ass":
                continue
            mine = plain(convert(source, work / f"mine.{kind}"))
            ffmpeg("-i", source, work / f"theirs.{kind}")
            theirs = plain((work / f"theirs.{kind}").read_bytes().decode())
            assert mine == theirs, f"{name} to {kind}\n--- bmpeg\n{mine}\n--- FFmpeg\n{theirs}"
            count += 1
            # FFmpeg reads our file the same way as its own.
            for step in ("mine", "theirs"):
                ffmpeg("-i", work / f"{step}.{kind}", work / f"again-{step}.srt")
            assert (work / "again-mine.srt").read_bytes() == (work / "again-theirs.srt").read_bytes(), (name, kind)
    source = work / "c.ass"
    once = convert(source, work / "once.ass")
    assert convert(work / "once.ass", work / "twice.ass") == once
    crlf = work / "crlf.ass"
    crlf.write_bytes(b"\xef\xbb\xbf" + SCRIPT.replace("\n", "\r\n").encode())
    assert convert(crlf, work / "crlf-out.ass") == once
    cut = convert(source, work / "cut.ass", "-ss", "2", "-t", "1.5")
    assert re.findall(r"^Dialogue: \d+,([\d:.]+),([\d:.]+)", cut, flags=re.M) == [
        ("0:00:01.00", "0:00:01.50"), ("0:00:00.00", "0:00:00.55")], cut
    print(f"PASS {count} ASS conversions equal FFmpeg's, plus a round trip, CRLF with BOM and a cut")


# ---- burning in ----

W, H = 320, 180
PLAIN = "24,&H00FFFFFF,&H0000FFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,2,10,10,10,1"


def style(frame=1, border=2, shadow=0, bold=0, italic=0, fill="&H00FFFFFF", align=2, under=0, strike=0, spacing=0, back="&H00FF0000",
          second="&H0000FFFF"):
    return (f"24,{fill},{second},&H000000FF,{back},{bold},{italic},{under},{strike},100,100,{spacing},0,"
            f"{frame},{border},{shadow},{align},10,10,10,1")


def script(lines, s=PLAIN, w=W, h=H, x="ScaledBorderAndShadow: yes", family="DejaVu Sans"):
    path = work / "burn.ass"
    events = "".join(f"Dialogue: 0,0:00:00.00,0:00:05.00,Default,,0,0,0,,{line}\n" if not line.startswith("Dialogue") else line + "\n"
                     for line in lines)
    path.write_text(HEAD.format(w=w, h=h, x=x, styles=f"Style: Default,{family},{s}") + events, encoding="utf-8")
    return path


def picture(kind, w, h, frames):
    path = work / f"{kind}-{w}x{h}-{frames}.y4m"
    if not path.exists():
        source = f"testsrc2=size={w}x{h}:rate=10" if kind == "testsrc2" else f"color=c={kind}:size={w}x{h}:rate=10"
        ffmpeg("-f", "lavfi", "-i", source, "-frames:v", frames, "-pix_fmt", "yuv420p", path)
    return path


def raw(*args):
    return ffmpeg(*args, "-fps_mode", "passthrough", "-pix_fmt", "yuv420p", "-f", "rawvideo", "-")


def area(plane, base, w, h):
    """The changed area (left, top, right, bottom) and the sum of the luma change."""
    rows = [y for y in range(h) if plane[y * w:y * w + w] != base[y * w:y * w + w]]
    if not rows:
        return None, 0
    left, right, total = w, 0, 0
    for y in rows:
        for x in range(w):
            d = plane[y * w + x] - base[y * w + x]
            if d:
                left, right, total = min(left, x), max(right, x + 1), total + abs(d)
    return (left, rows[0], right, rows[-1] + 1), total


def psnr(got, want):
    total = sum((a - b) * (a - b) for a, b in zip(got, want) if a != b)
    return 99.0 if total == 0 else 10 * math.log10(255 * 255 * len(got) / total)


worst = {"edge": 0, "coverage": 0.0, "psnr": 99.0, "count": 0}
failures = []


def burn(name, file, options="", floor=30, kind="black", w=W, h=H, frames=1, edge=EDGE, coverage=COVERAGE):
    """Compares every frame and returns how many had text."""
    source, target, spec = picture(kind, w, h, frames), work / "out.y4m", f"subtitles={file}{options}"
    target.unlink(missing_ok=True)
    result = bmpeg("-i", source, "-vf", spec, target)
    assert result.returncode == 0, (name, result.stderr)
    base, got, want = raw("-i", source), raw("-i", target), raw("-i", source, "-vf", spec)
    assert len(got) == len(want) == len(base), (name, len(got), len(want))
    size, drawn = w * h * 3 // 2, 0
    worst["count"] += 1
    for n in range(frames):
        b, g, r = (data[n * size:(n + 1) * size] for data in (base, got, want))
        (mine, mass), (theirs, wanted) = area(g[:w * h], b[:w * h], w, h), area(r[:w * h], b[:w * h], w, h)
        if mine is None or theirs is None:
            if mine != theirs:
                failures.append((name, n, "box", mine, theirs))
            continue
        drawn += 1
        far = max(abs(a - c) for a, c in zip(mine, theirs))
        off, level = max(0, abs(mass - wanted) - 600) / max(1, wanted), psnr(g, r)
        if VERBOSE:
            print(f"  {name:14} {n:2} box {mine} {theirs} coverage {mass} {wanted} PSNR {level:.1f}", flush=True)
        if far > edge or off > coverage or level < floor:
            failures.append((name, n, mine, theirs, mass, wanted, round(level, 1)))
        worst["edge"], worst["coverage"], worst["psnr"] = max(worst["edge"], far), max(worst["coverage"], off), min(worst["psnr"], level)
    return drawn


LONG = "The quick brown fox jumps over the lazy dog and runs away home"


def layout():
    burn("plain", script(["Hello"]))
    burn("no kerning", script(["AVAVAVAV To"]))
    burn("kerning", script(["AVAVAVAV To"], x="Kerning: yes"))
    burn("no ligature", script(["fififi"]))
    burn("two events", script(["Hello", "World"]))
    burn("line break", script(["Hello\\NWorld gg"]))
    burn("spaces", script([" Hello \\N  xy  "]))
    burn("blank line", script(["a\\N\\Nb"]))
    burn("hard space", script(["\\hHello\\h\\Nxy"]))
    for align in range(1, 10):
        burn(f"an{align}", script([f"{{\\an{align}}}Hello\\Nyou"]))
        burn(f"an{align} pos", script([f"{{\\an{align}\\pos(100,50)}}Hello\\Nyou"]))
        burn(f"style {align}", script(["Hello"], style(align=align)))
    burn("legacy a6", script(["{\\a6}Hello"]))
    burn("wrap", script([LONG]))
    burn("wrap 1", script([LONG], x="WrapStyle: 1"))
    burn("wrap 2", script([LONG], x="WrapStyle: 2"))
    burn("wrap q1", script(["{\\q1}" + LONG]))
    burn("wrap 3 lines", script([LONG + " " + LONG]))
    burn("wrap 1 long", script([(LONG + " ") * 3], x="WrapStyle: 1"))
    burn("long word", script(["W" * 40]))
    burn("soft break", script(["a\\nb"]))
    burn("soft break 2", script(["a\\nb"], x="WrapStyle: 2"))
    burn("mixed", script(["Hello", "World", "{\\an8}top", "{\\an8}top2", "{\\pos(160,170)}pos"]))
    burn("margins", script(["Dialogue: 0,0:00:00.00,0:00:05.00,Default,,60,20,30,," + LONG]))
    burn("wide", script(["Hello"], style()), w=640)
    burn("wide pos", script(["{\\pos(100,50)}Hello"]), w=640)
    burn("wide shadow", script(["Hello"], style(shadow=3)), w=640)
    burn("wide box", script(["Hello"], style(3, shadow=3)), w=640)
    burn("wide one box", script(["Hello"], style(4, shadow=3)), w=640)
    burn("wide spacing", script(["Hello"], style(border=0, spacing=5)), w=640)
    burn("double", script(["Hello"], style()), w=640, h=360)
    burn("unscaled", script(["Hello"], style(), x="ScaledBorderAndShadow: no"), w=640, h=360)


def looks():
    burn("outline", script(["Hello"], style()))
    burn("shadow", script(["Hello"], style(shadow=3)))
    burn("clear shadow", script(["Hello"], style(shadow=3, back="&H80FF0000")))
    burn("box", script(["Hello"], style(3)))
    burn("box shadow", script(["Hello"], style(3, shadow=3)))
    burn("box lines", script(["Hello\\Nxx"], style(3)))
    burn("one box", script(["Hello\\Nxx"], style(4)))
    burn("bold", script(["Hello"], style(border=0, bold=-1)))
    burn("italic", script(["Hello"], style(border=0, italic=-1)))
    burn("italic ends", script(["{\\i1}xl{\\i0}l {\\i1}c {\\i0}l{\\i1}.{\\i0}x"]))
    burn("italic spacing", script(["{\\i1\\fsp3}l{\\i0}l{\\i1\\fsp-3}l{\\i0}l"]))
    burn("italic line", script(["{\\i1}xl{\\i0}\\Nworld"]))
    burn("bold italic", script(["Hello"], style(bold=-1, italic=-1)))
    burn("serif", script(["{\\fnDejaVu Serif}Hello"]))
    burn("serif italic", script(["{\\fnDejaVu Serif\\i1}Hello"]))
    burn("mono", script(["Hello {\\b1}bold{\\b0} {\\i1}it"], family="DejaVu Sans Mono"))
    burn("underline", script(["Hello"], style(border=0, under=-1)))
    burn("strike", script(["Hello"], style(border=0, strike=-1)))
    burn("spacing", script(["Hello"], style(border=0, spacing=3)))
    burn("scale", script(["{\\fscx200\\fscy50}Hello"]))
    burn("sizes", script(["{\\fs48}H{\\fs12}e{\\fs+5}x"]))
    burn("half", script(["Hello"], style(border=0, fill="&H80FFFFFF")))
    burn("half outline", script(["Hello"], style(fill="&H80FFFFFF")))
    burn("colours", script(["{\\c&H0000FF&}red {\\1c&HFF0000&\\3c&H00FF00&\\bord2}blue{\\r} {\\alpha&H80&}half"]))
    burn("tags off", script(["{\\b1}a{\\b0}b {\\i1}c{\\i} {note}d {\\u1\\s1}e"]))
    burn("big", script(["{\\fs140}Ag"], style(shadow=4)))
    burn("off screen", script(["{\\pos(5,20)\\fs60}Hello"], style()))
    burn("on a picture", script(["Hello\\Nthere"], style(shadow=2)), kind="testsrc2")


BOX = "m 0 0 l 40 0 40 30 0 30"
RING = "m 0 20 b 0 -6 40 -6 40 20 40 46 0 46 0 20 m 10 20 b 10 34 30 34 30 20 30 6 10 6 10 20"


def drawings():
    for name, text in (("box", "{\\p1}" + BOX), ("half units", "{\\p2}" + BOX), ("curve", "{\\p1}" + RING),
                       ("spline", "{\\p1}m 0 0 s 40 0 40 40 0 40 c"), ("two shapes", "{\\p1}" + BOX + " m 60 0 l 90 0 75 30"),
                       ("open", "{\\p1}m 0 0 l 40 0 40 40 n 0 60 l 40 60"), ("between", "ab{\\p1}" + BOX + "{\\p0}cd"),
                       ("low", "ab{\\pbo15\\p1}" + BOX + "{\\p0}cd"), ("scaled", "{\\fscx150\\fscy50\\p1}" + BOX),
                       ("placed", "{\\an7\\pos(50,40)\\p1}" + BOX), ("negative", "{\\an5\\pos(160,90)\\p1}m -20 -20 l 20 -20 20 20 -20 20")):
        burn(f"draw {name}", script([text], style(border=0)))
        burn(f"draw {name} edge", script([text], style(border=3, shadow=4)))
    burn("draw wide", script(["{\\p1}" + RING], style()), w=640)
    burn("draw double", script(["a{\\p1}" + RING], style()), w=640, h=360)


def clips():
    for name, tag in (("clip", "\\clip(130,140,170,165)"), ("iclip", "\\iclip(130,140,170,165)"), ("reversed", "\\clip(170,140,130,165)"),
                      ("shape", "\\clip(m 130 130 l 200 140 150 180)"), ("not shape", "\\iclip(m 130 130 l 200 140 150 180)"),
                      ("half shape", "\\clip(2,m 260 260 l 400 280 300 360)"), ("both", "\\clip(130,140,180,180)\\iclip(m 140 130 l 160 130 160 180 140 180)")):
        burn(f"{name}", script([f"{{{tag}}}Hello"], style(shadow=3)))
        burn(f"{name} double", script([f"{{{tag}}}Hello"], style(shadow=3)), w=640, h=360)
    burn("clip box", script(["{\\clip(130,140,170,175)}Hello"], style(4)))


def soft():
    for name, tag in (("blur", "\\blur2"), ("blur big", "\\blur6"), ("be", "\\be1"), ("be more", "\\be4"), ("both", "\\be2\\blur1")):
        burn(f"{name}", script([f"{{{tag}}}Hello"], style(border=0)))
        burn(f"{name} edge", script([f"{{{tag}}}Hello"], style(shadow=4)))
        burn(f"{name} box", script([f"{{{tag}}}Hello"], style(3)))
    burn("blur double", script(["{\\blur2}Hello"], style()), w=640, h=360)
    burn("blur half", script(["{\\blur2\\1a&H80&}Hello"], style()))
    burn("blur out", script(["{\\an7\\pos(-20,-10)\\blur5}Hello"], style()))


def turns():
    for name, tag in (("frz", "\\frz30"), ("frz back", "\\frz-120"), ("frx", "\\frx40"), ("fry", "\\fry40"), ("all", "\\frx20\\fry-30\\frz15"),
                      ("fax", "\\fax0.4"), ("fay", "\\fay0.3"), ("org", "\\org(60,60)\\frz20"), ("org placed", "\\pos(160,100)\\org(100,20)\\frz-15")):
        burn(f"{name}", script([f"{{{tag}}}Hello"], style(border=0)))
        burn(f"{name} lines", script([f"{{{tag}}}Hello\\Nyou"], style(border=0, under=-1)))
    burn("frz edge", script(["{\\frz30}Hello"], style(shadow=4)))
    burn("frz box", script(["{\\frz30}Hello"], style(3, shadow=4)))
    burn("frz drawing", script(["{\\an5\\pos(160,90)\\frz30\\p1}" + BOX], style()))
    burn("frz double", script(["{\\frz30}Hello"], style()), w=640, h=360)
    burn("frz wide", script(["{\\frz30}Hello"], style()), w=640)
    burn("frz two", script(["{\\frz10}Hello", "World"], style()))
    burn("part turned", script(["He{\\frz20}llo{\\frz0}x"], style()))
    burn("style angle", script(["Hello"]), ":force_style='Angle=25'")
    burn("xbord", script(["{\\xbord6\\ybord1}Hello"], style()))
    burn("xbord only", script(["{\\xbord6\\ybord0}Hello"], style()))
    burn("xshad", script(["{\\xshad-6\\yshad3}Hello"], style()))


def karaoke():
    def sing(name, text, look=None, **more):
        burn(f"sing {name}", script([text], look or style(second="&H0000FF00")), frames=10, **more)
    sing("k", "{\\k20}one {\\k30}two {\\k20}three")
    sing("kf", "{\\kf40}wide one {\\K40}two")
    sing("ko", "{\\ko20}one {\\ko40}two")
    sing("kt", "{\\kt30\\k10}one {\\kt10\\k30}two")
    sing("lines", "{\\kf60}one two\\Nthree")
    sing("looks", "{\\k30}one{\\1c&HFF0000&}two")
    sing("half", "{\\1a&H80&\\kf50}one two")
    sing("shadow", "{\\ko30}one {\\ko30}two", style(second="&H0000FF00", shadow=4))
    sing("box", "{\\ko30}one {\\kf30}two", style(3, second="&H0000FF00"))
    sing("turned", "{\\frz15\\kf80}one two")


def moving():
    def move(name, text, **more):
        burn(name, script([text], style()), frames=12, **more)
    move("move", "{\\move(60,60,220,150)}Hi")
    move("move part", "{\\move(60,60,220,150,300,800)}Hi")
    move("fade 7", "{\\fade(255,32,224,0,500,600,1100)}Hi")
    move("grow", "{\\t(\\fs60)}Hi")
    move("t times", "{\\t(200,800,\\frz40\\1c&H0000FF&)}Hi")
    move("t power", "{\\t(0,1000,2,\\fscx200\\alpha&H80&)}Hi")
    move("t clip", "{\\clip(100,100,120,180)\\t(0,1000,\\clip(100,100,220,180))}Hello")
    move("t edge", "{\\t(0,500,\\bord8\\blur3)}Hi")


def times():
    def event(start, end, text, layer=0):
        return f"Dialogue: {layer},0:00:{start:05.2f},0:00:{end:05.2f},Default,,0,0,0,,{text}"
    drawn = burn("times", script([event(0.2, 0.5, "one"), event(0.4, 0.9, "two"), event(0.6, 0.8, "three", 1)]), frames=12)
    assert drawn == 7, drawn
    burn("stacking", script([event(0.1, 0.4, "one"), event(0.2, 1, "two"), event(0.6, 1, "three")]), frames=10)
    burn("fade", script([event(0, 1, "{\\fad(300,400)}Hello")], style()), frames=10)


def other_formats():
    srt, vtt = work / "burn.srt", work / "burn.vtt"
    srt.write_text("1\n00:00:00,000 --> 00:00:00,350\nHello <i>it</i>\nworld\n\n2\n00:00:00,500 --> 00:00:05,000\n"
                   "<font color=\"#ff0000\">red</font> &amp; <b>b</b>\n{\\an8}top\n")
    vtt.write_text("WEBVTT\n\n00:00.000 --> 00:05.000\nHello <i>it</i> &amp; more\n<v Bob>world</v>\n")
    force = ":force_style='FontName=DejaVu Serif,FontSize=30,PrimaryColour=&H0000FF,Bold=1,MarginV=40'"
    burn("srt", srt, w=640, h=360, frames=7)
    burn("vtt", vtt, w=640, h=360)
    burn("filename", srt, ":force_style='Fontsize=30'", w=640, h=360)
    burn("srt force", srt, force, w=640, h=360)
    for align in range(1, 12):
        burn(f"force {align}", script(["Hello"]), f":force_style='Alignment={align}'")
    burn("force box", script(["Hello"]), ":force_style='BorderStyle=3,Outline=4,OutlineColour=&H800000FF'")
    burn("force one", script(["Hello"]), ":force_style='Default.FontSize=40,Spacing=2'")
    burn("fontsdir", script(["Hello"]), f":fontsdir={FONT.parent}")
    result = bmpeg("-i", picture("black", W, H, 1), "-vf", f"ass={script(['Hello'])}", work / "ass.y4m")
    assert result.returncode == 0 and re.search(rb"ass: using the font \S+ for 'DejaVu Sans'", result.stderr), result.stderr
    (work / "ass.y4m").unlink()
    result = bmpeg("-i", picture("black", W, H, 1), "-vf", f"subtitles={script([chr(0x65e5) + 'x'])}", work / "ass.y4m")
    assert result.returncode == 0 and b"lacks some characters" in result.stderr, result.stderr


# ---- refusals ----

def refused(name, reason, *args):
    target = work / f"refused{Path(args[-1]).suffix}"
    target.unlink(missing_ok=True)
    result = bmpeg(*args[:-1], target)
    assert result.returncode == 1 and b"bmpeg:" in result.stderr, (name, result.returncode, result.stderr)
    assert reason in result.stderr, (name, result.stderr)
    assert not target.exists(), name


def refusals():
    cases = [
        ("no format line", b"before the Format line", "[Script Info]\n\n[Events]\nDialogue: 0,0:00:00.00,0:00:01.00,,,0,0,0,,a\n"),
        ("few fields", b"ten fields", SCRIPT.replace(",Bob,1,2,3,fx,later, with comma", "")),
        ("bad time", b"timing", SCRIPT.replace("0:00:02.55", "0:0x:02.55")),
        ("bad layer", b"layer", SCRIPT.replace("Dialogue: 1", "Dialogue: -1")),
        ("ends first", b"ends before", SCRIPT.replace("0:00:02.55", "0:00:00.55")),
        ("SSA", b"SSA", SCRIPT.replace("[V4+ Styles]", "[V4 Styles]")),
        ("field order", b"order of ASS event fields", SCRIPT.replace("Layer, Start, End", "Layer, End, Start")),
    ]
    for i, (name, reason, text) in enumerate(cases):
        source = work / f"bad{i}.ass"
        source.write_text(text)
        refused(name, reason, "-i", source, "x.srt")
        refused(name, reason, "-i", picture("black", W, H, 1), "-vf", f"subtitles={source}", "x.y4m")
    latin = work / "latin.ass"
    latin.write_bytes(SCRIPT.encode().replace(b"later", b"caf\xe9"))
    good = script(["Hello"])
    burns = [
        ("missing", b"cannot open", "subtitles=/nowhere.srt"), ("no file", b"no subtitle file", "subtitles=fontsdir=/tmp"),
        ("not UTF-8", b"UTF-8", f"subtitles={latin}"), ("unknown option", b"charenc", f"subtitles={good}:charenc=latin1"),
        ("unknown style key", b"force_style", f"subtitles={good}:force_style='Wobble=1'"),
        ("no value", b"Key=Value", f"subtitles={good}:force_style='Bold'"),
        ("no folder", b"cannot read the folder", f"subtitles={good}:fontsdir=/nowhere"),
        ("enable, as in FFmpeg", b"enable", f"subtitles={good}:enable='between(t,0,1)'"),
    ]
    for name, reason, spec in burns:
        refused(name, reason, "-i", picture("black", W, H, 1), "-vf", spec, "x.y4m")
    print(f"PASS {2 * len(cases) + len(burns)} ASS and subtitles refusals")


def hostile():
    """Odd scripts must end cleanly: drawn or refused, never a crash or a long run."""
    texts = ["{" * 30000, "{\\" * 20000 + "}", "{\\fs1e9}A", "{\\fs99999}AAAA", "{\\bord1000}" + "x" * 3000, "{\\fscx100000\\fscy100000}A",
             "{\\pos(1e30,-99999999)}A", "{\\pos(nan,nan)}A", "\\N" * 5000, "a " * 20000, "{\\fsp-9999}abc", "{\\an99\\a99\\q99}x",
             "{\\fad(-5,99999999)}x", "{\\fs0\\fscx0}x", "{\\c&HZZ&\\alpha&\\r(}x", "\\", "{\\", "{}", "", "\u202eabc\u0301\ufeff", "{\\shad1000}x",
             "{\\fad(0,0)}x", "{\\t(0,1,\\fs5)\\clip(0,0,1,1)}x",
             "{\\p1}m 0 0 l 1e30 0 -1e30 nan b 1 2 3", "{\\p1}m 0 0 " + "s 5 5 9 9 1 1 c " * 3000, "{\\p99}m 0 0 l 9 9 0 9",
             "{\\clip(1,m 0 0 b)\\iclip(99999999,-9,nan,1)}x", "{\\blur1e9\\be99999}x", "{\\frx90\\fry90\\frz1e9}x", "{\\fax1e9\\fay-1e9}x",
             "{\\k1e30\\kf-5\\kt-9}x{\\ko0}y", "{\\org(1e30,-1e30)\\frz1}x", "{\\t(" * 5000, "{\\t(5,1,-3,\\fs9)\\move(1,2,3,4,9,-9)}x"]
    for text in texts:
        for more in ("ScaledBorderAndShadow: yes", "PlayResX: 1\nPlayResY: 1\nScaledBorderAndShadow: yes", "PlayResX: 0\nPlayResY: -7"):
            target = work / "hostile.y4m"
            target.unlink(missing_ok=True)
            result = bmpeg("-i", picture("black", W, H, 1), "-vf", f"subtitles={script([text], style(shadow=2, under=-1), x=more)}", target)
            assert result.returncode == 0 or (result.returncode == 1 and b"bmpeg:" in result.stderr and not target.exists()), \
                (text[:40], more, result.returncode, result.stderr[-300:])
    data = SCRIPT.encode()
    for i in range(0, len(data), 23):
        path = work / "damaged.ass"
        path.write_bytes(data[:i] + b"\x00,{\\" + data[i + 4:])
        (work / "damaged.srt").unlink(missing_ok=True)
        result = bmpeg("-i", path, work / "damaged.srt")
        assert result.returncode in (0, 1) and (result.returncode == 0 or b"bmpeg:" in result.stderr), (i, result.stderr[-300:])
    print(f"PASS {len(texts) * 3} odd scripts and {len(range(0, len(data), 23))} damaged ones handled")


def main():
    conversion()
    if FONT:
        layout()
        looks()
        times()
        drawings()
        clips()
        soft()
        turns()
        karaoke()
        moving()
        other_formats()
        for failure in failures:
            print("FAIL", *failure)
        assert not failures, f"{len(failures)} frames outside the limits"
        print(f"PASS {worst['count']} burned-in comparisons: box edges within {worst['edge']} pixel, coverage within "
              f"{worst['coverage']:.1%}, PSNR at least {worst['psnr']:.1f} dB")
        hostile()
    else:
        print("SKIP burned-in text, because this machine has no DejaVu Sans for FFmpeg to use")
    refusals()


main()
