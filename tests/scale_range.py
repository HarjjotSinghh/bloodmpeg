"""Compare implicit scale input ranges against FFmpeg on decoded YUV planes and output tags."""
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile

binary = str(Path(sys.argv[1]).resolve())
work = tempfile.TemporaryDirectory(prefix="bmpeg-scale-range-")
os.chdir(work.name)
checks = 0


def ff(*args):
    return subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", "-y", *args], timeout=30)


def run(*args, reject=False):
    result = subprocess.run([binary, "-y", *args], env={**os.environ, "PATH": "/nonexistent"},
                            capture_output=True, timeout=30)
    assert (result.returncode != 0) == reject, (args, result.stderr)
    if reject:
        assert b"range" in result.stderr, result.stderr


def tags(path):
    stream = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-show_streams",
                                                "-of", "json", path], timeout=30))["streams"][0]
    return stream.get("color_range", "unknown")


def frames(path):
    # Keep the native YUV layout. Asking for yuv420p can narrow a full-range decode.
    return ff("-i", path, "-f", "rawvideo", "-")


def compare(source, spec, graph=""):
    global checks
    args = ["-i", source]
    if graph:
        args += ["-filter_complex", "[0:v]" + spec + graph, "-map", graph]
    else:
        args += ["-vf", spec]
    args += ["-pix_fmt", "yuv420p", "-c:v", "libx264", "-qp", "0"]
    ff(*args, "ref.mp4")
    run(*args, "out.mp4")
    want, got = frames("ref.mp4"), frames("out.mp4")
    assert want and len(want) == len(got), (args, len(want), len(got))
    limit = 0 if platform.machine() in ("x86_64", "AMD64") else 1
    delta = max(abs(a - b) for a, b in zip(want, got))
    assert delta <= limit, (args, delta, tags("ref.mp4"), tags("out.mp4"))
    assert (tags("ref.mp4") == "pc") == (tags("out.mp4") == "pc"), args
    checks += 1


for name, mark in (("untagged", "null"), ("tv", "setparams=range=tv:colorspace=bt709"),
                   ("pc", "setparams=range=pc")):
    path = name + ".mp4"
    ff("-f", "lavfi", "-i", "testsrc2=size=64x48:rate=4", "-frames:v", "3", "-vf", mark,
       "-c:v", "libx264", "-qp", "0", path)
    assert tags(path) == ("unknown" if name == "untagged" else name), (name, tags(path))
    for dest in ("pc", "tv"):
        for size in ("", "48:32:"):
            chain = f"scale={size}out_range={dest}"
            compare(path, chain)
            compare(path, chain, graph="[v]")
        # [out] also exercises the single-input graph planner.
        compare(path, "scale=out_range=" + dest, graph="[out]")
        compare(path, "scale=out_range=pc,hflip,scale=out_range=" + dest)
        compare(path, "scale=out_range=tv,scale=out_range=" + dest, graph="[v]")
    compare(path, "scale=in_range=tv:out_range=pc")
    compare(path, "scale=in_range=pc:out_range=tv")
    compare(path, "scale=in_range=auto:out_range=pc")
    # A null node requests the graph engine. FPS divides the simple chain into stages.
    compare(path, "null,scale=out_range=tv", graph="[v]")
    compare(path, "scale=out_range=pc,fps=4,scale=out_range=tv")

# The file header is the only source of the range for Y4M.
ff("-i", "pc.mp4", "-pix_fmt", "yuv420p", "-color_range", "pc", "full.y4m")
assert b"XCOLORRANGE=FULL" in Path("full.y4m").read_bytes().splitlines()[0]
compare("full.y4m", "scale=out_range=tv")
compare("full.y4m", "scale=out_range=pc")
compare("full.y4m", "scale=in_range=tv:out_range=pc")
compare("pc.mp4", "scale=out_range=tv,format=yuv420p,scale=out_range=pc")
compare("pc.mp4", "scale=out_range=tv,scale=out_range=pc")

for bad in ("out_range=most", "in_range=bogus:out_range=pc", "out_range=3"):
    run("-i", "pc.mp4", "-vf", "scale=" + bad, "bad.mp4", reject=True)
    checks += 1
print(f"{checks} cases passed")
