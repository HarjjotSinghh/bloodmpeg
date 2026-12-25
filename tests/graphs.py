"""Compare bmpeg filter graphs with timing filters, sound chains, stills and MOV, MKV and TS inputs.

Usage: python3 tests/graphs.py /absolute/path/to/bmpeg
Needs ffmpeg and ffprobe on PATH. Fixtures are generated test patterns and sine tones.

Both programs write FFV1 in MKV. The packet times must be equal to the millisecond. The pixels must
be equal too, except where a case states the smallest PSNR that is accepted: that is for filters
that work in RGB or with alpha, where the pictures of the two programs may differ by rounding.
"""
import math
import os
import platform
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import multi_input as base

ONLY = os.environ.get("BMPEG_TEST_ONLY")
# bmpeg rounds after each step of a blend, as FFmpeg does on x86. On other processors the C compiler
# joins a multiplication and an addition into one step, so FFmpeg itself gives other pictures there.
SAME_ROUNDING = platform.machine() in ("x86_64", "AMD64")
# Options for the cases that scale a picture or turn RGB into YUV. bmpeg rounds there as the x86 code of
# FFmpeg's scaler does, and must be equal to it. The C code for other processors gives some samples the
# next value, so there every sample may be 1 away.
SCALED = {} if SAME_ROUNDING else {"chroma": 0}


def psnr(got, want):
    if got == want:
        return 99.0, 0
    worst = total = 0
    for a, b in zip(got, want):
        d = abs(a - b)
        total += d * d
        worst = max(worst, d)
    return 10 * math.log10(255 * 255 * len(want) / total), worst


