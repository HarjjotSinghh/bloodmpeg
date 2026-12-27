"""Check TIFF output with independent FFmpeg decoding and ffprobe metadata."""
import json
import os
import random
import subprocess
import sys
import tempfile
from pathlib import Path


def ff(*args, data=None):
    return subprocess.check_output(["ffmpeg", "-v", "error", "-xerror", *args], input=data, timeout=30)


def fixtures():
    for fmt, step in (("rgb24", 3), ("rgba", 4), ("gray", 1), ("ya8", 2),
                      ("rgb48be", 6), ("rgba64be", 8), ("gray16be", 2), ("ya16be", 4)):
        yield fmt, 17, 13, random.Random(115).randbytes(17 * 13 * step)
        yield fmt, 189, 23, random.Random(293).randbytes(189 * 23 * step)
    yield "gray", 1, 1, b"x"
    yield "gray", 384, 2, (b"a" * 127 + b"b" * 128 + b"c" * 129) * 2
    yield "gray", 8200, 2, bytes(8200) + bytes(range(200)) * 41


def metadata(path):
    info = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-of", "json", "-show_entries",
        "stream=codec_name,width,height,pix_fmt,sample_aspect_ratio:frame_tags", path], timeout=30))
    stream, = info["streams"]
    frame, = info["frames"]
    tags = frame["tags"]
    assert stream["codec_name"] == "tiff" and int(tags["Compression"]) == 32773, info
    # Encoder identity and exact PackBits packet boundaries may differ.
    tags.pop("Software", None)
    starts = list(map(int, tags.pop("StripOffsets").split(",")))
    sizes = list(map(int, tags.pop("StripByteCounts").split(",")))
    rows = int(tags["RowsPerStrip"])
    assert len(starts) == len(sizes) == (stream["height"] + rows - 1) // rows, info
    end = 8
    for start, size in zip(starts, sizes):
        assert start >= end and size > 0 and start + size <= path.stat().st_size, path
        end = start + size
    return stream, tags


def main(tmp):
    env = {**os.environ, "PATH": ""}
    for n, (fmt, w, h, pixels) in enumerate(fixtures(), 1):
        src = tmp / f"{n}.png"
        ff("-f", "rawvideo", "-s", f"{w}x{h}", "-pix_fmt", fmt, "-i", "-", "-frames:v", "1", src, data=pixels)
        suffix = ".tiff" if w == 17 else ".tif"
        ref, dst = tmp / f"ref-{n}{suffix}", tmp / f"out-{n}{suffix}"
        args = ["-i", src, "-frames:v", "1"]
        if w == 189:
            args += ["-f", "image2", "-c:v", "tiff"]
        ff(*args, ref)
        subprocess.run([sys.argv[1], *args, dst], env=env, check=True, timeout=30)
        expected, actual = metadata(ref), metadata(dst)
        assert actual == expected, (fmt, w, h, actual, expected)
        for path in (ref, dst):
            assert ff("-i", path, "-f", "rawvideo", "-pix_fmt", fmt, "-") == pixels, path
    before = dst.read_bytes()
    blocked = subprocess.run([sys.argv[1], *args, dst], env=env, capture_output=True, timeout=30)
    assert blocked.returncode == 1 and dst.read_bytes() == before, blocked
    bad = tmp / "broken.png"
    bad.write_bytes(src.read_bytes()[:20])
    for tool in (["ffmpeg", "-v", "error", "-xerror"], [sys.argv[1]]):
        refused = tmp / "broken.tiff"
        result = subprocess.run([*tool, "-i", bad, "-frames:v", "1", refused],
                                env=env if len(tool) == 1 else None, capture_output=True, timeout=30)
        assert result.returncode != 0 and not refused.exists(), result
    wrong = tmp / "wrong.tiff"
    conflict = subprocess.run([sys.argv[1], *args, "-c:v", "png", wrong], env=env, capture_output=True, timeout=30)
    assert conflict.returncode == 1 and b"TIFF" in conflict.stderr and not wrong.exists(), conflict
    print(f"TIFF output passed {n} pixel and metadata comparisons, overwrite guard, bad PNG and codec conflict")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        main(Path(folder))
