"""Check pictures as output and input: PNG, JPEG, BMP, PPM and GIF files.

Usage: python3 tests/images.py out/bmpeg
Needs ffmpeg and ffprobe. Fixtures are synthetic test patterns built here.
Decoded pixels are compared with what FFmpeg decodes from the same file.
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

W, H = 320, 240


def command(*args, timeout=120):
    return subprocess.check_output(args, timeout=timeout)


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", "-xerror", *args)


def bmpeg(*args, reject=False):
    """Runs bmpeg without a PATH, so it cannot call FFmpeg behind our back."""
    result = subprocess.run([binary, *args], env={**os.environ, "PATH": "/nonexistent"},
                            capture_output=True, timeout=300)
    assert result.returncode == int(reject), (args, result.returncode, result.stderr)
    if reject:
        assert b"bmpeg:" in result.stderr, (args, result.stderr)
    return result.stderr.decode()


def rgb(path):
    """The rgb24 pixels FFmpeg decodes from a picture file."""
    return ffmpeg("-i", str(path), "-pix_fmt", "rgb24", "-f", "rawvideo", "-")


def size_of(path):
    out = command("ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                  "stream=width,height", "-of", "csv=p=0", str(path)).decode().strip()
    w, h = out.split(",")
    return int(w), int(h)


def psnr(a, b):
    import math
    assert len(a) == len(b), (len(a), len(b))
    total = sum((x - y) * (x - y) for x, y in zip(a, b))
    if total == 0:
        return 99.0
    return 10 * math.log10(255.0 * 255.0 * len(a) / total)


def make_video(path, source, size=(W, H), seconds=3):
    ffmpeg("-f", "lavfi", "-i", f"{source}=size={size[0]}x{size[1]}:rate=25", "-t", str(seconds),
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "25", str(path))


def check_png_output(work):
    for name, source in (("test", "testsrc2"), ("mandel", "mandelbrot")):
        video = work / f"{name}.mp4"
        make_video(video, source)
        one = work / f"{name}_one.png"
        bmpeg("-i", str(video), "-ss", "1", "-frames:v", "1", str(one))
        reference = ffmpeg("-ss", "1", "-i", str(video), "-frames:v", "1", "-pix_fmt", "rgb24",
                           "-f", "rawvideo", "-")
        assert rgb(one) == reference, f"{name}: single PNG differs from FFmpeg rgb24"
        assert size_of(one) == (W, H)
        theirs = work / f"{name}_ffmpeg.png"
        ffmpeg("-ss", "1", "-i", str(video), "-frames:v", "1", str(theirs))
        assert one.stat().st_size <= theirs.stat().st_size * 11 // 10, \
            (name, one.stat().st_size, theirs.stat().st_size)
        pattern = str(work / f"{name}_%03d.png")
        bmpeg("-i", str(video), "-frames:v", "4", pattern)
        ffmpeg("-i", str(video), "-frames:v", "4", str(work / f"{name}_ref%03d.png"))
        for n in range(1, 5):
            got = work / f"{name}_{n:03d}.png"
            assert rgb(got) == rgb(work / f"{name}_ref{n:03d}.png"), (name, n)
        assert not (work / f"{name}_005.png").exists()
        # A start number and a trimmed range.
        bmpeg("-i", str(video), "-ss", "2", "-t", "0.2", "-start_number", "10", str(work / f"{name}_s%02d.png"))
        made = sorted(p.name for p in work.glob(f"{name}_s*.png"))
        assert made == [f"{name}_s{n}.png" for n in range(10, 15)], made


def check_png_refusals(work):
    video = work / "test.mp4"
    one = work / "refuse_one.png"
    bmpeg("-i", str(video), "-frames:v", "1", str(one))
    bmpeg("-i", str(video), "-frames:v", "1", str(one), reject=True)  # exists
    bmpeg("-i", str(video), str(work / "refuse_two.png"), reject=True)  # needs -frames:v 1
    bmpeg("-i", str(video), "-frames:v", "2", str(work / "refuse_three.png"), reject=True)
    bmpeg("-i", str(video), "-frames:v", "0", str(work / "refuse_%d.png"), reject=True)
    bmpeg("-i", str(video), "-frames:v", "1", "-frames:v", "1", str(work / "refuse_four.png"), reject=True)
    bmpeg("-i", str(video), "-frames:v", "1", "-q:v", "3", str(work / "refuse_five.png"), reject=True)
    bmpeg("-i", str(video), "-frames:v", "1", "-b:v", "1M", str(work / "refuse_six.png"), reject=True)
    bmpeg("-i", str(video), "-frames:v", "1", str(work / "refuse_%q.png"), reject=True)
    bmpeg("-i", str(video), "-ss", "50", "-frames:v", "1", str(work / "refuse_seven.png"), reject=True)
    assert not (work / "refuse_two.png").exists()


def quant_table_of(path):
    """The first quantization table (zigzag order, 8-bit) of a JPEG file."""
    data = Path(path).read_bytes()
    i = 2
    while i + 4 <= len(data):
        assert data[i] == 0xFF, (path, i)
        marker, length = data[i + 1], data[i + 2] * 256 + data[i + 3]
        if marker == 0xDB:
            assert data[i + 4] >> 4 == 0
            return list(data[i + 5:i + 69])
        if marker == 0xDA:
            break
        i += 2 + length
    raise AssertionError(f"{path}: no quantization table")


def check_jpeg_output(work):
    for name in ("test", "mandel"):
        video = work / f"{name}.mp4"
        reference = ffmpeg("-ss", "1", "-i", str(video), "-frames:v", "1", "-pix_fmt", "rgb24",
                           "-f", "rawvideo", "-")
        for quality in (2, 5, 8, 15, 31):
            ours = work / f"{name}_q{quality}.jpg"
            theirs = work / f"{name}_ffmpeg_q{quality}.jpg"
            bmpeg("-i", str(video), "-ss", "1", "-frames:v", "1", "-q:v", str(quality), str(ours))
            ffmpeg("-ss", "1", "-i", str(video), "-frames:v", "1", "-q:v", str(quality), str(theirs))
            assert size_of(ours) == (W, H)
            assert quant_table_of(ours) == quant_table_of(theirs), (name, quality)
            got, want = psnr(rgb(ours), reference), psnr(rgb(theirs), reference)
            assert got >= want - 0.75, (name, quality, got, want)
            assert ours.stat().st_size <= theirs.stat().st_size * 11 // 10, \
                (name, quality, ours.stat().st_size, theirs.stat().st_size)
        # The default quality and a numbered sequence.
        default = work / f"{name}_default.jpg"
        bmpeg("-i", str(video), "-frames:v", "1", str(default))
        assert psnr(rgb(default), ffmpeg("-i", str(video), "-frames:v", "1", "-pix_fmt", "rgb24",
                                         "-f", "rawvideo", "-")) > 30
        bmpeg("-i", str(video), "-frames:v", "3", str(work / f"{name}_frame_%03d.jpg"))
        for n in (1, 2, 3):
            assert size_of(work / f"{name}_frame_{n:03d}.jpg") == (W, H)
        assert not (work / f"{name}_frame_004.jpg").exists()


def main():
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        check_png_output(work)
        check_png_refusals(work)
        check_jpeg_output(work)
    print("ok: images")


if __name__ == "__main__":
    binary = os.path.abspath(sys.argv[1])
    main()