def near_chroma(label, out, ref, most, noise=False):
    """Equal times and equal luma, with chroma that is at most `most` away.

    Where FFmpeg rounds blends in another way, luma may be 1 away and chroma 1 more. `noise` is for a
    picture made of random dots: its dots are then elsewhere, so only the mean of each frame is compared.
    """
    base.differ_times(label, base.times(out), base.times(ref))
    width, height = base.size(ref)
    a, b = base.pixels(out), base.pixels(ref)
    assert len(a) == len(b), (label, "length", len(a), len(b))
    frame, luma = width * height * 3 // 2, width * height
    for at in range(0, len(b), frame):
        for name, start, end, limit in (("luma", at, at + luma, 0), ("chroma", at + luma, at + frame, most)):
            x, y = a[start:end], b[start:end]
            if x == y:
                continue
            if noise and not SAME_ROUNDING:
                away, limit = abs(sum(x) - sum(y)) / len(y), 2
            else:
                away = max(abs(i - j) for i, j in zip(x, y))
                limit += 0 if SAME_ROUNDING else 1
            assert away <= limit, (label, name, "is", away, "away in frame", at // frame)


def case(label, args, graph, extra=(), floor=None, chroma=None, sound=False, noise=False, reference=()):
    """One graph through both programs. `args` are the inputs with their options, and `reference` holds
    options of the first input for FFmpeg alone."""
    ref, out = f"ref_{label}.mkv", f"out_{label}.mkv"
    base.ffmpeg(*reference, *args, "-filter_complex", graph, *extra, *(() if sound else ("-an",)),
                "-c:v", "ffv1", "-pix_fmt", "yuv420p", *(("-c:a", "aac", "-b:a", "128k") if sound else ()), ref)
    base.convert(*args, "-filter_complex", graph, *extra, *(() if sound else ("-an",)), "-c:v", "ffv1", out)
    if chroma is not None:
        near_chroma(label, out, ref, chroma, noise)
    elif floor is None:
        base.same_video(label, out, ref)
    else:
        base.differ_times(label, base.times(out), base.times(ref))
        a, b = base.pixels(out), base.pixels(ref)
        assert len(a) == len(b), (label, "length", len(a), len(b))
        level, worst = psnr(a, b)
        assert level >= floor, (label, "PSNR", round(level, 1), "below", floor, "largest error", worst)
    if sound:
        base.same_sound(label, out, ref)
    assert len(base.times(ref)) > 0, (label, "FFmpeg wrote no frames")


def table(title, cases):
    """Run every case even when one fails, so one run shows all differences."""
    bad = []
    for entry in cases:
        options = entry[3] if len(entry) > 3 else {}
        if ONLY and ONLY not in entry[0]:
            continue
        try:
            case(*entry[:3], **options)
        except subprocess.CalledProcessError as problem:
            bad.append(entry[0])
            print("FAIL", entry[0], "FFmpeg refused", problem.cmd[5:][:20])
        except Exception as problem:
            bad.append(entry[0])
            print("FAIL", entry[0], str(problem)[:500])
    assert not bad, f"{len(bad)} of {len(cases)} differ from FFmpeg: {bad}"
    print(f"PASS {len(cases)} graphs: {title}", flush=True)


def i(*paths):
    return base.inputs(*paths)


def fixtures():
    base.make("a.mp4", 0, rate=25, seconds=1.6)
    base.make("b.mp4", 1, rate=25, seconds=1.2, bframes=2)
    base.make("c10.mp4", 2, rate=10, seconds=1.5)
    base.make("small.mp4", 3, size=(64, 48), rate=25, seconds=0.8)
    base.make("narrow.mp4", 4, size=(80, 96), rate=25, seconds=1.0)
    base.make("t1.mp4", 0, rate=25, seconds=1.2, tone=440)
    base.make("t2.mp4", 1, rate=25, seconds=1.4, tone=660)
    base.make("t3.mp4", 2, rate=25, seconds=1.0, tone=880, channels=1)
    base.ffmpeg("-i", "t2.mp4", "-c", "copy", "t2.mov")
    base.ffmpeg("-i", "t2.mp4", "-c", "copy", "t2.mkv")
    base.ffmpeg("-i", "t2.mp4", "-c", "copy", "-muxdelay", "0", "-muxpreload", "0", "t2.ts")
    base.ffmpeg("-f", "lavfi", "-i", "sine=frequency=300:sample_rate=48000", "-t", "2", "-ac", "2", "music.wav")
    picture = "testsrc2=size=48x32:rate=1"
    base.ffmpeg("-f", "lavfi", "-i", picture, "-frames:v", "1", "-pix_fmt", "rgb24", "plain.png")
    base.ffmpeg("-f", "lavfi", "-i", picture, "-frames:v", "1", "-pix_fmt", "yuvj420p", "-q:v", "2", "photo.jpg")
    # A logo whose alpha runs from clear at the left to solid at the right.
    base.ffmpeg("-f", "lavfi", "-i", picture, "-vf",
                "format=rgba,geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':a='255*X/(W-1)'",
                "-frames:v", "1", "logo.png")
    base.ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x96:rate=1", "-frames:v", "1", "wide.png")


def branches():
    ab = i("a.mp4", "b.mp4")
    table("timing and picture filters on branches", [
        ("fps_branch", ab, "[0:v]fps=10[x];[1:v]fps=10[y];[x][y]hstack"),
        ("fps_one", ab, "[1:v]fps=5[y];[0:v][y]hstack"),
        ("fps_after", ab, "[0:v][1:v]hstack,fps=12"),
        ("fps_label", i("a.mp4"), "[0:v]fps=10[v]", {"extra": ("-map", "[v]")}),
        ("setpts_shift", ab, "[1:v]setpts=PTS+0.4/TB[y];[0:v][y]overlay=20:10"),
        ("setpts_slow", ab, "[1:v]setpts=2*PTS[y];[0:v][y]overlay=0:0"),
        ("setpts_fast", ab, "[1:v]setpts=0.5*PTS[y];[0:v][y]overlay=0:0:eof_action=pass"),
        ("trim_pair", ab, "[0:v]trim=0.2:1,setpts=PTS-STARTPTS[x];[1:v]trim=start=0.4,setpts=PTS-STARTPTS[y];[x][y]vstack"),
        ("trim_join", i("a.mp4"), "[0:v]trim=0:0.4,setpts=PTS-STARTPTS[x];[0:v]trim=0.8:1.2,setpts=PTS-STARTPTS[y];[x][y]concat=n=2:v=1:a=0"),
        ("trim_frames", ab, "[0:v]trim=start_frame=3:end_frame=20[x];[x][1:v]hstack=shortest=1"),
        ("fade_branch", ab, "[1:v]fade=in:0:10[y];[0:v][y]hstack"),
        ("fade_out", ab, "[0:v]fade=t=out:st=0.8:d=0.5[x];[x][1:v]vstack"),
        ("fade_joined", ab, "[0:v][1:v]concat=n=2:v=1:a=0,fade=in:0:5,fade=out:st=2:d=0.5"),
        ("scale_branch", ab, "[1:v]scale=64:48[y];[0:v][y]overlay=90:40", SCALED),
        ("scale_alone", i("a.mp4"), "[0:v]scale=64:48", SCALED),
        ("crop_pad", ab, "[0:v]crop=80:96:20:0[x];[1:v]crop=60:96,pad=80:96:10:0:red[y];[x][y]hstack"),
        ("transpose", i("a.mp4", "narrow.mp4"), "[1:v]transpose=1,crop=80:80[y];[0:v][y]overlay=10:8"),
        ("many_filters", ab, "[0:v]hflip,negate,boxblur=2[x];[1:v]vflip,drawbox=10:10:40:30:red[y];[x][y]hstack"),
        ("colour_filters", ab, "[0:v]eq=brightness=0.1:contrast=1.2[x];[1:v]hue=s=0[y];[x][y]vstack"),
        ("rates_joined", i("a.mp4", "c10.mp4"), "[0:v][1:v]concat=n=2:v=1:a=0,fps=20"),
        ("rates_even", i("a.mp4", "c10.mp4"), "[1:v]fps=25[y];[0:v][y]concat=n=2:v=1:a=0"),
        ("same_input", i("a.mp4"), "[0:v]split[x][y];[y]negate[z];[x][z]hstack"),
        ("split_three", i("a.mp4"), "[0:v]split=3[x][y][z];[y]hflip[q];[z]vflip[r];[x][q][r]hstack=inputs=3"),
        ("reverse", ab, "[1:v]reverse[y];[0:v][y]hstack"),
        ("boomerang", i("small.mp4"), "[0:v]split[x][y];[y]reverse[z];[x][z]concat=n=2:v=1:a=0"),
        ("quotes", ab, "[0:v]trim=start='0.2',setpts='PTS-STARTPTS'[x]; [1:v]crop='iw/2:ih:0:0'[y]; [x][y]overlay='W-w':0"),
    ])


def overlays():
    ab, asmall = i("a.mp4", "b.mp4"), i("a.mp4", "small.mp4")
    table("overlay positions, expressions and enable", [
        ("odd", asmall, "[0:v][1:v]overlay=11:7"), ("odd_x", asmall, "[0:v][1:v]overlay=x=33:y=20"),
        ("odd_neg", asmall, "[0:v][1:v]overlay=-13:-9"), ("odd_far", asmall, "[0:v][1:v]overlay=131:71"),
        ("corner", asmall, "[0:v][1:v]overlay=W-w-10:H-h-10"), ("centre", asmall, "[0:v][1:v]overlay=(W-w)/2:(H-h)/2"),
        ("main_names", asmall, "[0:v][1:v]overlay=main_w-overlay_w:main_h-overlay_h"),
        ("moves", asmall, "[0:v][1:v]overlay=x='t*60':y=10"), ("frames", asmall, "[0:v][1:v]overlay=x='n*3':y='n'"),
        ("swing", asmall, "[0:v][1:v]overlay=x='40+30*sin(t*4)':y='if(lt(t,0.5),0,30)'"),
        ("eval_init", asmall, "[0:v][1:v]overlay=x='W-w':y=5:eval=init"),
        ("enable_after", asmall, "[0:v][1:v]overlay=10:10:enable='gt(t,0.5)'"),
        ("enable_window", asmall, "[0:v][1:v]overlay=10:10:enable='between(t,0.2,0.6)'"),
        ("enable_frames", asmall, "[0:v][1:v]overlay=10:10:enable='lt(mod(n,10),5)'"),
        ("w_and_h", ab, "[0:v][1:v]overlay=x=w:y=h"), ("repeat_off", asmall, "[0:v][1:v]overlay=5:5:repeatlast=0"),
        ("slide_in", asmall, "[0:v][1:v]overlay=x='min(-w+t*200,20)':y=H-h"),
        ("outside", asmall, "[0:v][1:v]overlay=400:400"),
        ("filter_enable", i("a.mp4"), "[0:v]negate=enable='between(t,0.4,0.8)'[v]", {"extra": ("-map", "[v]")}),
        ("box_enable", i("a.mp4"), "[0:v]drawbox=10:10:50:40:red:fill:enable='gte(n,10)'[v]", {"extra": ("-map", "[v]")}),
    ])


def stills():
    a = i("a.mp4")
    table("PNG and JPEG inputs, with alpha", [
        ("png_plain", a + i("plain.png"), "[0:v][1:v]overlay=10:10", SCALED),
        ("png_logo", a + i("logo.png"), "[0:v][1:v]overlay=20:12", SCALED),
        ("png_logo_odd", a + i("logo.png"), "[0:v][1:v]overlay=21:13", SCALED),
        ("png_logo_corner", a + i("logo.png"), "[0:v][1:v]overlay=W-w-10:H-h-10", SCALED),
        ("png_logo_enable", a + i("logo.png"), "[0:v][1:v]overlay=8:8:enable='between(t,0.3,0.9)'", SCALED),
        ("png_logo_scaled", a + i("logo.png"), "[1:v]scale=96:64[l];[0:v][l]overlay=20:12", {"floor": 36}),
        ("png_logo_turned", a + i("logo.png"), "[1:v]rotate=PI/6:ow=64:oh=64[l];[0:v][l]overlay=20:12", {"floor": 34}),
        ("png_logo_turning", a + ["-loop", "1", "-t", "0.8", "-i", "logo.png"], "[1:v]rotate=t:ow=64:oh=64[l];[0:v][l]overlay=20:12", {"floor": 34}),
        ("png_logo_faint", a + i("logo.png"), "[1:v]format=rgba,colorchannelmixer=aa=0.5[l];[0:v][l]overlay=20:12", {"floor": 38}),
        ("png_edge", a + i("logo.png"), "[0:v][1:v]overlay=-10:80", SCALED),
        ("jpeg", a + i("photo.jpg"), "[0:v][1:v]overlay=10:10", {"floor": 38}),
        ("png_looped", a + ["-loop", "1", "-t", "0.8", "-i", "logo.png"], "[1:v]fade=in:0:10:alpha=1[l];[0:v][l]overlay=20:12", {"floor": 38}),
        ("png_main", ["-loop", "1", "-t", "1", "-i", "wide.png"] + i("small.mp4"), "[0:v][1:v]overlay=30:20", SCALED),
        ("png_rate", ["-loop", "1", "-framerate", "10", "-t", "1", "-i", "wide.png"] + i("small.mp4"), "[0:v][1:v]overlay=30:20", SCALED),
        ("png_intro", ["-loop", "1", "-t", "0.4", "-i", "wide.png"] + a, "[0:v][1:v]concat=n=2:v=1:a=0", SCALED),
    ])


def containers():
    rows = []
    for kind in ("mov", "mkv", "ts"):
        rows += [
            (f"{kind}_overlay", i("a.mp4", f"t2.{kind}"), "[0:v][1:v]overlay=30:20"),
            (f"{kind}_first", i(f"t2.{kind}", "small.mp4"), "[0:v][1:v]overlay=9:9"),
            (f"{kind}_fps", i(f"t2.{kind}"), "[0:v]fps=10[v]", {"extra": ("-map", "[v]")}),
            (f"{kind}_join", i("t1.mp4", f"t2.{kind}"), "[0:v][0:a][1:v][1:a]concat=n=2:v=1:a=1[v][a]",
             {"extra": ("-map", "[v]", "-map", "[a]"), "sound": True}),
        ]
    table("MOV, MKV and TS inputs", rows)


def cuts():
    table("-ss, -t and -to for each input, and -t after them", [
        ("ss_second", i("a.mp4") + ["-ss", "0.4", "-i", "b.mp4"], "[0:v][1:v]hstack"),
        ("ss_both", ["-ss", "0.2", "-i", "a.mp4", "-ss", "0.6", "-i", "b.mp4"], "[0:v][1:v]hstack"),
        ("t_second", i("a.mp4") + ["-t", "0.5", "-i", "b.mp4"], "[0:v][1:v]overlay=10:10:eof_action=pass"),
        ("ss_t", ["-ss", "0.3", "-t", "0.8", "-i", "a.mp4", "-t", "0.6", "-i", "b.mp4"], "[0:v][1:v]vstack"),
        ("ss_to", ["-ss", "0.3", "-to", "0.9", "-i", "a.mp4"] + i("b.mp4"), "[0:v][1:v]concat=n=2:v=1:a=0"),
        ("out_t", i("a.mp4", "b.mp4"), "[0:v][1:v]hstack", {"extra": ("-t", "0.7")}),
        ("out_frames", i("a.mp4", "b.mp4"), "[0:v][1:v]hstack", {"extra": ("-frames:v", "9")}),
        ("ss_sound", ["-ss", "0.5", "-i", "t1.mp4", "-t", "0.6", "-i", "t2.mp4"],
         "[0:v][0:a][1:v][1:a]concat=n=2:v=1:a=1[v][a]", {"extra": ("-map", "[v]", "-map", "[a]"), "sound": True}),
    ])


def sounds():
    pair = i("t1.mp4", "t2.mp4")
    va = {"extra": ("-map", "[v]", "-map", "[a]"), "sound": True}
    table("sound chains next to pictures", [
        ("amix", pair, "[0:v][1:v]hstack[v];[0:a][1:a]amix=inputs=2[a]", va),
        ("amix_first", pair, "[0:v][1:v]hstack[v];[0:a][1:a]amix=inputs=2:duration=first[a]", va),
        ("volume", pair, "[0:v][1:v]overlay=10:10[v];[1:a]volume=0.5[a]", va),
        ("volume_mix", pair, "[0:v]negate[v];[0:a]volume=0.8[m];[1:a]volume=0.2[n];[m][n]amix=inputs=2:duration=longest[a]",
         {"extra": ("-map", "[v]", "-map", "[a]"), "sound": True}),
        ("afade", pair, "[0:v][1:v]vstack[v];[0:a]afade=t=in:d=0.5[a]", va),
        ("adelay", pair, "[0:v][1:v]vstack[v];[1:a]adelay=300|300[d];[0:a][d]amix=inputs=2[a]", va),
        ("atrim", i("t1.mp4"), "[0:v]trim=0.2:0.8,setpts=PTS-STARTPTS[v];[0:a]atrim=0.2:0.8,asetpts=PTS-STARTPTS[a]", va),
        ("trim_twice", i("t2.mp4"), "[0:v]trim=0:0.4,setpts=PTS-STARTPTS[v0];[0:a]atrim=0:0.4,asetpts=PTS-STARTPTS[a0];"
         "[0:v]trim=0.8:1.2,setpts=PTS-STARTPTS[v1];[0:a]atrim=0.8:1.2,asetpts=PTS-STARTPTS[a1];"
         "[v0][a0][v1][a1]concat=n=2:v=1:a=1[v][a]", va),
        ("music", i("t1.mp4", "music.wav"), "[0:v]hflip[v];[0:a][1:a]amix=inputs=2:duration=first[a]", va),
        ("mapped_sound", pair, "[0:v][1:v]hstack[v]", {"extra": ("-map", "[v]", "-map", "1:a"), "sound": True}),
        ("chosen_sound", pair, "[0:v][1:v]hstack", {"sound": True}),
        ("mono_join", i("t3.mp4", "t3.mp4"), "[0:v][0:a][1:v][1:a]concat=n=2:v=1:a=1[v][a]", va),
    ])


def refusals():
    out = "bad.mkv"
    pair = i("a.mp4", "b.mp4")

    def no(graph, args=pair, extra=(), text=None):
        base.refuse(*args, "-filter_complex", graph, *extra, out, output=out, text=text)

    no("[0:v][1:v]concat=n=2:v=1:a=0", i("a.mp4", "small.mp4"), text="same size")
    no("[0:v]fps=0[x];[x][1:v]hstack")
    no("[0:v]setpts=nonsense([x];[x][1:v]hstack")
    no("[0:v]trim=start=9[x];[x][1:v]hstack")
    no("[0:v][1:v]overlay=x=nosuch:y=0")
    no("[0:v][1:v]overlay=x=1/0:y=0:eval=never")
    no("[0:v][1:v]overlay=enable='nosuch(t)'")
    no("[0:v]hflip=enable='gt(t,1)'[x];[x][1:v]hstack")
    no("[0:v][1:v]hstack[v];[0:a]volume=2[a]", extra=("-map", "[v]", "-map", "[a]"), text="no audio")
    no("[0:v]volume=2[x];[x][1:v]hstack")
    no("[0:a]fps=10[x]", i("t1.mp4"), extra=("-map", "[x]"))
    no("[0:v]split[x];[x][1:v]hstack")
    no("[0:v]split=99" + "".join(f"[s{k}]" for k in range(99)))
    no("[x]hflip[x];[x][1:v]hstack")
    no("[0:v][1:v]hstack[v];[0:v]null[v]", extra=("-map", "[v]"))
    no("[0:v][1:v]hstack", extra=("-ss", "9"))
    no("[0:v][1:v]hstack", ["-ss", "9", "-i", "a.mp4"] + i("b.mp4"))
    no("[0:v][1:v]hstack", ["-t", "0", "-i", "a.mp4"] + i("b.mp4"))
    no("[0:v][1:v]hstack", ["-ss", "1", "-to", "0.5", "-i", "a.mp4"] + i("b.mp4"))
    no("[0:v]loop=loop=-1:size=10[x];[x][1:v]hstack", text="end")
    data = Path("logo.png").read_bytes()
    Path("cut.png").write_bytes(data[:len(data) // 2])
    Path("text.png").write_bytes(b"not a picture")
    Path("cut.ts").write_bytes(Path("t2.ts").read_bytes()[:100])
    for bad in ("cut.png", "text.png", "cut.ts", "missing.png"):
        no("[0:v][1:v]overlay=0:0", i("a.mp4", bad))
    print("PASS wrong sizes, bad filters, missing sound, empty cuts and damaged inputs are refused", flush=True)


def outputs():
    """The options that follow the inputs do the same with a graph as without one."""
    pair = i("a.mp4", "b.mp4")
    heard = i("t1.mp4", "t2.mp4")
    va = ("-map", "[v]", "-map", "[a]")
    mix = "[0:v][1:v]hstack[v];[0:a][1:a]amix=inputs=2[a]"
    table("options after the inputs", [
        ("out_ss", pair, "[0:v][1:v]hstack", {"extra": ("-ss", "0.52")}),
        ("out_to", pair, "[0:v][1:v]hstack", {"extra": ("-to", "0.8")}),
        ("out_ss_to", pair, "[0:v][1:v]hstack", {"extra": ("-ss", "0.24", "-to", "0.9")}),
        ("out_ss_t", pair, "[0:v][1:v]hstack", {"extra": ("-ss", "0.24", "-t", "0.6")}),
        ("out_size", pair, "[0:v][1:v]hstack", {"extra": ("-s", "160x48"), "floor": 45}),
        ("sseof", i("a.mp4") + ["-sseof", "-0.6", "-i", "b.mp4"], "[0:v][1:v]hstack"),
        ("sound_ss", heard, mix, {"extra": (*va, "-ss", "0.4"), "sound": True}),
        ("sound_to", heard, mix, {"extra": (*va, "-to", "0.7"), "sound": True}),
        ("sound_frames", heard, mix, {"extra": (*va, "-frames:v", "9"), "sound": True}),
        ("sound_shortest", i("t1.mp4", "music.wav"), "[0:v]hflip[v];[1:a]volume=0.5[a]",
         {"extra": (*va, "-shortest"), "sound": True}),
        ("loop_shortest", i("t1.mp4"), "[0:v]loop=loop=-1:size=10[v];[0:a]volume=0.5[a]",
         {"extra": (*va, "-shortest"), "sound": True}),
    ])


def several():
    """One call with a graph can write several files, and `-y` replaces one that is there."""
    graph = "[0:v][1:v]hstack"
    base.ffmpeg(*i("a.mp4", "b.mp4"), "-filter_complex", graph, "-c:v", "ffv1", "ref_several.mkv")
    base.ffmpeg("-i", "a.mp4", "-t", "0.4", "-c:v", "ffv1", "ref_second.mkv")
    Path("first.mkv").write_bytes(b"old")
    base.convert("-y", *i("a.mp4", "b.mp4"), "-filter_complex", graph, "-c:v", "ffv1", "first.mkv", "-t", "0.4", "-map", "0:v", "-c:v", "ffv1", "second.mkv")
    base.same_video("first of two", "first.mkv", "ref_several.mkv")
    base.same_video("second of two", "second.mkv", "ref_second.mkv")
    print("PASS a graph next to a second output", flush=True)


def pictures():
    """`-frames:v 1` writes one picture of a graph."""
    for name in ("frame.png", "frame.jpg"):
        base.convert(*i("a.mp4", "logo.png"), "-filter_complex", "[0:v][1:v]overlay=20:12", "-frames:v", "1", name)
        base.ffmpeg(*i("a.mp4", "logo.png"), "-filter_complex", "[0:v][1:v]overlay=20:12", "-frames:v", "1", "-update", "1",
                    "ref_" + name)
        got, want = (base.ffmpeg("-i", p, "-pix_fmt", "rgb24", "-f", "rawvideo", "-") for p in (name, "ref_" + name))
        assert len(got) == len(want) == 160 * 96 * 3, (name, len(got), len(want))
        level, _ = psnr(got, want)
        assert level > 27, (name, "PSNR", level)
    print("PASS one picture of a graph as PNG and JPEG", flush=True)


def main(tests):
    if len(sys.argv) != 2 or not os.path.isabs(sys.argv[1]):
        sys.exit(f"usage: {Path(sys.argv[0]).name} /absolute/path/to/bmpeg")
    base.binary = sys.argv[1]
    failed = []
    with tempfile.TemporaryDirectory() as directory:
        os.chdir(directory)
        try:
            fixtures()
            for test in tests:
                try:
                    test()
                except Exception as problem:
                    failed.append(test.__name__)
                    print(f"FAIL {test.__name__}", flush=True)
                    if not isinstance(problem, AssertionError) or test.__name__ == "refusals":
                        traceback.print_exc()
                    else:
                        print(str(problem)[:600], flush=True)
        finally:
            os.chdir("/")
    if failed:
        sys.exit("failed: " + ", ".join(failed))


if __name__ == "__main__":
    main((branches, overlays, stills, containers, cuts, sounds, outputs, several, refusals, pictures))
