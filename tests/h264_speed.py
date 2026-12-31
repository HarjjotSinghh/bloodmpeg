"""Time H.264 decoding in bmpeg against FFmpeg at three picture sizes.

    python3 tests/h264_speed.py /path/to/bmpeg [--runs N] [--only WIDTHxHEIGHT]

For each size an x264 clip is made once (x264 `medium`, 2 B pictures, 4 slices on
the largest size to show the multi-slice cost). Then the clip is decoded to Y4M by
bmpeg, by `ffmpeg -threads 1` and by `ffmpeg` with its default threads. The best of
N runs is kept for each. Output files are compared byte for byte, so a fast but
wrong decode fails. Times are wall clock for the whole process, startup included,
so the small size shows start-up cost and the large ones show throughput.

    python3 tests/h264_speed.py /path/to/bmpeg --encode [--base /path/to/older/bmpeg]
        [--presets a,b] [--clips a,b] [--frames N] [--runs N] [--only WIDTHxHEIGHT]
        [--skip-times] [--skip-quality]

times the encoder instead, at every `-preset` name against x264 with its default
threads and, with `--base`, against an older bmpeg. The older one also gives the
Bjontegaard rate differences by PSNR and SSIM, over four rate factors per clip. Every
measured stream is decoded by FFmpeg with `-err_detect explode`, and at the first
factor the stream must be the same on 1 and 4 threads. The run fails when a mean rate
difference is over 1 %.
"""
import math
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


def option(name, default):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default


def encode_seconds(command, clips, stream):
    """The seconds to encode every clip once, each the best of `runs`."""
    total = 0.0
    for source in clips.values():
        total += best([*command[:1], *command[1](source), str(stream)], env=command[2], clear=stream)
    return total


def encoder(program, preset, factor=23, threads=None):
    """The command, its arguments for a source, and its environment for `encode_seconds` and `encode_once`."""
    env = {**os.environ, "PATH": "/nonexistent"}
    if threads:
        env["BLOOD_THREADS"] = str(threads)
    return (str(program), lambda source: ["-i", str(source), "-preset", preset, "-crf", str(factor), "-f", "h264"], env)


def x264(preset):
    return ("ffmpeg", lambda source: ["-nostdin", "-v", "error", "-y", "-i", str(source), "-c:v", "libx264",
                                      "-preset", preset, "-crf", "23", "-f", "h264"], None)


def encode_once(command, source, stream):
    stream.unlink(missing_ok=True)
    run(command[0], *command[1](source), str(stream), env=command[2])
    return stream.read_bytes()


def encode_curve(oracle, program, preset, source, stream):
    """The rate, PSNR and SSIM at four factors."""
    points = []
    for factor in oracle.FACTORS:
        data = encode_once(encoder(program, preset, factor), source, stream)
        if factor == oracle.FACTORS[0]:
            alone = encode_once(encoder(program, preset, factor, 1), source, Path(f"{stream}.1"))
            assert alone == data, (preset, source, "the stream depends on the number of threads")
        score = oracle.quality(stream, source)
        points.append((len(data) * 8, score["psnr"], -10 * math.log10(max(1 - score["ssim"], 1e-6))))
    return points


def compare_quality(oracle, base, presets, clips, directory):
    """The mean rate differences of each preset against `base`, and whether all are within 1 %."""
    good = True
    kept = {}
    for preset in presets:
        rows = []
        for name, source in clips.items():
            ours = encode_curve(oracle, binary, preset, source, directory / "ours.h264")
            old = encode_curve(oracle, base, preset, source, directory / "old.h264")
            rows.append((name, oracle.bd_rate(old, ours, 1), oracle.bd_rate(old, ours, 2)))
        kept[preset] = [sum(r[k] for r in rows) / len(rows) for k in (1, 2)]
        # Written so that a difference that is not a number fails too.
        good = good and all(v <= 1.0 for v in kept[preset])
        print(f"{preset:>10} BD-rate PSNR {kept[preset][0]:+.2f}% SSIM {kept[preset][1]:+.2f}%  "
              + " ".join(f"{n} {a:+.1f}/{b:+.1f}" for n, a, b in rows), flush=True)
    return good


def encoding():
    sys.dont_write_bytecode = True
    import h264_encode as oracle
    base = option("--base", "")
    presets = option("--presets", "ultrafast,superfast,veryfast,faster,fast,medium,slow,slower,veryslow").split(",")
    wanted = option("--clips", "motion,zoom,pan,life,noise").split(",")
    good, compared = True, 0
    for width, height, _, _ in SIZES[1:]:
        label = f"{width}x{height}"
        if only and only != label:
            continue
        compared += 1
        oracle.WIDTH, oracle.HEIGHT, oracle.FRAMES = width, height, int(option("--frames", 30))
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            clips = {n: p for n, p in oracle.make_clips(directory).items() if n in wanted}
            if "--skip-times" not in sys.argv:
                print(f"{label}, {oracle.FRAMES} pictures, seconds for a clip, mean of {', '.join(clips)}")
                for preset in presets:
                    stream, n = directory / "timed.h264", len(clips)
                    ours = encode_seconds(encoder(binary, preset), clips, stream) / n
                    other = encode_seconds(x264(preset), clips, stream) / n
                    line = f"{preset:>10} bmpeg {ours:.3f} x264 {other:.3f} ({ours / other:.2f} times x264)"
                    if base:
                        old = encode_seconds(encoder(base, preset), clips, stream) / n
                        line += f" before {old:.3f} ({old / ours:.2f} times as fast now)"
                    print(line, flush=True)
            if base and "--skip-quality" not in sys.argv:
                print(f"{label}, rate at equal quality against {base}")
                good = compare_quality(oracle, base, presets, clips, directory) and good
    sys.exit(0 if good and compared else 1)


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


if __name__ == "__main__":
    encoding() if "--encode" in sys.argv else main()
