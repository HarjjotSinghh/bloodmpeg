"""Compare the filters that make or choose pictures with FFmpeg: framerate, minterpolate and
thumbnail.

Usage: python3 tests/rate_filters.py /absolute/path/to/bmpeg
Both programs write FFV1 in MKV, and times and pixels must be equal.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import graphs
from graphs import base, i, table

RATES = [
    ("framerate", "framerate"), ("framerate_60", "framerate=fps=60"), ("framerate_ntsc", "framerate=30000/1001"),
    ("framerate_slower", "framerate=fps=12"), ("framerate_close", "framerate=fps=60:interp_start=80:interp_end=170"),
    ("framerate_uncut", "framerate=fps=50:flags=0"), ("framerate_cut", "framerate=fps=50:scene=0.4"),
    ("mix", "minterpolate=fps=60:mi_mode=blend"), ("mix_ntsc", "minterpolate=fps=60000/1001:mi_mode=blend:scd=none"),
    ("mix_slower", "minterpolate=fps=10:mi_mode=blend"), ("mix_cut", "minterpolate=fps=50:mi_mode=blend:scd_threshold=0.4"),
    ("copies", "minterpolate=fps=60:mi_mode=dup"),
]

# Every way to search and to draw. Everything is whole numbers, so the pictures are equal on any machine.
# Only motion_clear, which goes through RGB, uses the scaler: see SCALED in graphs.py.
MOTION = [("", "fps=50"), ("ntsc", "fps=60000/1001:mc_mode=aobmc"), ("slower", "fps=10"), ("both", "me_mode=bidir"), ("both_all", "fps=40:me_mode=bidir:mc_mode=aobmc:vsbmc=1:me=umh")] \
    + [(way, f"fps=40:me={way}") for way in ("esa", "tss", "tdls", "ntss", "fss", "ds", "hexbs", "umh")] \
    + [(f"both_{way}", f"fps=40:me_mode=bidir:me={way}") for way in ("esa", "tss", "ds")] \
    + [("split", "fps=50:vsbmc=1"), ("split_soft", "fps=50:vsbmc=1:mc_mode=aobmc:me=ds"), ("small", "fps=40:mb_size=8"), ("tiny", "fps=40:mb_size=4:mc_mode=aobmc"),
       ("odd_size", "fps=40:mb_size=9:search_param=7"), ("small_split", "fps=40:mb_size=8:vsbmc=1"), ("small_both", "fps=40:mb_size=4:me_mode=bidir"),
       ("near", "fps=40:search_param=4"), ("uncut", "fps=40:scd=none"), ("cut", "fps=40:scd_threshold=0.4")]


def motion():
    joined = "[0:v][1:v]concat=n=2:v=1:a=0,"
    table("minterpolate with motion", [(f"motion_{name}", i("a.mp4"), f"[0:v]minterpolate={spec}") for name, spec in MOTION]
          + [(f"motion_{name}_ab", i("a.mp4", "b.mp4"), f"{joined}minterpolate={spec}") for name, spec in MOTION if name in ("", "both", "split_soft", "uncut")]
          + [("motion_clear", i("b.mp4", "a.mp4"), "[1:v]colorkey=red:0.4:0.2,format=yuva420p,minterpolate=fps=25[x];[0:v][x]overlay=shortest=1", graphs.SCALED)])


def rates():
    # A cut from one film to another in the middle shows how scene changes are treated.
    joined = "[0:v][1:v]concat=n=2:v=1:a=0,"
    table("framerate and minterpolate", [(name, i("a.mp4"), f"[0:v]{spec}") for name, spec in RATES]
          + [(f"{name}_c10", i("c10.mp4"), f"[0:v]{spec}") for name, spec in RATES]
          + [(f"{name}_ab", i("a.mp4", "b.mp4"), joined + spec) for name, spec in RATES])


def choices():
    # The times are set again after the choice: FFmpeg gives the chosen picture its own time.
    table("thumbnail", [(f"thumbnail_{n}", i("a.mp4"), f"[0:v]thumbnail={n},setpts=N/5/TB,fps=5") for n in (2, 7, 15, 100)])


def plain():
    for name, spec in [("vf_rate", "framerate=fps=50"), ("vf_mix", "minterpolate=fps=50:mi_mode=blend")]:
        base.ffmpeg(*i("a.mp4"), "-vf", spec, "-an", "-c:v", "ffv1", f"ref_{name}.mkv")
        base.convert(*i("a.mp4"), "-vf", spec, "-an", "-c:v", "ffv1", f"out_{name}.mkv")
        base.same_video(name, f"out_{name}.mkv", f"ref_{name}.mkv")
    print("PASS 2 rate filters as -vf", flush=True)


def refusals():
    bad = ["framerate=fps=0", "framerate=scene=101", "framerate=interp_start=256", "framerate=flags=nosuch", "framerate=bogus=1",
           "minterpolate=mb_size=3", "minterpolate=me=nosuch", "minterpolate=me_mode=2", "minterpolate=mc_mode=x",
           "minterpolate=search_param=3", "minterpolate=vsbmc=2", "scale=30:30,minterpolate", "minterpolate=mi_mode=nosuch", "minterpolate=mi_mode=blend:scd=nosuch",
           "minterpolate=mi_mode=dup:scd_threshold=200", "thumbnail=1", "thumbnail=n=x", "thumbnail=log=loud"]
    for spec in bad:
        base.refuse(*i("a.mp4"), "-filter_complex", f"[0:v]{spec}", "bad.mkv", output="bad.mkv")
    print(f"PASS {len(bad)} wrong graphs are refused", flush=True)


if __name__ == "__main__":
    graphs.main((rates, motion, choices, plain, refusals))
