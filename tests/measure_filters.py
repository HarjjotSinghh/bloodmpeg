"""Compare what the measuring filters report, and what the sifting ones keep, with FFmpeg.

Usage: python3 tests/measure_filters.py /absolute/path/to/bmpeg
Every line must be equal from the first letter to the last, apart from the part in brackets in
front, and the pictures must pass through unchanged.
"""
import functools
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import graphs
from graphs import base, i


def written(name):
    """The output both programs write. The reports do not depend on it."""
    return ["-an", "-c:v", "ffv1", "-pix_fmt", "yuv420p", f"{name}.mkv"]


def make(path, graph, *options, seconds=3):
    """A fixture: the pictures of `graph` in H.264."""
    base.ffmpeg("-f", "lavfi", "-i", graph, "-t", str(seconds), "-c:v", "libx264", "-pix_fmt", "yuv420p", *options, path)


def report(text, name):
    """What `name` printed, without the brackets in front."""
    lines = text.decode(errors="replace").splitlines()
    return [line.split("] ", 1)[1] for line in lines if re.match(rf"\[(Parsed_)?{name}(_\d+)?( @ \w+)?\] ", line)]


def drawn(label, ours, reference):
    """For pictures that start as RGB: equal on x86, and at most 1 away on other processors, where the C
    code of FFmpeg's scaler rounds in another way (see SCALED in graphs.py)."""
    if graphs.SAME_ROUNDING:
        return base.same_video(label, ours, reference)
    assert base.size(ours) == base.size(reference), (label, base.size(ours), base.size(reference))
    graphs.near_chroma(label, ours, reference, 0)


def both(label, filter_, inputs, option, spec, few=1, same=base.same_video):
    """Runs one command with both programs and compares the reports and the pictures."""
    ref = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", *inputs, option, spec, *written(f"ref_{label}")],
                         check=True, capture_output=True, timeout=300).stderr
    got = base.bmpeg(*inputs, option, spec, *written(f"out_{label}"))
    assert got.returncode == 0, (label, got.stderr[-600:])
    ours, theirs = report(got.stderr, filter_), report(ref, filter_)
    assert len(theirs) >= few, (label, "FFmpeg reported", theirs)
    for a, b in zip(ours, theirs):
        assert a == b, (label, "ours", a, "FFmpeg", b)
    assert len(ours) == len(theirs), (label, len(ours), "lines, FFmpeg", len(theirs), ours[-1:], theirs[-1:])
    same(label, f"out_{label}.mkv", f"ref_{label}.mkv")


def crops():
    make("boxed.mp4", "testsrc2=s=176x112:r=25,pad=240:180:30:36,fade=in:d=0.6")
    make("black.mp4", "color=black:s=64x48:r=25", seconds=1)
    make("grow.mp4", "color=black:s=160x120:r=10[b];color=white:s=40x30:r=10[w];[b][w]overlay=x=60-n*3:y=45-n")
    cases = [("crop_plain", "boxed.mp4", "cropdetect"), ("crop_named", "boxed.mp4", "cropdetect=limit=24:round=2:reset=0"),
             ("crop_order", "boxed.mp4", "cropdetect=0.1:4:5:0"), ("crop_odd", "boxed.mp4", "cropdetect=limit=24/255:round=3:skip=10"),
             ("crop_count", "boxed.mp4", "cropdetect=reset_count=7:max_outliers=3"), ("crop_black", "black.mp4", "cropdetect"),
             ("crop_grow", "grow.mp4", "cropdetect=round=0"), ("crop_reset", "grow.mp4", "cropdetect=24:2:1"),
             ("crop_when", "boxed.mp4", "cropdetect=enable='between(t,1,2)'"), ("crop_high", "boxed.mp4", "cropdetect=limit=200"),
             ("crop_chain", "boxed.mp4", "fps=10,hflip,cropdetect=round=8,select='not(mod(n,3))+gt(n,27)'")]
    for name, path, spec in cases:
        both(name, "cropdetect", i(path), "-vf", spec)
    both("crop_graph", "cropdetect", i("boxed.mp4"), "-filter_complex", "[0:v]split[a][b];[b]cropdetect[c];[a][c]hstack")
    print(f"PASS {len(cases) + 1} reports of cropdetect", flush=True)


