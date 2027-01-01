#!/usr/bin/env python3
"""Compare the filters for interlaced pictures with FFmpeg: every pixel and time must be equal.

Usage: python3 tests/interlace.py /absolute/path/to/bmpeg
Needs ffmpeg and ffprobe on PATH.

FFmpeg's fieldorder does not take 4:2:0, so FFmpeg scales chroma to 4:2:2 and back around it. bmpeg rounds
as the x86 code of FFmpeg's scaler does. Other processors use its C code, which rounds some samples 1 away.
"""
import multi_input as base
import graphs


def fixtures():
    base.make("a.mp4", 0, rate=25, seconds=0.8)
    base.make("b.mp4", 1, rate=25, seconds=0.6, size=(334, 190))
    # Moving noise: every guess of a deinterlacer meets an edge.
    base.ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30:duration=0.5,noise=alls=40:allf=t,rotate=t*3",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "n.mp4")
    base.ffmpeg("-i", "a.mp4", "-frames:v", "1", "-c:v", "copy", "one.mp4")


WEAVE = "interlace=lowpass=off,"
FILTERS = (
    ["yadif", "yadif=1", "yadif=2", "yadif=3", "yadif=0:tff", "yadif=0:bff", "yadif=1:bff", "yadif=send_field:0:all",
     "yadif=deint=interlaced", "yadif=1:-1:1", "setfield=bff,yadif", "setfield=bff,yadif=1:auto:interlaced",
     "setfield=tff,yadif=deint=interlaced", "setfield=tff,setfield=prog,yadif=deint=1", WEAVE + "yadif=1", WEAVE + "yadif=3:bff",
     "yadif=enable='between(t,0.1,0.3)'", "yadif=1:enable='gt(n,4)'", "scale=214:122:flags=neighbor,yadif=1"]
    + ["bwdif", "bwdif=0", "bwdif=1:bff", "bwdif=send_field:tff:all", "setfield=bff,bwdif=1:-1:1", "bwdif=deint=interlaced",
       WEAVE + "bwdif", WEAVE + "bwdif=0", "bwdif=0:enable='lt(t,0.2)'"]
    + ["setfield=tff"]
    # FFmpeg's fieldorder gives 4:2:2, which FFV1 would keep; bmpeg always goes back to 4:2:0.
    + [f"{spec},format=yuv420p" for spec in ("setfield=bff,fieldorder=tff", "setfield=tff,fieldorder=bff", "fieldorder=bff",
                                             "setfield=0,fieldorder", "setfield=tff,fieldorder=bff,format=yuv420p,hflip")]
    + ["interlace", "interlace=bff", "interlace=tff:off", "interlace=lowpass=complex", "interlace=bff:2"]
    + [f"tinterlace={mode}" for mode in ("merge", "drop_even", "drop_odd", "pad", "interleave_top", "interleave_bottom",
                                        "interlacex2", "mergex2")]
    + ["tinterlace=4:vlpf", "tinterlace=5:flags=cvlpf", "tinterlace=6,yadif=0:tff:1", "tinterlace=0,yadif=0:-1:1", "tinterlace=3,yadif=0:-1:1",
       "tinterlace=7,yadif=0:-1:1", "tinterlace=5,yadif=1:-1:1", "tinterlace=1,yadif=0:-1:1", "setfield=tff,tinterlace=6",
       "fps=25,tinterlace=interlacex2", "tinterlace"])


def compare(label, source, spec):
    try:
        base.video_case(label, [source], f"[0:v]{spec}")
    except AssertionError:
        if graphs.SAME_ROUNDING or "fieldorder" not in spec:
            raise
        chroma_one_away(label, f"out_{label}.mkv", f"ref_{label}.mkv")


