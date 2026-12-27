#!/usr/bin/env python3
"""Compare bmpeg -vf filters with FFmpeg on raw decoded frames.

Usage: python3 tests/filters.py /absolute/path/to/bmpeg

Each case converts a y4m fixture (testsrc2 or noise, small odd-ratio sizes) with bmpeg and
with FFmpeg, then compares every byte of every frame. `exact` cases must be identical; the
others must stay within a stated maximum error and minimum PSNR, and the worst values seen
are printed so the limits stay honest. Processors other than x86 have their own limits for `scale`:
see PLAIN_SCALES.
"""
import math
import os
import platform
import subprocess
import sys
import tempfile
from pathlib import Path

binary = Path(sys.argv[1]).resolve()
work = Path(tempfile.mkdtemp(prefix="filters-"))
SIZES = [(34, 18), (50, 30), (98, 66), (64, 48)]
FRAMES = 2


def ffmpeg(*args):
    return subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", *args],
                          check=True, capture_output=True, timeout=60).stdout


def fixture(kind, size):
    path = work / f"{kind}-{size[0]}x{size[1]}.y4m"
    if not path.exists():
        w, h = size
        source = (f"testsrc2=size={w}x{h}:rate=5" if kind == "testsrc2" else
                  f"color=c=gray:size={w}x{h}:rate=5,noise=alls=100:allf=t+u:all_seed=7")
        ffmpeg("-f", "lavfi", "-i", source, "-frames:v", str(FRAMES), "-pix_fmt", "yuv420p", str(path))
    return path


def raw(path, vf=None):
    # One filter thread: FFmpeg 9.1 gblur gives wrong rows on planes under about 11 rows when it
    # slices the picture across threads, and the one-thread result is the filter's real definition.
    args = ["-filter_threads", "1", "-i", str(path)] + (["-vf", vf] if vf else [])
    return ffmpeg(*args, "-fps_mode", "passthrough", "-pix_fmt", "yuv420p", "-f", "rawvideo", "-")


def run_bmpeg(source, spec, target):
    return subprocess.run([binary, "-i", str(source), "-vf", spec, str(target)],
                          env={**os.environ, "PATH": "/nonexistent"}, capture_output=True, timeout=60)


def bmpeg_raw(source, spec):
    target = work / "out.y4m"
    target.unlink(missing_ok=True)
    result = run_bmpeg(source, spec, target)
    assert result.returncode == 0, (spec, result.stderr)
    return raw(target)


def compare(got, want):
    assert len(got) == len(want), f"size {len(got)} != {len(want)}"
    worst = sum_sq = 0
    for a, b in zip(got, want):
        d = abs(a - b)
        worst = max(worst, d)
        sum_sq += d * d
    mse = sum_sq / max(1, len(got))
    return worst, (99.0 if mse == 0 else 10 * math.log10(255 * 255 / mse))


