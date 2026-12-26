"""Compare slideshow times and the identity of every decoded slide against FFmpeg."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

binary = str(Path(sys.argv[1]).resolve())
work = tempfile.TemporaryDirectory()
os.chdir(work.name)


def ff(*args):
    return subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", "-y", *args], timeout=60)


def frames(path):
    data = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v",
                      "-show_entries", "frame=pts_time:stream=width,height", "-of", "json", path]))
    stream = data["streams"][0]
    size = stream["width"] * stream["height"] * 3
    raw = ff("-i", path, "-fps_mode", "passthrough", "-pix_fmt", "rgb24", "-f", "rawvideo", "-")
    assert len(raw) == size * len(data["frames"])
    # Solid primaries survive both RGB/YUV rounding and H.264 quantization. Require the
    # same dominant channel at every timestamp and at least 200/255 in that channel.
    result = []
    for i, frame in enumerate(data["frames"]):
        rgb = raw[i * size:i * size + 3]
        assert max(rgb) >= 200 and sorted(rgb)[1] < 50, rgb
        result.append((frame["pts_time"], rgb.index(max(rgb))))
    return stream, result


def check(text, options):
    Path("list.txt").write_text("ffconcat version 1.0\n# slides\n" + text)
    args = ["-y", "-f", "concat", "-safe", "0", "-i", "list.txt", *options,
            "-c:v", "libx264", "-pix_fmt", "yuv420p"]
    ff(*args, "reference.mp4")
    run = subprocess.run([binary, *args, "ours.mp4"], capture_output=True, timeout=60,
                         env={**os.environ, "PATH": "/nonexistent"})
    assert not run.returncode, run.stderr
    assert not list(Path().glob("*.tmp.*"))
    a, b = frames("ours.mp4"), frames("reference.mp4")
    assert a == b, (options, text, a, b)


count = 0
for ext in ("png", "jpg"):
    for colour in ("red", "blue", "lime"):
        ff("-f", "lavfi", "-i", f"color={colour}:s=64x48", "-frames:v", "1", f"{colour}.{ext}")
    start = f"file 'red.{ext}'\nduration 0.4\nfile blue.{ext}\nduration 0.2\nfile lime.{ext}\n"
    for tail in ("", "duration 0.8\n", f"duration 0.8\nfile lime.{ext}\n"):
        for opts in (["-r", "25"], ["-vf", "fps=25,scale=32:24,format=yuv420p"], ["-fps_mode", "vfr"]):
            check(start + tail, opts)
            count += 1
print(f"{count} slideshow cases passed")

ff("-f", "lavfi", "-i", "sine=duration=2", "music.mp3")
check("file red.png\nduration 0.4\nfile blue.png\n", ["-i", "music.mp3", "-shortest", "-r", "25"])
assert subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
                                "stream=codec_name", "-of", "csv=p=0", "ours.mp4"]).strip()
ff("-f", "lavfi", "-i", "color=blue:s=80x48", "-frames:v", "1", "wide.png")
for text, reason, output in [
    ("file red.png\nfile wide.png", "same size", "bad.mp4"),
    ("file red.png\nfile blue.png", "same file", "blue.png"),
    ("file red.png\noption foo bar", "not supported", "bad.mp4"),
    ("file https://example.invalid/a.png", "local files", "bad.mp4"),
]:
    Path("list.txt").write_text(text)
    before = {p: p.read_bytes() for p in Path().iterdir()}
    result = subprocess.run([binary, "-y", "-f", "concat", "-safe", "0", "-i", "list.txt", output],
                            capture_output=True, timeout=60)
    assert result.returncode == 1 and reason in result.stderr.decode(), result
    assert before == {p: p.read_bytes() for p in Path().iterdir()}
print("Music and four refusals passed")

# A private spool name alone must not change how a regular PNG is read.
name = "red.0.tmp.slides.png"
Path(name).write_bytes(Path("red.png").read_bytes())
args = ["-i", name, "-c:v", "libx264", "-pix_fmt", "yuv420p"]
ff(*args, "image-ref.mp4")
subprocess.run([binary, *args, "image.mp4"], check=True, timeout=60,
               env={**os.environ, "PATH": "/nonexistent"})
assert frames("image.mp4") == frames("image-ref.mp4")
print("PNG with a temporary-looking name passed")