def blacks():
    make("dark.mp4", "testsrc2=s=160x120:r=25,drawbox=c=black:t=fill:enable='lt(t,0.6)+between(t,1,1.7)+gt(t,2.3)'")
    make("half.mp4", "testsrc2=s=160x120:r=30000/1001,drawbox=w=iw*0.9:c=black:t=fill:enable='between(t,0.5,1.5)'", "-bf", "3")
    cases = [("black_plain", "dark.mp4", "blackdetect=d=0.5"), ("black_order", "dark.mp4", "blackdetect=0.1:0.9:0.05"),
             ("black_names", "half.mp4", "blackdetect=black_min_duration=0.2:picture_black_ratio_th=0.85:pixel_black_th=0.2"),
             ("black_end", "black.mp4", "blackdetect=d=0.3"), ("black_chain", "dark.mp4", "fps=10,blackdetect=d=0.2,hflip"),
             ("black_late", "half.mp4", "setpts=PTS+3/TB,blackdetect=d=0.2:pic_th=0.8")]
    for name, path, spec in cases:
        both(name, "blackdetect", i(path), "-vf", spec)
    quiet = base.bmpeg(*i("dark.mp4"), "-vf", "blackdetect", *written("quiet"))
    assert quiet.returncode == 0 and not report(quiet.stderr, "blackdetect"), quiet.stderr[-400:]
    print(f"PASS {len(cases) + 1} reports of blackdetect", flush=True)


def freezes():
    make("still.mp4", "testsrc2=s=160x120:r=25:d=1,tpad=start_mode=clone:start_duration=1.2:stop_mode=clone:stop_duration=1.6", seconds=5)
    make("calm.mp4", "color=gray:s=160x120:r=30000/1001,noise=alls=4:allf=t")
    cases = [("freeze_plain", "still.mp4", "freezedetect=d=1"), ("freeze_order", "still.mp4", "freezedetect=-50dB:0.4"),
             ("freeze_names", "calm.mp4", "freezedetect=noise=0.02:duration=0.5"), ("freeze_tight", "still.mp4", "freezedetect=n=-65dB:d=0.3"),
             ("freeze_chain", "still.mp4", "fps=10,freezedetect=n=0.003:d=0.5,vflip")]
    for name, path, spec in cases:
        both(name, "freezedetect", i(path), "-vf", spec)
    print(f"PASS {len(cases)} reports of freezedetect", flush=True)


def black_frames():
    # B-frames that are used and unused, open groups of pictures, and pictures from no video file.
    make("open.mp4", "testsrc2=s=160x120:r=25,drawbox=c=black:t=fill:enable='gt(t,0.4)'", "-bf", "3", "-b_strategy", "0",
         "-x264-params", "open-gop=1:keyint=12:b-pyramid=normal")
    cases = [("frame_plain", "dark.mp4", "blackframe"), ("frame_order", "half.mp4", "blackframe=80:40"),
             ("frame_all", "open.mp4", "blackframe=amount=0"), ("frame_names", "open.mp4", "blackframe=amount=90:threshold=20"),
             ("frame_chain", "open.mp4", "fps=10,hflip,blackframe=0")]
    for name, path, spec in cases:
        both(name, "blackframe", i(path), "-vf", spec)
    both("frame_still", "blackframe", ["-loop", "1", "-t", "0.4", *i("logo.png")], "-vf", "blackframe=0", same=drawn)
    both("frame_made", "blackframe", ["-f", "lavfi", "-t", "0.4", *i("color=black:s=64x48:r=25")], "-vf", "blackframe")
    print(f"PASS {len(cases) + 2} reports of blackframe", flush=True)


@functools.cache
def pairs():
    """Two copies of one film, a short copy, and one at another rate."""
    film = "testsrc2=s=162x122:r=25"
    make("fine.mp4", film, "-crf", "18")
    make("poor.mp4", film, "-crf", "42", "-bf", "2")
    make("brief.mp4", film, "-crf", "36", seconds=1)
    make("slow.mp4", "testsrc2=s=162x122:r=10", "-crf", "30")