# (bmpeg filter, ffmpeg filter or None for the same text, max error, min PSNR); max error 0 is exact.
CASES = [
    ("scale=48:32:flags=neighbor", None, 0, 0),
    ("scale=iw*2:ih*2:flags=neighbor", None, 0, 0),
    ("scale=-2:32:flags=neighbor", None, 0, 0),
    ("scale=iw/2:ih/2:flags=neighbor", None, 0, 0),
    ("scale=48:32:flags=bilinear", None, 0, 0),
    ("scale=iw*2:ih*2:flags=bilinear", None, 0, 0),
    ("scale=48:32", None, 0, 0),
    ("scale=iw*2:ih*2", None, 0, 0),
    ("scale=iw/2:ih/2", None, 0, 0),
    ("scale=-2:32:flags=bicubic", None, 0, 0),
    ("scale=64:64:force_original_aspect_ratio=decrease", None, 0, 0),
    ("scale=48:32:flags=lanczos", None, 0, 0),
    ("scale=iw*2:ih*2:flags=lanczos", None, 0, 0),
    ("scale=w=32:h=ow/2", None, 0, 0),
    ("scale=w=oh*2:h=32", None, 0, 0),
    ("scale=48:32:flags=area", None, 0, 0),
    ("scale=48:32:flags=spline", None, 0, 0),
    ("scale=48:32:flags=gauss", None, 0, 0),
    ("scale=48:32:flags=sinc", None, 0, 0),
    ("scale=48:32:flags=bicublin", None, 0, 0),
    ("scale=iw*2:ih*2:flags=area", None, 0, 0),
    ("scale=iw*2:ih*2:flags=spline", None, 0, 0),
    ("scale=iw*2:ih*2:flags=gauss", None, 0, 0),
    ("scale=iw*2:ih*2:flags=sinc", None, 0, 0),
    ("scale=iw*2:ih*2:flags=bicublin", None, 0, 0),
    ("scale=64:iw/2+8:flags=area", None, 0, 0),
    ("scale=64:iw/2+8:flags=spline", None, 0, 0),
    ("scale=64:iw/2+8:flags=gauss", None, 0, 0),
    ("scale=64:iw/2+8:flags=sinc", None, 0, 0),
    ("scale=64:iw/2+8:flags=bicublin", None, 0, 0),
    ("scale=20:18", None, 0, 0),
    ("scale=150:16", None, 0, 0),
    ("scale=100:20:flags=bicubic+accurate_rnd", None, 0, 0),
    ("scale=48:32:flags=lanczos+accurate_rnd+bitexact", None, 0, 0),
    ("scale=48:32:flags=bitexact", None, 0, 0),
    ("scale=iw:ih:flags=lanczos", None, 0, 0),
    ("scale=iw:32", None, 0, 0),
    ("scale=64:ih", None, 0, 0),
    ("scale=48:32:flags=print_info+area+full_chroma_int", None, 0, 0),
    ("scale=out_range=pc", None, 0, 0),
    ("scale=out_range=tv", None, 0, 0),
    ("scale=in_range=tv:out_range=pc", None, 0, 0),
    ("scale=in_range=full:out_range=limited", None, 0, 0),
    ("scale=in_range=pc:out_range=jpeg", None, 0, 0),
    ("scale=48:32:in_range=limited:out_range=full", None, 0, 0),
    ("scale=48:32:in_range=pc:out_range=tv:flags=lanczos", None, 0, 0),
    ("scale=iw*2:ih*2:in_range=tv:out_range=pc:flags=bilinear", None, 0, 0),
    ("scale=48:32:in_range=tv:out_range=pc:flags=neighbor", None, 0, 0),
    ("scale=48:32:in_range=pc", None, 0, 0),
    ("pad=iw+16:ih+8:8:4:color=red", None, 0, 0),
    ("pad=iw+20:ih+10:(ow-iw)/2:(oh-ih)/2", None, 0, 0),
    ("pad=iw+20:ih+10:-1:-1:color=0x3366cc", None, 0, 0),
    ("pad=w=iw*2:h=ih", None, 0, 0),
    ("pad=w=128:h=ow/2+20", None, 0, 0),
    ("pad=112:80:x=y:y=8", None, 0, 0),
    ("pad=112:80:100:8", None, 0, 0),
    ("transpose=0", None, 0, 0),
    ("transpose=1", None, 0, 0),
    ("transpose=2", None, 0, 0),
    ("transpose=3", None, 0, 0),
    ("transpose=clock", None, 0, 0),
    ("transpose=cclock_flip", None, 0, 0),
    ("crop=iw-8:ih-4", None, 0, 0),
    ("crop=16:16", None, 0, 0),
    ("crop=w=16:h=16:x=2:y=2", None, 0, 0),
    ("crop=iw/2:ih/2:(iw-ow)/2:(ih-oh)/2", None, 0, 0),
    ("crop=iw-3:ih-3", None, 0, 0),
    ("crop=2^2^3/4:16", None, 0, 0),
    ("crop='if(0,1/0,32)':'if(1,16)'", None, 0, 0),
    ("crop='32+4*mod(-7,4)':'16*between(3,1,3)'", None, 0, 0),
    ("crop=w=16:h=ow", None, 0, 0),
    ("crop=w=16:h=16:x=y:y=2", None, 0, 0),
    ("crop='iw/2:ih:0:0'", None, 0, 0),
    ("swapuv", None, 0, 0),
    ("swapuv,hflip,swapuv", None, 0, 0),
    ("drawgrid", None, 0, 0),
    ("drawgrid=x=2:y=1:w=10:h=8:c=white", None, 0, 0),
    ("drawgrid=-2:-1:8:6:red:2", None, 0, 0),
    ("drawgrid=w=iw/3:h=ih/3:t=2:c=blue", None, 0, 0),
    ("drawgrid=21:12:8:6:cyan:1,hflip", None, 0, 0),
    ("drawbox=4:2:16:8:red:2", None, 0, 0),
    ("drawbox=x=4:y=2:w=iw-8:h=ih-4:color=0x00ff00:t=fill", None, 0, 0),
    ("drawbox=-4:-2:20:10:blue:3", None, 0, 0),
    ("drawbox", None, 0, 0),
    ("drawbox=x=4:w=0:h=0:color=white", None, 0, 0),
    ("drawbox=4:2:300:200:yellow:1", None, 0, 0),
    ("drawbox=color=0x80ff40:t=5", None, 0, 0),
    ("drawbox=5:3:11:7:cyan:2", None, 0, 0),
    ("drawbox=6:4:-2:0:green:t=2", None, 0, 0),
    ("drawbox=x=-100:y=0:w=50:h=20", None, 0, 0),
    ("drawbox=x=0:y=-100:w=50:h=20", None, 0, 0),
    ("drawbox=x=(iw-w)/2:y=(ih-h)/2:w=20:h=12", None, 0, 0),
    ("drawbox=x=(w-iw)/2:w=20:h=12:y=t", None, 0, 0),
    ("format=yuv420p", None, 0, 0),
    ("format=gray", "format=gray,format=yuv420p", 0, 0),
    ("setsar=1", None, 0, 0),
    ("setsar=r=1/1", "setsar=1", 0, 0),
    ("setdar=ratio=dar", "null", 0, 0),
    ("eq=contrast=1.3", None, 0, 0),
    ("eq=brightness=0.1", None, 0, 0),
    ("eq=contrast=0.7:brightness=-0.2", None, 0, 0),
    ("eq=saturation=1.5", None, 0, 0),
    ("eq=saturation=0", None, 0, 0),
    ("eq=gamma=2.2", None, 0, 0),
    ("eq=gamma=0.6:contrast=1.2:brightness=0.05:saturation=0.8", None, 0, 0),
    ("eq=1.5:0.1:2:1.8", None, 0, 0),
    ("boxblur=2:1", None, 0, 0),
    ("boxblur=1", None, 0, 0),
    ("boxblur=3:2:1:1", None, 0, 0),
    ("boxblur=lr=4:cr=0", None, 0, 0),
    ("boxblur=luma_radius=min(w\\,h)/8:luma_power=2", None, 0, 0),
    ("boxblur=h/2-1:1:3:1", None, 0, 0),
    ("boxblur=2:1:7:1", None, 0, 0),
    ("boxblur=min(w\\,h)/2-1:2:min(cw\\,ch)/2-1:2", None, 0, 0),
    ("hflip,vflip", None, 0, 0),
    ("gray", "lutyuv=u=128:v=128", 0, 0),
    ("negate", None, 0, 0),
    ("lutyuv=y=negval", None, 0, 0),
    ("lutyuv=y=clipval:u=negval:v=clipval", None, 0, 0),
    ("lutyuv=y=val*1.5:u=val/2+64", None, 0, 0),
    ("lutyuv=y=gammaval(0.7)", None, 0, 0),
    ("lutyuv=y=gammaval(1.8):u=128:v=maxval-val+minval", None, 0, 0),
    ("lutyuv=y=if(gt(val\\,100)\\,0\\,val)", None, 0, 0),
    ("lutyuv=y=pow(val\\,2)/255", None, 0, 0),
    ("lutyuv=y=1/3*val:u=255.9:v=0.99", None, 0, 0),
    ("lutyuv=y=-5:u=1e3", None, 0, 0),
    ("lutyuv=y=min(val\\,w*2)+h", None, 0, 0),
    ("lutyuv=y=clip(val*2\\,40\\,200)", None, 0, 0),
    ("lutyuv=y=val+60:u=val+90:v=val-90,lutyuv=u=val", None, 0, 0),
    ("lutyuv=c0=val:c1=negval:c2=val", None, 0, 0),
    ("lutyuv", None, 0, 0),
    ("hue", None, 0, 0),
    ("hue=h=30", None, 0, 0),
    ("hue=h=-90:s=0.3:b=-0.7", None, 0, 0),
    ("hue=s=0", None, 0, 0),
    ("hue=s=2", None, 0, 0),
    ("hue=s=0.5:b=0.5", None, 0, 0),
    ("hue=H=PI/3", None, 0, 0),
    ("hue=H=0.5:s=1.7", None, 0, 0),
    ("hue=h=450", None, 0, 0),
    ("hue=h=90*2:b=1.7", None, 0, 0),
    ("hue=b=2", None, 0, 0),
    ("hue=b=-3", None, 0, 0),
    ("hue=b=0.04", None, 0, 0),
    ("hue=b=-0.04", None, 0, 0),
    ("hue=s=11", None, 0, 0),
    ("hue=s=-10:b=10", None, 0, 0),
    ("hue=s=-11:b=11", None, 0, 0),
    ("hue=h=1e1:s=10", None, 0, 0),
    ("hue=h=1000080", None, 0, 0),
    ("hue=h=123456.7", None, 0, 0),
    ("unsharp", None, 0, 0),
    ("unsharp=5:5:1.5:5:5:0", None, 0, 0),
    ("unsharp=3:3:-1", None, 0, 0),
    ("unsharp=7:5:0.8", None, 0, 0),
    ("unsharp=3:7:2", None, 0, 0),
    ("unsharp=13:9:1:3:13:1", None, 0, 0),
    ("unsharp=lx=9:ly=3:la=-1.5:cx=5:cy=5:ca=1", None, 0, 0),
    ("unsharp=luma_msize_x=7:luma_msize_y=7:luma_amount=5:chroma_amount=-2", None, 0, 0),
    ("unsharp=5:5:0:3:3:0", None, 0, 0),
    ("unsharp=23:3:1:23:3:1", None, 0, 0),
    ("unsharp=5:5:0.3:5:5:0.7:5:5:1", None, 0, 0),
    ("gblur", None, 0, 0),
    ("gblur=sigma=1", None, 0, 0),
    ("gblur=sigma=2.5:steps=2", None, 0, 0),
    ("gblur=sigma=4:steps=6", None, 0, 0),
    ("gblur=sigma=3:sigmaV=0.5", None, 0, 0),
    ("gblur=sigma=2:sigmaV=0", None, 0, 0),
    ("gblur=sigma=0", None, 0, 0),
    ("gblur=sigma=2:planes=1", None, 0, 0),
    ("gblur=sigma=2:planes=6", None, 0, 0),
    ("gblur=sigma=2:planes=0", None, 0, 0),
    ("gblur=sigma=30:steps=3", None, 0, 0),
    ("gblur=1.5:2:15:0.7", None, 0, 0),
]