def chroma_one_away(label, out, ref):
    """Equal times, equal luma, and chroma at most 1 away."""
    base.differ_times(label, base.times(out), base.times(ref))
    width, height = base.size(ref)
    a, b = base.pixels(out), base.pixels(ref)
    assert base.size(out) == (width, height) and len(a) == len(b), (label, "size", base.size(out), len(a), len(b))
    luma, frame = width * height, width * height * 3 // 2
    for at in range(0, len(b), frame):
        assert a[at:at + luma] == b[at:at + luma], (label, "luma differs in frame", at // frame)
        away = max(abs(i - j) for i, j in zip(a[at + luma:at + frame], b[at + luma:at + frame]))
        assert away <= 1, (label, "chroma is", away, "away in frame", at // frame)


def every(cases):
    """Runs all cases before failing, so that one run shows every difference."""
    failed = []
    for label, source, spec in cases:
        try:
            compare(label, source, spec)
        except AssertionError as error:
            failed.append((label, source, spec, str(error)[:300]))
    for case in failed:
        print("  ", *case)
    assert not failed, f"{len(failed)} differ"


def exact():
    every((f"{source[0]}{n}", source, spec) for source in ("n.mp4", "a.mp4", "b.mp4") for n, spec in enumerate(FILTERS))
    print(f"PASS {len(FILTERS)} filters for interlaced pictures on 3 films, every pixel equals FFmpeg")


def odd_sizes():
    specs = ["yadif=1", "bwdif", "interlace", "tinterlace=4"]
    grow = "scale=iw*2:ih*2:flags=neighbor"  # the output file needs an even size
    every((f"o{n}{m}", "n.mp4", f"scale={size}:flags=neighbor,{spec},{grow}") for n, spec in enumerate(specs)
          for m, size in enumerate(("33:17", "35:19", "16:9")))
    every((f"p{n}", "n.mp4", f"scale={size}:flags=neighbor,interlace=lowpass=2,{grow}") for n, size in enumerate(("33:17", "16:11")))
    print(f"PASS {len(specs)} filters at 3 odd sizes")


def plain():
    """The same filters in -vf, and one picture alone."""
    for n, spec in enumerate(["yadif", "yadif=1,hflip", "bwdif=0,scale=160:90:flags=neighbor", "interlace,yadif"]):
        base.ffmpeg("-i", "n.mp4", "-vf", spec, "-an", "-c:v", "ffv1", f"ref_v{n}.mkv")
        base.convert("-i", "n.mp4", "-vf", spec, "-an", "-c:v", "ffv1", f"out_v{n}.mkv")
        base.same_video(spec, f"out_v{n}.mkv", f"ref_v{n}.mkv")
    every((f"one{n}", "one.mp4", spec) for n, spec in enumerate(["yadif", "bwdif=0", "bwdif", "yadif=1"]))
    print("PASS deinterlacing in -vf and of a single picture")


def refusals():
    cases = [("yadif=9", "mode"), ("yadif=deint=maybe", "deint"), ("yadif=parity=up", "parity"), ("bwdif=2", "mode"),
             ("yadif=bogus=1", "bogus"), ("setfield=up", "mode"), ("fieldorder=up", "order"), ("interlace=lowpass=3", "lowpass"),
             ("tinterlace=8", "mode"), ("tinterlace=flags=exact_tb", "exact_tb"), ("scale=4:4,yadif", "at least"),
             ("setfield=bff,interlace", "already"), ("tinterlace=6,yadif", "interlacex2"), ("scale=32:10,interlace=lowpass=2", "at least 11"),
             ("scale=32:17,setfield=tff,fieldorder=bff", "even")]
    for spec, reason in cases:
        base.refuse("-i", "a.mp4", "-filter_complex", f"[0:v]{spec}[v]", "-map", "[v]", "refused.mkv", output="refused.mkv", text=reason)
    base.refuse("-i", "one.mp4", "-vf", "interlace", "refused.mkv", output="refused.mkv", text="two pictures")
    print(f"PASS {len(cases) + 1} refusals")


if __name__ == "__main__":
    graphs.fixtures = fixtures
    graphs.main((exact, odd_sizes, plain, refusals))