def compared(filter_, extra):
    """The cases that all filters with a reference share, and `extra` options of this one."""
    both_in = [*i("poor.mp4"), *i("fine.mp4")]
    short = [*i("poor.mp4"), *i("brief.mp4")]
    cases = [("plain", both_in, ""), ("same", [*i("fine.mp4"), *i("fine.mp4")], ""), ("short", short, ""),
             ("stop", short, "=shortest=1"), ("all", short, "=eof_action=endall"), ("pass", short, "=eof_action=pass"),
             ("once", short, "=repeatlast=0"), ("when", both_in, "=enable='between(t,1,2)'"), ("slow", [*i("fine.mp4"), *i("slow.mp4")], "")]
    cases += [(f"more{n}", both_in, spec) for n, spec in enumerate(extra)]
    for name, inputs, spec in cases:
        both(f"{filter_}_{name}", filter_, inputs, "-filter_complex", f"[0:v][1:v]{filter_}{spec}")
    both(f"{filter_}_split", filter_, i("poor.mp4"), "-filter_complex", f"[0:v]split[a][b];[b]hflip[c];[a][c]{filter_}")
    print(f"PASS {len(cases) + 1} reports of {filter_}", flush=True)


def stats(filter_, option, inputs, graph):
    """Compares the file with a line for each frame."""
    for name, run in (("ref", base.ffmpeg), ("out", base.bmpeg)):
        done = run(*inputs, "-filter_complex", graph.replace("FILE", f"{name}_{option}.log"), *written(f"{name}_{option}"))
        assert name == "ref" or done.returncode == 0, (option, done.stderr[-600:])
    ours, theirs = (Path(f"{n}_{option}.log").read_text().splitlines() for n in ("out", "ref"))
    assert len(theirs) > 5
    for a, b in zip(ours, theirs):
        assert a == b, (option, "ours", a, "FFmpeg", b)
    assert len(ours) == len(theirs), (option, len(ours), len(theirs))
    print(f"PASS the stats file {option}", flush=True)


def noise_ratio():
    pairs()
    two = [*i("poor.mp4"), *i("fine.mp4")]
    compared("psnr", ["=stats_version=2"])
    both("psnr_alpha", "psnr", two, "-filter_complex", "[0:v]format=yuva420p[a];[1:v]format=yuva420p[b];[a][b]psnr")
    stats("psnr", "psnr_one", two, "[0:v][1:v]psnr=f=FILE")
    stats("psnr", "psnr_two", two, "[0:v][1:v]psnr=stats_file=FILE:stats_version=2:output_max=1")
    base.refuse(*two, "-filter_complex", "[0:v][1:v]psnr=f=fine.mp4", "bad.mkv", output="bad.mkv")
    assert Path("fine.mp4").stat().st_size > 1000
    for spec in ("psnr=stats_version=3", "psnr=f=x.log:output_max=1", "psnr=eof_action=never", "[1:v]scale=80:60[s];[0:v][s]psnr"):
        base.refuse(*two, "-filter_complex", spec if "[" in spec else "[0:v][1:v]" + spec, "bad.mkv", output="bad.mkv")


def structure():
    pairs()
    compared("ssim", [])
    stats("ssim", "ssim_one", [*i("poor.mp4"), *i("fine.mp4")], "[0:v][1:v]ssim=stats_file=FILE")


def equal_share():
    pairs()
    compared("identity", [])


def sifted(name, inputs, option, spec, same=base.same_video):
    """The same pictures at the same times."""
    base.ffmpeg(*inputs, option, spec, *written(f"ref_{name}"))
    done = base.bmpeg(*inputs, option, spec, *written(f"out_{name}"))
    assert done.returncode == 0, (name, done.stderr[-600:])
    same(name, f"out_{name}.mkv", f"ref_{name}.mkv")


def alikes():
    """Pictures that repeat: held for some time, and three film pictures in every four."""
    make("held.mp4", "testsrc2=s=162x122:r=7,fps=25,noise=alls=3:allf=t", "-crf", "20")
    make("film.mp4", "testsrc2=s=162x122:r=24,fps=30", "-crf", "24", seconds=4)
    make("mix.mp4", "testsrc2=s=162x122:r=30,select='not(gt(n,45)*eq(mod(n,5),4))',fps=30", "-crf", "24", seconds=4)
    chain = "setpts=N/FRAME_RATE/TB"
    cases = [("plain", "held.mp4", "mpdecimate"), ("again", "held.mp4", f"mpdecimate,{chain}"), ("most", "held.mp4", "mpdecimate=max=2"),
             ("apart", "held.mp4", "mpdecimate=max=-2"), ("keep", "held.mp4", "mpdecimate=keep=1"), ("tight", "held.mp4", "mpdecimate=hi=200:lo=60:frac=0.1"),
             ("unique", "held.mp4", "mpdecimate=mode=1:min=2"), ("twice", "film.mp4", f"hflip,mpdecimate,{chain},mpdecimate=max=1")]
    for name, path, spec in cases:
        sifted(f"alike_{name}", i(path), "-vf", spec)
    sifted("alike_graph", [*i("held.mp4"), *i("fine.mp4")], "-filter_complex", "[0:v]mpdecimate[a];[1:v][a]overlay")
    print(f"PASS {len(cases) + 1} films with mpdecimate", flush=True)