# bmpeg rounds like the x86 code of FFmpeg's scaler. On other processors FFmpeg scales with plain C code, which
# gives some samples the next value, and with `sinc` a few the one after. So these cases, and no others, have
# there a maximum error and a minimum PSNR, just under the worst here for FFmpeg without its x86 code.
SAME_ROUNDING = platform.machine() in ("x86_64", "AMD64")
PLAIN_SCALES = {
    "scale=48:32:flags=bilinear": (1, 59.5), "scale=iw*2:ih*2:flags=bilinear": (1, 63), "scale=48:32": (1, 58),
    "scale=iw*2:ih*2": (1, 59), "scale=-2:32:flags=bicubic": (1, 58),
    "scale=64:64:force_original_aspect_ratio=decrease": (1, 59.5), "scale=48:32:flags=lanczos": (1, 57.5),
    "scale=iw*2:ih*2:flags=lanczos": (1, 58.5), "scale=w=32:h=ow/2": (1, 56), "scale=w=oh*2:h=32": (1, 58),
    "scale=48:32:flags=area": (1, 59.5), "scale=48:32:flags=spline": (1, 55.5),
    "scale=48:32:flags=gauss": (1, 59), "scale=48:32:flags=sinc": (2, 51.5),
    "scale=48:32:flags=bicublin": (1, 58.5), "scale=iw*2:ih*2:flags=area": (1, 63),
    "scale=iw*2:ih*2:flags=spline": (1, 57), "scale=iw*2:ih*2:flags=gauss": (1, 59.5),
    "scale=iw*2:ih*2:flags=sinc": (1, 54), "scale=iw*2:ih*2:flags=bicublin": (1, 60), "scale=150:16": (1, 56),
    "scale=iw:32": (1, 58), "scale=48:32:flags=print_info+area+full_chroma_int": (1, 59.5),
    "scale=48:32:in_range=limited:out_range=full": (1, 58),
    "scale=48:32:in_range=pc:out_range=tv:flags=lanczos": (1, 57),
    "scale=iw*2:ih*2:in_range=tv:out_range=pc:flags=bilinear": (1, 60), "scale=48:32:in_range=pc": (1, 58),
    "scale=20:18": (1, 56), "scale=100:20:flags=bicubic+accurate_rnd": (1, 78.5), "scale=iw/2:ih/2": (1, 57.5),
    "scale=64:iw/2+8:flags=area": (1, 63), "scale=64:iw/2+8:flags=spline": (1, 57.5),
    "scale=64:iw/2+8:flags=gauss": (1, 59.5), "scale=64:iw/2+8:flags=sinc": (1, 54),
    "scale=64:iw/2+8:flags=bicublin": (1, 60.5),
}
PLAIN_FILM_SCALES = {
    "scale=160:120": (1, 61), "scale=48:32": (1, 59), "scale=160:120:flags=bilinear": (1, 62),
    "hflip,scale=128:96": (1, 60.5), "fps=5,scale=160:120": (1, 61),
}
PLAIN_GRAPH_SCALES = {"[0:v]scale='min(iw,40)':'min(ih,24)',vflip[out]": (1, 60.5)}


