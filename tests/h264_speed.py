"""Time H.264 decoding in bmpeg against FFmpeg at three picture sizes.

    python3 tests/h264_speed.py /path/to/bmpeg [--runs N] [--only WIDTHxHEIGHT]

For each size an x264 clip is made once (x264 `medium`, 2 B pictures, 4 slices on
the largest size to show the multi-slice cost). Then the clip is decoded to Y4M by
bmpeg, by `ffmpeg -threads 1` and by `ffmpeg` with its default threads. The best of
N runs is kept for each. Output files are compared byte for byte, so a fast but
wrong decode fails. Times are wall clock for the whole process, startup included,
so the small size shows start-up cost and the large ones show throughput.
"""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

binary = Path(sys.argv[1]).resolve()
runs = int(sys.argv[sys.argv.index("--runs") + 1]) if "--runs" in sys.argv else 3
only = sys.argv[sys.argv.index("--only") + 1] if "--only" in sys.argv else ""

# (width, height, frames, extra x264 options)
SIZES = [
    (320, 180, 50, "slices=1"),
    (1280, 720, 60, "slices=1"),
    (1920, 1080, 30, "slices=4"),
]


def run(*args, env=None):
    result = subprocess.run(args, capture_output=True, env=env, timeout=1200)
    if result.returncode:
        raise RuntimeError((args, result.returncode, result.stderr[-600:]))


def ffmpeg(*args):
    run("ffmpeg", "-nostdin", "-v", "error", "-y", *args)


def best(command, env=None, clear=None):
    """Smallest wall-clock time in seconds over `runs` runs. `clear` is a file to remove first."""
    times = []
    for _ in range(runs):
        if clear:
            clear.unlink(missing_ok=True)
        start = time.perf_counter()
        run(*command, env=env)
        times.append(time.perf_counter() - start)
    return min(times)


def make_clip(directory, width, height, frames, extra):
    path = directory / f"clip_{width}x{height}.mp4"
    ffmpeg("-f", "lavfi", "-i", f"testsrc2=size={width}x{height}:rate=30",
           "-vf", "noise=alls=7:allf=t:all_seed=5,format=yuv420p", "-frames:v", str(frames),
           "-c:v", "libx264", "-preset", "medium", "-crf", "20",
           "-x264-params", f"bframes=2:threads=1:{extra}", "-an", "-movflags", "+faststart", str(path))
    return path


def main():
    native = {**os.environ, "PATH": "/nonexistent"}
    print(f"{'size':>10} {'frames':>6} {'bmpeg ms':>9} {'ffmpeg -threads 1':>18} {'ffmpeg default':>15} {'vs 1 thread':>11} {'vs default':>10}  output")
    failed = False
    compared = 0
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        for width, height, frames, extra in SIZES:
            label = f"{width}x{height}"
            if only and only != label:
                continue
            clip = make_clip(directory, width, height, frames, extra)
            ours, one, many = directory / "ours.y4m", directory / "one.y4m", directory / "many.y4m"
            ffmpeg("-threads", "1", "-i", str(clip), "-f", "yuv4mpegpipe", str(one))
            t_ours = best([str(binary), "-i", str(clip), str(ours)], env=native, clear=ours)
            t_one = best(["ffmpeg", "-nostdin", "-v", "error", "-y", "-threads", "1",
                          "-i", str(clip), "-f", "yuv4mpegpipe", str(one)])
            t_many = best(["ffmpeg", "-nostdin", "-v", "error", "-y",
                           "-i", str(clip), "-f", "yuv4mpegpipe", str(many)])
            # The Y4M header may differ in tags; the frame data must not.
            # Every frame has a FRAME line of at least six bytes and 4:2:0 pixels.
            same = frame_data(ours) == frame_data(one) and len(frame_data(one)) >= frames * (width * height * 3 // 2 + 6)
            compared += 1
            failed |= not same
            print(f"{label:>10} {frames:>6} {t_ours * 1000:>9.0f} {t_one * 1000:>18.0f} {t_many * 1000:>15.0f} "
                  f"{t_one / t_ours:>10.2f}x {t_many / t_ours:>9.2f}x  {'identical' if same else 'DIFFERENT'}")
    if not compared:
        print("no size matches --only", only)
    sys.exit(1 if failed or not compared else 0)


def frame_data(path):
    """Bytes of the Y4M file after its header line."""
    data = Path(path).read_bytes()
    return data[data.index(b"\n") + 1:]


main()
