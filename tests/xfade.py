"""Compare the xfade, acrossfade, loop, tpad, tile, select, zoompan, hqdn3d and moving rotate
filters of bmpeg with FFmpeg.

Usage: python3 tests/xfade.py /absolute/path/to/bmpeg
Both programs write FFV1 in MKV. Packet times must be equal to the millisecond, and pixels equal
unless a case states the smallest accepted PSNR. The chroma of a crossfade may be CHROMA levels away.
Processors other than x86 round blends in another way: see `near_chroma` in graphs.py. A few crossfades
make more of that rounding; ROUNDED_TWICE and FEW name them and say why, for those processors only.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import graphs
from graphs import base, i, table

CHROMA = 0
KINDS = """fade wipeleft wiperight wipeup wipedown slideleft slideright slideup slidedown circlecrop rectcrop distance
fadeblack fadewhite radial smoothleft smoothright smoothup smoothdown circleopen circleclose vertopen vertclose horzopen
horzclose dissolve pixelize diagtl diagtr diagbl diagbr hlslice hrslice vuslice vdslice hblur fadegrays wipetl wipetr
wipebl wipebr squeezeh squeezev zoomin fadefast fadeslow hlwind hrwind vuwind vdwind coverleft coverright coverup
coverdown revealleft revealright revealup revealdown""".split()
# Expressions of `custom`: a wipe, a fade, pictures read at other places, and results out of range.
# None uses `st`: FFmpeg's threads share its registers, so the pixels change from run to run.
CUSTOM = {
    "wipe": "if(gt(X,W*P),B,A)",
    "fade": "A*P+B*(1-P)",
    "moved": "a0(X,H-Y)*P+b1(Y,X)*(1-P)+PLANE*300",
    "kept": "X/W*a2(X+0.7,Y)+(1-X/W)*b0(-1,Y)-40",
}

# FFmpeg scales chroma with other code on ARM, which is 1 away in a tenth of the samples. Crossfades work
# in 4:4:4, so chroma is scaled up and down, and where one picture is enlarged or moved both can add up.
ROUNDED_TWICE = ("x_slideleft", "x_revealleft", "x_zoomin", "x_pixelize")
# Here a chroma value that is 1 away has a large effect, but only on a few samples: `distance` compares
# the pictures with a limit, and the two expressions leave 0..255, where the byte starts again.
# Most samples of a frame that may be over 1 away, (luma, chroma) of 15360 and 7680. FFmpeg without its
# x86 code has 26 and 122 in distance, 0 and 30 in moved, 1 and 8 in kept.
FEW = {"x_distance": (40, 160), "x_custom_moved": (4, 45), "x_custom_kept": (4, 16)}
# The winds take their noise from the last digits of 43758 * sin(). For column 31 that is 0.996, and with a
# sine one step higher, as macOS gives, it is 0. So luma column 31 is moved by other noise, and with it
# the chroma columns that scaling mixes with it. No other column is that near to a whole number.
WINDS = ("x_vuwind", "x_vdwind")
WIND_LUMA, WIND_CHROMA = (31,), range(14, 18)
# The frames of 0.5 s from 0.8 s. FFmpeg also blends the first frame after the end, with no share of the first picture.
CROSSING = range(20, 34)


def near_few(label, out, ref, most, noise=False):
    """`near_chroma` for the cases in FEW and WINDS: samples over 1 away only where they are explained."""
    if label not in FEW and label not in WINDS:
        return near_chroma(label, out, ref, most, noise)
    base.differ_times(label, base.times(out), base.times(ref))
    width, height = base.size(ref)
    a, b = base.pixels(out), base.pixels(ref)
    assert len(a) == len(b), (label, "length", len(a), len(b))
    luma, frame = width * height, width * height * 3 // 2
    for at in range(0, len(b), frame):
        x, y = a[at:at + frame], b[at:at + frame]
        if x == y:
            continue
        far = [n for n, (i, j) in enumerate(zip(x, y)) if abs(i - j) > 1]
        assert not far or at // frame in CROSSING, (label, "differs outside the crossfade, frame", at // frame)
        if label in WINDS:
            far = [n for n in far if (n % width not in WIND_LUMA if n < luma else (n - luma) % (width // 2) not in WIND_CHROMA)]
        counts = sum(n < luma for n in far), sum(n >= luma for n in far)
        limits = FEW.get(label, (0, 0))
        assert counts[0] <= limits[0] and counts[1] <= limits[1], (
            label, "luma and chroma samples over 1 away", counts, "allowed", limits, "in frame", at // frame)


near_chroma = graphs.near_chroma
if not graphs.SAME_ROUNDING:
    graphs.near_chroma = near_few


def crossings():
    ab = i("a.mp4", "b.mp4")
    rows = [(f"x_{kind}", ab, f"[0:v][1:v]xfade=transition={kind}:duration=0.5:offset=0.8") for kind in KINDS]
    rows += [(f"x_custom_{name}", ab, f"[0:v][1:v]xfade=transition=custom:duration=0.5:offset=0.8:expr='{expr}'")
             for name, expr in CUSTOM.items()]
    rows += [
        ("x_default", i("a.mp4", "b.mp4"), "[0:v][1:v]xfade=duration=0.4"),
        ("x_late", ab, "[0:v][1:v]xfade=wipeleft:0.6:1.3"),
        ("x_longer", ab, "[0:v][1:v]xfade=duration=0.3:offset=0.35"),
        ("x_three", i("a.mp4", "b.mp4", "a.mp4"),
         "[0:v][1:v]xfade=duration=0.4:offset=1[x];[x][2:v]xfade=slideleft:0.4:1.6"),
        ("x_trimmed", ab, "[0:v]trim=0:1,setpts=PTS-STARTPTS[x];[1:v]hflip[y];[x][y]xfade=duration=0.5:offset=0.5"),
        ("x_fps", i("a.mp4", "c10.mp4"), "[0:v]fps=20[x];[1:v]fps=20[y];[x][y]xfade=duration=0.5:offset=0.6"),
        ("x_scaled", i("a.mp4", "small.mp4"), "[1:v]pad=160:96:48:24[y];[0:v][y]xfade=duration=0.4:offset=1"),
    ]
    twice = () if graphs.SAME_ROUNDING else ROUNDED_TWICE
    table("xfade", [(*row, {"chroma": 1 if row[0] in twice else CHROMA, "noise": row[0] == "x_dissolve"}) for row in rows])


def sound_crossings():
    va = {"extra": ("-map", "[v]", "-map", "[a]"), "sound": True, "chroma": CHROMA}
    pair = i("t1.mp4", "t2.mp4")
    table("xfade with acrossfade", [
        ("s_plain", pair, "[0:v][1:v]xfade=duration=0.5:offset=0.7[v];[0:a][1:a]acrossfade=d=0.5[a]", va),
        ("s_curves", pair, "[0:v][1:v]xfade=wipeup:0.4:0.8[v];[0:a][1:a]acrossfade=d=0.4:c1=qsin:c2=exp[a]", va),
        ("s_apart", pair, "[0:v][1:v]xfade=duration=0.4:offset=0.8[v];[0:a][1:a]acrossfade=d=0.4:o=0[a]", va),
    ])


def repeats():
    out = {"extra": ("-map", "[v]")}
    small = i("small.mp4")
    rows = [(name, small, f"[0:v]{spec}[v]", {**out, **more}) for name, spec, more in [
        ("loop", "loop=1:3:1", {}), ("loop_all", "loop=loop=2:size=100:start=0", {}), ("loop_big", "loop=3:5", {}),
        ("loop_nothing", "loop=1", {}), ("tpad", "tpad=start=2:stop=3", {}), ("tpad_clone", "tpad=start_mode=clone:start=3:stop_mode=clone:stop=4", {}),
        ("tpad_time", "tpad=start_duration=0.2:stop_duration=0.4", {}), ("tpad_red", "tpad=start=2:color=red", {}),
        ("tile", "tile=3x1", {}), ("tile_grid", "tile=2x2:margin=4:padding=2:color=red", {}),
        ("select_every", "select='not(mod(n,4))'", {}), ("select_time", "select='between(t,0.2,0.5)'", {}),
        ("select_reset", "select='gte(n,5)',setpts=PTS-STARTPTS", {}), ("select_eq", "select='eq(n,3)+eq(n,7)'", {}),
        ("reverse", "reverse", {}), ("reverse_fade", "reverse,fade=in:0:5", {}),
        ("denoise", "hqdn3d", {}), ("denoise_set", "hqdn3d=8:6:12:9", {}), ("denoise_luma", "hqdn3d=2", {}),
        ("denoise_still", "hqdn3d=4:3:0:0", {}),
        ("zoom_in", "zoompan=z='min(zoom+0.02,1.5)':d=1:s=64x48:fps=25", {"floor": 34}),
        ("zoom_centre", "zoompan=z=1.5:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s=64x48", {"floor": 34}),
        ("zoom_hold", "trim=end_frame=2,zoompan=z='zoom+0.01':d=10:s=96x64", {"floor": 34}),
        ("turning", "rotate='t*2'", {"floor": 38}), ("turning_n", "rotate=n*PI/20:c=red", {"floor": 38}),
    ]]
    rows.append(("still_zoom", i("wide.png"), "[0:v]zoompan=z='min(zoom+0.01,1.3)':d=20:s=160x96[v]", {**out, "floor": 32}))
    table("loop, tpad, tile, select, reverse, hqdn3d, zoompan and moving rotate", rows)


def plain_chains():
    """The same filters through `-vf`."""
    for name, spec in [("vf_tile", "tile=2x2"), ("vf_reverse", "reverse"), ("vf_select", "select='lt(n,6)',negate"),
                       ("vf_enable", "negate=enable='gt(t,0.3)'"), ("vf_null", "null"), ("vf_loop", "loop=1:4:0,hflip")]:
        ref, out = f"ref_{name}.mkv", f"out_{name}.mkv"
        base.ffmpeg("-i", "small.mp4", "-vf", spec, "-c:v", "ffv1", ref)
        base.convert("-i", "small.mp4", "-vf", spec, "-c:v", "ffv1", out)
        base.same_video(name, out, ref)
    print("PASS the filters work in -vf", flush=True)


def refusals():
    out = "bad.mkv"
    ab = i("a.mp4", "b.mp4")
    pair = [(i("a.mp4", "small.mp4"), "[0:v][1:v]xfade=duration=0.5:offset=0.5"),
            (i("a.mp4", "c10.mp4"), "[0:v][1:v]xfade=duration=0.5:offset=0.5")]
    pair += [(ab, f"[0:v][1:v]xfade={spec}") for spec in ["nosuch:0.5:0.5", "bogus=1", "duration=-1", "offset=abc", "custom:0.5:0.5",
        "custom:0.5:0.5:expr=nosuch(X)", "custom:0.5:0.5:expr='A+'", "custom:0.5:0.5:expr=a9(X)", "expr='((((':transition=custom"]]
    pair += [(i("small.mp4"), f"[0:v]{spec}[v]") for spec in [
        "loop=-1:10", "loop=99999999:10", "tpad=stop=-1", "tpad=start=99999999", "tpad=bogus=1",
        "tpad=start_mode=nope", "tile=0x1", "tile=200x200", "tile=2x2:nb_frames=9", "tile=axb", "select=nosuch(n)", "select=0",
        "select='gt(scene,0.4)'", "hqdn3d=-1", "hqdn3d=x", "hqdn3d=bogus=1", "zoompan=s=1x1", "zoompan=z=nosuch", "zoompan=d=99999999",
        "zoompan=fps=0", "reverse=1"]]
    for args, graph in pair:
        extra = ("-map", "[v]") if graph.endswith("[v]") else ()
        base.refuse(*args, "-filter_complex", graph, *extra, out, output=out)
    print(f"PASS {len(pair)} wrong or endless graphs are refused", flush=True)


if __name__ == "__main__":
    graphs.main((crossings, sound_crossings, repeats, plain_chains, refusals))