def limits(plain, spec, limit=0, floor=0):
    """The maximum error and minimum PSNR of a case on this processor."""
    return (limit, floor) if SAME_ROUNDING else plain.get(spec, (limit, floor))


REFUSALS = [
    "scale=1e300:-1", "scale=1e18:-1", "dance", "scale=64:32:bogus=1", "scale=out_range=bogus", "scale=in_range=most", "scale=64:32:flags=nosuch", "scale=64:32:flags=bicubic+lanczos", "scale=64:32:flags=experimental", "scale=0:0:0:0:0:0:0:0:0",
    "scale=iw*0.75:ih*0.75", "scale=64:32:force_original_aspect_ratio=maybe", "scale=1/0:32",
    "pad=iw-2:ih", "pad=iw+4:ih:0:0:color=nosuchcolour",
    "transpose=4", "transpose=sideways", "crop=iw+2:ih", "crop=16:16:1:0", "crop=16:16:500:0",
    "crop=16:16:x=0:nope=1", "format=rgb24", "format=yuv444p", "format=gray|yuv420p", "drawbox=1:2:8:8:red@0.5",
    "swapuv=1", "drawgrid=t=-1", "drawgrid=c=red@0.5", "drawgrid=replace=1", "drawgrid=w=bad",
    "drawbox=replace=1", "drawbox=4:2:8:8:red:-1", "drawbox=color=nonsense", "drawbox=1:2:3:4:red:1:0:9",
    "boxblur=-1", "boxblur=500", "boxblur=2:1:2:1:2", "boxblur=bogus=1",
    "boxblur=15:1:2:1", "boxblur=2:1:8:1",
    "crop=w=clip(32\\,40\\,20):h=16",
    "crop=w=clip(100\\,50\\,20):h=16",
    "eq=contrast=-1", "eq=gamma_r=2", "eq=saturation=4", "eq=brightness=2", "eq=eval=frame", "eq=bogus=1",
    "setsar=2", "setdar=16/9", "setsar=1:2:3", "setsar=bogus=1", "hflip=1", "scale=64:32,", "scale='iw/2",
    "hue=h=30:H=1", "hue=bogus=1", "hue=h=n",
    "lutyuv=y=val/0", "lutyuv=y=sqrt(-val)", "lutyuv=y=val*", "lutyuv=y=nope", "lutyuv=a=val*2",
    "lutyuv=bogus=1",
    "unsharp=4:4:1", "unsharp=2", "unsharp=25", "unsharp=5:5:6", "unsharp=5:5:-3", "unsharp=13:25:1",
    "unsharp=bogus=1", "unsharp=lx=x",
    "gblur=sigma=1025", "gblur=sigma=-1", "gblur=steps=0", "gblur=steps=7", "gblur=planes=16",
    "gblur=sigmaV=-2", "gblur=sigmaV=1025", "gblur=bogus=1",
]


