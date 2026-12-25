"""Compare the filters that work on single pixels, and those that put two pictures together, with FFmpeg:
blend, tblend, xstack, lut, lutrgb, lutyuv, geq, colorkey, chromakey, noise, lenscorrection, perspective
and deshake.

Usage: python3 tests/pixel_filters.py /absolute/path/to/bmpeg
Both programs write FFV1 in MKV, and times and pixels must be equal unless a case states the smallest
accepted PSNR. FFmpeg runs with one thread: the threads of its chromakey read each other's rows.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import graphs
from graphs import SCALED, base, i, table

threaded = base.ffmpeg
base.ffmpeg = lambda *args: threaded("-filter_threads", "1", "-filter_complex_threads", "1", *args)

MODES = """normal addition and average bleach burn darken difference divide dodge exclusion extremity freeze geometric glow
grainextract grainmerge hardlight hardmix hardoverlay harmonic heat interpolate lighten linearlight multiply multiply128
negation or overlay phoenix pinlight reflect screen softlight softdifference stain subtract vividlight xor""".split()
CORNERS = "x0=5:y0=3:x1=W-4:y1=6:x2=2:y2=H-3:x3=W:y3=H-8"
# A cosine of FFmpeg's `interpolate` table rounds the other way in one pixel of 9000.
ROUNDS = {"interpolate": {"floor": 80}}
# For lutrgb, geq in RGB and colorkey FFmpeg turns the picture into RGB and back. bmpeg does it as the x86
# code of FFmpeg's scaler does. The C code for other processors gives RGB samples that are up to 3 away, and
# the tables make more of that. So there, and only there, each case has its own limits: the largest errors of
# luma and chroma, and the most samples of a frame that may be over 1 away, of 15360 and 7680. FFmpeg without
# its x86 code has 35 and 74 in lutrgb, 24 and 70 in lutrgb_one, 629 and 17 in lut_enable (in the frames
# without the table). In geq_rgb, `b(X,Y)+T*20` passes 255 and the byte starts again at 0, on one side
# earlier: 1596 and 1400 samples in the worst frame, by up to 26 and 126, as only blue does it. geq_low has
# the same reads and stays below 255: 69 samples and 1.
RGB_LIMITS = {"lutrgb": (2, 5, 45, 95), "lutrgb_one": (2, 2, 32, 90), "lut_enable": (2, 2, 800, 25),
              "geq_rgb": (30, 135, 1750, 1550), "geq_low": (2, 2, 90, 5)}


def near_rgb(label, out, ref, most, noise=False):
    """`near_chroma`, with the limits of RGB_LIMITS for the cases it names."""
    if label not in RGB_LIMITS:
        return near_chroma(label, out, ref, most, noise)
    base.differ_times(label, base.times(out), base.times(ref))
    width, height = base.size(ref)
    a, b = base.pixels(out), base.pixels(ref)
    assert len(a) == len(b), (label, "length", len(a), len(b))
    luma, frame = width * height, width * height * 3 // 2
    large, many = RGB_LIMITS[label][:2], RGB_LIMITS[label][2:]
    for at in range(0, len(b), frame):
        for k, (start, end) in enumerate(((at, at + luma), (at + luma, at + frame))):
            away = [abs(x - y) for x, y in zip(a[start:end], b[start:end])]
            got = max(away), sum(d > 1 for d in away)
            assert got[0] <= large[k] and got[1] <= many[k], (
                label, ("luma", "chroma")[k], "largest error and samples over 1 away", got, "allowed", (large[k], many[k]),
                "in frame", at // frame)


near_chroma = graphs.near_chroma
if not graphs.SAME_ROUNDING:
    graphs.near_chroma = near_rgb


def blends():
    # An opacity below 1 is a multiplication and an addition, which compilers for ARM join into one step that
    # rounds once. FFmpeg built that way is 1 away from its x86 build in at most 1430 of 15360 luma samples of
    # a frame, and never more than 1. So SCALED allows 1 there, and nothing on x86.
    ab = i("a.mp4", "b.mp4")
    rows = [(f"b_{m}", ab, f"[0:v][1:v]blend=all_mode={m}", ROUNDS.get(m, {})) for m in MODES]
    rows += [(f"bo_{m}", ab, f"[0:v][1:v]blend=all_mode={m}:all_opacity=0.6", ROUNDS.get(m, SCALED)) for m in MODES]
    rows += [(name, ab, f"[0:v][1:v]{spec}") for name, spec in [
        ("b_expr", "blend=all_expr='A*(X/W)+B*(1-X/W)+SW*10+T*5'"),
        ("b_checks", "blend=all_expr='if(eq(mod(X,2),mod(Y,2)),A,B)+N'"),
        ("b_mixed", "blend=c0_mode=multiply:c1_mode=screen:c1_opacity=0.5"),
        ("b_one_expr", "blend=all_mode=screen:c0_expr='(A+B)/2'"),
        ("b_shortest", "blend=all_mode=average:shortest=1"),
        ("b_enable", "blend=all_mode=average:enable='between(t,0.2,0.6)'"),
        ("x_layout", "xstack=inputs=2:layout=0_0|w0_h0:fill=red"),
        ("x_row", "xstack=inputs=2:layout=0_0|w0_0"),
        ("x_apart", "xstack=inputs=2:layout=0_0|w0+20_10:fill=blue"),
    ]]
    rows += [
        ("x_grid", i("a.mp4", "b.mp4", "b.mp4", "a.mp4"), "[0:v][1:v][2:v][3:v]xstack=grid=2x2"),
        ("t_difference", i("a.mp4"), "[0:v]tblend=all_mode=difference"),
        ("t_average", i("a.mp4"), "[0:v]tblend=average"),
        ("t_expr", i("a.mp4"), "[0:v]tblend=all_expr='(A+2*B)/3'"),
    ]
    table("blend, tblend and xstack", rows)


def single(title, specs):
    """One input through one chain."""
    table(title, [(name, i("a.mp4"), f"[0:v]{spec}", rest[0] if rest else {}) for name, spec, *rest in specs])


def over(title, specs):
    """The transparent result of a chain on top of another film."""
    table(title, [(name, i("a.mp4", "b.mp4"), f"[0:v]{spec}[x];[1:v][x]overlay=format=yuv420", rest[0] if rest else {})
                  for name, spec, *rest in specs])


def tables():
    single("lut, lutrgb, lutyuv and geq", [
        ("lut", "lut=c0=negval:c1=val/2+30:c2=maxval-val+minval"), ("lut_named", "lut=y=val*0.8"),
        ("lutyuv", "lutyuv=u=128"), ("lutyuv_gamma", "lutyuv=y=gammaval(0.6):v=val+10"),
        ("lutrgb", "lutrgb=r=negval:g=val*0.7:b=gammaval(0.6)", SCALED), ("lutrgb_one", "lutrgb=b=0", SCALED),
        ("lut_enable", "lutrgb=r=negval:enable='lt(t,0.4)'", SCALED),
        ("geq", "geq=lum='p(X,Y)*0.5+X':cb='cb(X,Y)+10':cr='cr(X+1,Y)'"),
        ("geq_between", "geq=lum='lum(X+0.3,Y*0.7)':cb='cb(X/2,Y)'", SCALED), ("geq_nearest", "geq='lum(X+0.6,Y*0.7)':i=n"),
        ("geq_wave", "geq='p(X+3*sin(Y/4),Y)'"), ("geq_rgb", "geq=r='r(X,Y)/2':g='g(W-X,Y)':b='b(X,Y)+T*20'", SCALED),
        ("geq_low", "geq=r='r(X,Y)/2':g='g(W-X,Y)':b='b(X,Y)/2+T*20'", SCALED),
        ("geq_over", "geq='X*Y+300-N*900'"), ("geq_sum", "geq='lumsum(X,Y)/((X+1)*(Y+1))'"),
        ("geq_enable", "geq='255-p(X,Y)':enable='gt(t,0.3)'"),
    ])
    over("alpha from lutyuv and geq", [
        ("lut_alpha", "format=yuva420p,lutyuv=a=128"), ("geq_alpha", "format=yuva420p,geq='lum(X,Y)':a='X*1.5'")])


def keys():
    over("colorkey and chromakey", [
        ("color", "colorkey=0x808080:0.3:0.2", SCALED), ("color_hard", "colorkey=red:0.4", SCALED),
        ("color_plain", "colorkey", SCALED),
        ("chroma", "chromakey=0x40a040:0.2:0.1"), ("chroma_hard", "chromakey=green:0.35"),
        ("chroma_yuv", "chromakey=0x806050:0.3:0:yuv=1"), ("chroma_blend", "chromakey=blue:0.1:0.5")])


def moved():
    single("noise, lenscorrection and perspective", [
        ("noise", "noise=alls=20"), ("noise_t", "noise=alls=20:allf=t"), ("noise_u", "noise=alls=20:allf=u"),
        ("noise_tu", "noise=alls=30:allf=t+u"), ("noise_at", "noise=alls=30:allf=a+t"), ("noise_a", "noise=alls=30:allf=a"),
        ("noise_p", "noise=c0s=40:c0f=p+t"), ("noise_seed", "noise=alls=20:all_seed=7"), ("noise_one", "noise=c1s=20"),
        ("lens", "lenscorrection=k1=-0.227:k2=-0.022"),
        ("lens_between", "lenscorrection=k1=-0.2:k2=0.1:i=bilinear"),
        ("lens_side", "lenscorrection=cx=0.3:cy=0.6:k1=0.3:k2=0.05:fc=red"),
        ("corners", f"perspective={CORNERS}"), ("corners_cubic", f"perspective={CORNERS}:interpolation=cubic"),
        ("corners_to", f"perspective={CORNERS}:sense=destination"),
    ])


def turned():
    # With `none` FFmpeg leaves what its reused buffers held outside the picture, so a moving one names a colour.
    over("rotate with transparent corners", [
        ("turn_none", "format=yuva420p,rotate=0.3:c=none"), ("turn_half", "format=yuva420p,rotate=0.3:c=red@0.5"),
        ("turn_plain", "format=yuva420p,rotate=0.3:c=red"), ("turn_opaque", "rotate=0.3:c=none"),
        ("turn_moving", "format=yuva420p,rotate=t*2:c=red@0:ow=180:oh=ow"),
        ("turn_faint", "format=yuva420p,lutyuv=a=153,rotate=0.3:c=none")])


def steadied():
    base.ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x240:rate=10:duration=1", "-vf",
                "noise=alls=30:all_seed=3,gblur=1,loop=loop=20:size=1,trim=end_frame=10,rotate='0.01*n':ow=320:oh=240,"
                "crop=160:128:x='60+5*sin(n*1.7)':y='50+4*cos(n*2.3)'",
                "-c:v", "libx264", "-qp", "6", "-pix_fmt", "yuv420p", "shaky.mp4")
    base.ffmpeg("-i", "shaky.mp4", "-vf", "deshake=contrast=40", "-c:v", "ffv1", "moved.mkv")
    assert base.pixels("moved.mkv") != base.pixels("shaky.mp4"), "the shaky film does not shake"
    # The samples between two others are sums of products, as in `blends`: up to 7 of 20480 are 1 away on ARM.
    table("deshake", [(name, i("shaky.mp4"), f"[0:v]{spec}", SCALED) for name, spec in [
        ("shake", "deshake"), ("shake_low", "deshake=contrast=40"),
        ("shake_blank", "deshake=edge=blank:rx=32:ry=32:contrast=60"),
        ("shake_original", "deshake=edge=original:contrast=40:blocksize=16"),
        ("shake_clamp", "deshake=edge=clamp:contrast=40"), ("shake_less", "deshake=edge=clamp:contrast=40:search=less"),
        ("shake_part", "deshake=x=20:y=8:w=120:h=96:edge=clamp:contrast=40:rx=16:ry=16"),
        ("shake_flip", "hflip,deshake=contrast=40,vflip")]])


def ranges():
    """An FFV1 file gets limited range at the end of the graph, unless the options ask for full range.
    On processors other than x86 the two that change the size may be 1 away: see SCALED in graphs.py.
    With `-color_range pc` FFmpeg turns `narrow` back to full range, which stretches that error: it may be 2 away."""
    cases = [("wide", "scale=96:64:in_range=tv:out_range=pc"), ("wide_same", "scale=in_range=limited:out_range=full"),
             ("narrow", "scale=320:192:in_range=pc:out_range=tv:flags=bilinear")]
    bad = []
    for name, spec in cases:
        for full in ([], ["-color_range", "pc"]):
            args = ["-i", "a.mp4", "-filter_complex", f"[0:v]{spec}[v]", "-map", "[v]", "-c:v", "ffv1", *full]
            tail = f"{name}{'_full' if full else ''}.mkv"
            base.ffmpeg(*args, f"ff_{tail}")
            base.convert(*args, f"out_{tail}")
            base.differ_times(name, base.times(f"out_{tail}"), base.times("a.mp4"))
            got, want = base.pixels(f"out_{tail}"), base.pixels(f"ff_{tail}")
            most = 0 if graphs.SAME_ROUNDING or name == "wide_same" else 2 if full and name == "narrow" else 1
            worst = max((abs(x - y) for x, y in zip(got, want)), default=0)
            if len(got) != len(want) or worst > most:
                bad.append(f"{name}{''.join(full)} by {worst}")
    assert not bad, f"{bad} differ from FFmpeg"
    print(f"PASS {2 * len(cases)} graphs: scale from one range to another", flush=True)


def refusals():
    ab = i("a.mp4", "b.mp4")
    pair = ["blend=all_mode=nosuch", "blend=all_opacity=2", "blend=all_expr='A+'", "blend=all_expr=nosuch(A)", "blend=bogus=1",
            "xstack=inputs=2:layout=0_0", "xstack=inputs=2:layout=0_0|w9_0", "xstack=inputs=2:layout=a_b|0_0",
            "xstack=inputs=2:layout=0_0|9999_0", "xstack=grid=0x2", "xstack=grid=2", "xstack=grid=2x1:layout=0_0|w0_0"]
    alone = ["tblend=all_mode=nosuch", "lut=y=nosuch", "lutrgb=r='1/0*0'", "lutrgb=q=1", "geq", "geq='p(X'", "geq=lum=1:r=1",
             "geq='nosuch(X,Y)'", "colorkey=nocolor", "colorkey=red:2", "chromakey=red:-1", "chromakey=red:0.1:3",
             "noise=alls=101", "noise=allf=q", "noise=alls=-1", "lenscorrection=k1=5", "lenscorrection=i=cubic",
             "deshake=edge=none", "deshake=rx=65", "deshake=filename=log.txt", "deshake=search=most",
             "lenscorrection=fc=nocolor", "perspective=x0=nosuch", "perspective=eval=frame", "perspective=interpolation=none",
             "perspective=x0=0:y0=0:x1=0:y1=0:x2=0:y2=0:x3=0:y3=0"]
    cases = [(ab, f"[0:v][1:v]{spec}") for spec in pair] + [(i("a.mp4"), f"[0:v]{spec}") for spec in alone]
    for args, graph in cases:
        base.refuse(*args, "-filter_complex", graph, "bad.mkv", output="bad.mkv")
    print(f"PASS {len(cases)} wrong graphs are refused", flush=True)


if __name__ == "__main__":
    graphs.main((blends, tables, keys, moved, steadied, turned, ranges, refusals))