def cycles():
    cases = [("plain", "film.mp4", "decimate"), ("cycle", "film.mp4", "decimate=cycle=4"), ("luma", "film.mp4", "decimate=chroma=0:blockx=16:blocky=8"),
             ("scene", "film.mp4", "decimate=dupthresh=0:scthresh=1"), ("mixed", "mix.mp4", "decimate=mixed=1"), ("late", "film.mp4", "setpts=PTS+1.03/TB,decimate")]
    for name, path, spec in cases:
        sifted(f"cycle_{name}", i(path), "-vf", spec)
    print(f"PASS {len(cases)} films with decimate", flush=True)


def waves():
    """Sound drawn as a moving wave, alone and over a video. The input is free of loss, so both draw the same samples."""
    tone = "aevalsrc='0.7*sin(2*PI*220*t)*sin(3*t)|0.9*sin(2*PI*90*t)*cos(2*t)'"
    base.ffmpeg("-f", "lavfi", "-i", tone + ":s=44100:d=2", "tone.wav")
    base.ffmpeg("-i", "tone.wav", "tone.flac")
    base.ffmpeg("-f", "lavfi", "-i", "aevalsrc='0.8*sin(2*PI*50*t)*sin(5*t)':s=8000:d=1.3", "mono.wav")
    cases = [("plain", "tone.wav", "showwaves"), ("flac", "tone.flac", "showwaves=s=320x120:mode=line"), ("joined", "tone.wav", "showwaves=s=320x120:mode=p2p"),
             ("centred", "tone.wav", "showwaves=s=320x120:mode=cline:rate=30"), ("number", "tone.wav", "showwaves=s=320x120:mode=3:r=30000/1001"),
             ("log", "tone.wav", "showwaves=s=320x120:mode=line:scale=log"), ("sqrt", "tone.wav", "showwaves=s=320x120:mode=p2p:scale=sqrt"),
             ("cbrt", "tone.wav", "showwaves=s=320x120:mode=cline:scale=cbrt"), ("logs", "tone.wav", "showwaves=s=320x120:scale=log"),
             ("split", "tone.wav", "showwaves=s=320x120:mode=line:split_channels=1"), ("halves", "tone.wav", "showwaves=s=320x122:mode=cline:split_channels=1:colors=white|0x3366ff"),
             ("colors", "tone.wav", "showwaves=s=320x120:mode=cline:colors=orange@0.5|cyan"), ("full", "tone.wav", "showwaves=s=320x120:mode=p2p:draw=full"),
             ("mono", "mono.wav", "showwaves=s=200x100:mode=line"), ("samples", "tone.wav", "showwaves=s=320x120:n=5:mode=line"),
             ("share", "mono.wav", "showwaves=s=200x100:n=3/2:mode=cline"), ("slow", "mono.wav", "showwaves=s=64x64:r=10:mode=p2p")]
    for name, path, spec in cases:
        sifted(f"wave_{name}", i(path), "-filter_complex", f"[0:a]{spec}", same=drawn)
    sifted("wave_over", [*i("a.mp4"), *i("tone.wav")], "-filter_complex",
           "[1:a]showwaves=s=176x60:mode=line:colors=white[w];[0:v][w]overlay=0:main_h-overlay_h:shortest=1", same=drawn)
    sifted("wave_chain", i("tone.wav"), "-filter_complex", "[0:a]showwaves=s=320x120:mode=cline:rate=25,format=yuv420p,hflip", same=drawn)
    print(f"PASS {len(cases) + 2} films with showwaves", flush=True)