# Quoted and escaped commas inside a filter graph: FFmpeg and bmpeg must read one filter, not two.
GRAPH_QUOTING = [
    "[0:v]lutyuv=y='clip(val,50,60)',hflip[out]",
    "[0:v]lutyuv=y=clip(val\\,50\\,60),hflip[out]",
    "[0:v]scale='min(iw,40)':'min(ih,24)',vflip[out]",
    "[0:v]hue=h='30*gt(1,0)':s=1.5[x];[x]hflip[out]",
]
GRAPH_QUOTING_REFUSALS = [("[0:v]hflip,[out]", b"missing filter"), (",hflip[out]", b"missing filter"),
                          ("[0:v]lutyuv=y='clip(val,50,60[out]", b"unterminated quote")]


def check_graph_quoting():
    source = fixture("testsrc2", (50, 30))
    for spec in GRAPH_QUOTING:
        want = ffmpeg("-filter_threads", "1", "-i", str(source), "-filter_complex", spec, "-map", "[out]",
                      "-fps_mode", "passthrough", "-pix_fmt", "yuv420p", "-f", "rawvideo", "-")
        target = work / "graph.y4m"
        target.unlink(missing_ok=True)
        result = subprocess.run([binary, "-i", str(source), "-filter_complex", spec, "-map", "[out]", str(target)],
                                env={**os.environ, "PATH": "/nonexistent"}, capture_output=True, timeout=60)
        assert result.returncode == 0, (spec, result.stderr)
        worst, psnr = compare(raw(target), want)
        limit, floor = limits(PLAIN_GRAPH_SCALES, spec)
        assert worst <= limit and psnr >= floor, (spec, worst, psnr)
    for spec, reason in GRAPH_QUOTING_REFUSALS:
        target = work / "graph-refused.y4m"
        target.unlink(missing_ok=True)
        result = subprocess.run([binary, "-i", str(source), "-filter_complex", spec, "-map", "[out]", str(target)],
                                env={**os.environ, "PATH": "/nonexistent"}, capture_output=True, timeout=60)
        assert result.returncode != 0 and b"bmpeg:" in result.stderr and reason in result.stderr and not target.exists(), (spec, result.stderr)
    print(f"PASS {len(GRAPH_QUOTING)} quoted filter graphs match FFmpeg, {len(GRAPH_QUOTING_REFUSALS)} refused")


