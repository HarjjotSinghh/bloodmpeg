"""Compare framestep pixels, stream rates and packet times with FFmpeg."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def ff(*args):
    return subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", "-xerror", *args], timeout=30)


def metadata(path):
    fields = "stream=codec_name,width,height,pix_fmt,r_frame_rate,avg_frame_rate,time_base:packet=pts,duration"
    return json.loads(subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", fields, "-of", "json", path], timeout=30))


def pixels(path):
    return ff("-i", path, "-fps_mode", "passthrough", "-f", "rawvideo", "-")


def compare(binary, name, src, filters, indices, *, mkv=False):
    suffix = ".mkv" if mkv else ".y4m"
    ref, out = Path("ref-" + name + suffix), Path(name + suffix)
    args = ["-i", src, *filters]
    if mkv:
        args += ["-an", "-c:v", "ffv1"]
    ff(*args, ref)
    subprocess.run([binary, *args, out], env={**os.environ, "PATH": ""}, check=True, timeout=30)
    expected, actual = metadata(ref), metadata(out)
    assert expected == actual, (name, expected, actual)
    assert len(actual["packets"]) == len(indices), name
    data = pixels(src)
    size = 96 * 64 * 3 // 2
    chosen = b"".join(data[i * size:(i + 1) * size] for i in indices)
    assert pixels(out) == pixels(ref) == chosen, name
    print(name, len(indices), actual["streams"][0])


def check(binary):
    for name, rate, count, spec, indices in [
        ("third", "30", 11, "framestep=3", [0, 3, 6, 9]),
        ("ntsc", "30000/1001", 17, "framestep=step=4", [0, 4, 8, 12, 16]),
        ("large", "25", 6, "framestep=20", [0]),
        ("default", "24", 5, "framestep", range(5)),
        ("fraction", "24000/1001", 15, "framestep=7", [0, 7, 14]),
        ("chain", "60", 14, "framestep=2,framestep=3", [0, 6, 12]),
        ("trim", "25", 13, "trim=start_frame=2:end_frame=12,setpts=PTS-STARTPTS,framestep=3", [2, 5, 8, 11]),
    ]:
        src = Path(name + "-input.y4m")
        ff("-f", "lavfi", "-i", f"testsrc2=size=96x64:rate={rate}", "-frames:v", str(count), src)
        compare(binary, name, src, ["-vf", spec], indices)

    ff("-i", "third-input.y4m", "-c:v", "libx264", "-threads", "1", "-bf", "0", "film.mp4")
    compare(binary, "movie", "film.mp4", ["-vf", "framestep=3"], [0, 3, 6, 9], mkv=True)
    compare(binary, "graph", "film.mp4", ["-filter_complex", "[0:v]framestep=step=3[v]", "-map", "[v]"],
            [0, 3, 6, 9], mkv=True)

    for bad in ("0", "-1", "step=bad", "bogus=2"):
        args = ["-i", "third-input.y4m", "-vf", "framestep=" + bad]
        ref = subprocess.run(["ffmpeg", "-v", "error", *args, "-f", "null", "-"], capture_output=True, timeout=30)
        assert ref.returncode != 0, bad
        out = Path("bad.y4m")
        result = subprocess.run([binary, *args, out], env={**os.environ, "PATH": ""}, capture_output=True, timeout=30)
        assert result.returncode == 1 and result.stderr and not out.exists(), (bad, result)
    print("PASS 9 framestep pixel and timing comparisons, 4 invalid options")


if __name__ == "__main__":
    executable = Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory() as folder:
        os.chdir(folder)
        check(executable)