def whole_waves():
    """The whole sound in one PNG file with a transparent ground."""
    cases = [("plain", "tone.wav", ""), ("split", "tone.wav", "=split_channels=1:s=640x320"), ("colors", "tone.wav", "=colors=white|red@0.4:s=300x100"),
             ("peak", "tone.wav", "=filter=peak:draw=full:s=300x100"), ("log", "mono.wav", "=scale=log:s=300x100"), ("sqrt", "mono.wav", "=scale=sqrt:s=300x100"),
             ("cbrt", "tone.wav", "=scale=cbrt:s=302x102"), ("mono", "mono.wav", "=s=300x100")]
    for name, path, spec in cases:
        shape = []
        for file, run in ((f"ref_{name}.png", base.ffmpeg), (f"out_{name}.png", base.bmpeg)):
            done = run(*i(path), "-filter_complex", f"[0:a]showwavespic{spec}", "-frames:v", "1", file)
            assert run is base.ffmpeg or done.returncode == 0, (name, done.stderr[-600:])
            shape.append(subprocess.run(["ffmpeg", "-v", "error", "-i", file, "-f", "rawvideo", "-pix_fmt", "rgba", "-"], check=True, capture_output=True).stdout)
        assert len(shape[0]) == len(shape[1]) and any(shape[0]), (name, len(shape[0]), len(shape[1]))
        assert shape[0] == shape[1], (name, sum(a != b for a, b in zip(*shape)), "bytes differ")
    print(f"PASS {len(cases)} pictures with showwavespic", flush=True)


def usual():
    """The common form without a file: only the reports count."""
    pairs()
    two = [*i("poor.mp4"), *i("fine.mp4")]
    cases = [("cropdetect", i("boxed.mp4"), "-vf", "cropdetect"), ("blackdetect", i("dark.mp4"), "-vf", "blackdetect=d=0.05"),
             ("freezedetect", i("still.mp4"), "-vf", "freezedetect=n=0.003:d=0.5"),
             ("psnr", two, "-lavfi", "psnr"), ("ssim", two, "-lavfi", "[0:v][1:v]ssim"), ("identity", two, "-filter_complex", "identity")]
    for name, inputs, option, spec in cases:
        end = ["-an", "-f", "null", "-"]
        ref = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", *inputs, option, spec, *end], check=True, capture_output=True, timeout=300).stderr
        got = base.bmpeg(*inputs, option, spec, *end)
        assert got.returncode == 0, (name, got.stderr[-600:])
        ours, theirs = report(got.stderr, name), report(ref, name)
        assert theirs and ours == theirs, (name, "ours", ours[-3:], "FFmpeg", theirs[-3:])
    print(f"PASS {len(cases)} reports without an output file", flush=True)


def refusals():
    wrong = ["cropdetect=mode=mvedges", "cropdetect=mode=grey", "cropdetect=bogus=1", "cropdetect=limit=70000",
             "cropdetect=round=-1", "cropdetect=limit=x", "blackdetect=d=-1", "blackdetect=pic_th=2",
             "blackdetect=enable=1", "freezedetect=d=x", "freezedetect=n=2", "blackframe=amount=101",
             "blackframe=threshold=256", "psnr", "mpdecimate=frac=2", "mpdecimate=min=0", "decimate=cycle=1",
             "decimate=blockx=12", "decimate=ppsrc=1", "decimate=dupthresh=x"]
    for spec in wrong:
        base.refuse(*i("a.mp4"), "-vf", spec, "bad.mkv", output="bad.mkv")
    sound = ["[0:a]showwaves=mode=x", "[0:a]showwaves=s=0x10", "[0:a]showwaves=n=0/0", "[0:a]showwaves=rate=0", "[0:a]showwaves=filter=peak",
             "[0:v]showwaves", "[0:a]showwavespic=mode=line", "[0:a]showwavespic=scale=no", "[0:a]showwavespic=colors=nocolor", "[0:v]showwavespic"]
    for graph in sound:
        base.refuse(*i("a.mp4"), "-filter_complex", graph, "bad.mkv", output="bad.mkv")
    print(f"PASS {len(wrong) + len(sound)} wrong options are refused", flush=True)


if __name__ == "__main__":
    graphs.main((crops, blacks, freezes, black_frames, noise_ratio, structure, equal_share, alikes, cycles, waves, whole_waves, usual, refusals))