# H.264 pictures have their chroma samples at the left of each pair, where y4m has them in the
# centre, so the scaler takes other chroma weights. Luma does not depend on it.
FILM_SCALES = [("scale=160:120", 0), ("scale=48:32", 0), ("scale=160:120:flags=bilinear", 0),
               ("scale=64:64:flags=neighbor", 0), ("hflip,scale=128:96", 0), ("fps=5,scale=160:120", 0),
               ("scale=128:64,trim=end_frame=2", 0)]


def check_film_scales():
    """The chroma of H.264 pictures sits at the left."""
    film = work / "film.mp4"
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=96x64:rate=10", "-frames:v", "5", "-pix_fmt", "yuv420p",
           "-c:v", "libx264", "-bf", "0", str(film))
    failures = []
    for spec, limit in FILM_SCALES:
        want, got = raw(film, spec), bmpeg_raw(film, spec)
        worst, psnr = compare(got, want)
        limit, floor = limits(PLAIN_FILM_SCALES, spec, limit)
        if worst > limit or psnr < floor:
            failures.append((spec, worst, round(psnr, 1)))
    assert not failures, failures
    print(f"PASS {len(FILM_SCALES)} scales of an H.264 film")


def main():
    worst_by_kind = {}
    count = skipped = 0
    compared = set()
    for kind in ("testsrc2", "noise"):
        for size in SIZES:
            source = fixture(kind, size)
            for spec, reference, limit, floor in CASES:
                try:
                    want = raw(source, reference or spec)
                except subprocess.CalledProcessError:
                    continue  # FFmpeg itself cannot make this size from this input
                try:
                    got = bmpeg_raw(source, spec)
                except AssertionError as error:
                    if any(m in error.args[0][1] for m in (b"must be even", b"16 or more", b"outside 16")):
                        skipped += 1  # bmpeg refuses odd or under-16 pictures by design
                        continue
                    raise
                worst, psnr = compare(got, want)
                key = spec.split("=")[0] + ("/" + spec.split("flags=")[1] if "flags=" in spec else "")
                old = worst_by_kind.get(key, (0, 99.0))
                worst_by_kind[key] = (max(old[0], worst), min(old[1], psnr))
                limit, floor = limits(PLAIN_SCALES, spec, limit, floor)
                assert worst <= limit and psnr >= floor, (kind, size, spec, worst, psnr)
                count += 1
                compared.add(spec)
    missing = [case[0] for case in CASES if case[0] not in compared]
    assert not missing, f"never compared with FFmpeg: {missing}"
    for spec in REFUSALS:
        source = fixture("testsrc2", (50, 30))
        (work / "refused.y4m").unlink(missing_ok=True)
        result = run_bmpeg(source, spec, work / "refused.y4m")
        assert result.returncode != 0 and b"bmpeg:" in result.stderr, (spec, result.returncode, result.stderr)
        assert not (work / "refused.y4m").exists(), spec
    for key, (worst, psnr) in sorted(worst_by_kind.items()):
        print(f"  {key:16} max error {worst:3}  min PSNR {psnr:5.1f} dB")
    print(f"PASS {count} filter comparisons ({skipped} out-of-range sizes refused), {len(REFUSALS)} refusals")


main()
check_film_scales()
check_graph_quoting()
