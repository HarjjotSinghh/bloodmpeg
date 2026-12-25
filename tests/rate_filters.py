"""Compare the filters that make or choose pictures with FFmpeg: framerate, minterpolate without motion
search, and thumbnail.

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
           "minterpolate=fps=50", "minterpolate=mi_mode=nosuch", "minterpolate=mi_mode=blend:scd=nosuch",
           "minterpolate=mi_mode=dup:scd_threshold=200", "thumbnail=1", "thumbnail=n=x", "thumbnail=log=loud"]
    for spec in bad:
        base.refuse(*i("a.mp4"), "-filter_complex", f"[0:v]{spec}", "bad.mkv", output="bad.mkv")
    print(f"PASS {len(bad)} wrong graphs are refused", flush=True)


if __name__ == "__main__":
    graphs.main((rates, choices, plain, refusals))
