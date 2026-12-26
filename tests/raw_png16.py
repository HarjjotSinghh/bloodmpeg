"""16-bit PNG image2pipe input. Run with python3 -B tests/raw_png16.py /path/to/bmpeg."""
from pathlib import Path
import struct
import sys
import tempfile
import zlib

import raw_gray16
import raw_rgb48
import raw_rgba64
import raw_ya16
from raw_rgb48 import FF, RAW, run, success

PIPE = ["-f", "image2pipe"]
NAMED = [*PIPE, "-c:v", "png", "-i"]
# PNG color type, native layout, output layouts and independent sample packer.
FAMILIES = (
    (0, "gray16be", raw_gray16.FORMATS, raw_gray16.pixels),
    (4, "ya16be", raw_ya16.FORMATS, raw_ya16.pixels),
    (2, "rgb48be", raw_rgb48.FORMATS, raw_rgb48.fixture),
    (6, "rgba64be", raw_rgba64.FORMATS, raw_rgba64.fixture),
)


def chunk(tag, body):
    return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body))


def pictures(family, w, h, depth=16):
    kind, native, _, pixels = family
    data = pixels(native, w, h)
    if depth == 8:
        data = data[::2]
    size = len(data) // 3
    stride = size // h
    header = struct.pack(">IIBBBBB", w, h, depth, kind, 0, 0, 0)
    start = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
    frames = []
    for i in range(0, len(data), size):
        rows = b"".join(b"\0" + data[j:j+stride] for j in range(i, i+size, stride))
        frames.append(start + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
    return frames


def conversions(binary, folder):
    source, target = folder / "input.bin", folder / "output.bin"
    for family in FAMILIES:
        kind, native, layouts, pixels = family
        for w, h in ((1, 1), (17, 13), (128, 96)):
            data = b"".join(pictures(family, w, h))
            source.write_bytes(data)
            for layout in layouts:
                expected = pixels(layout, w, h)
                tail = ["-pix_fmt", layout, *RAW]
                label = kind, layout, w, h
                if kind == 6:
                    # Avoid swscale quantization when exchanging RGBA and BGRA.
                    ref = raw_rgba64.lossless(NAMED, data, native, layout)
                else:
                    ref = success(*FF, *NAMED, "-", *tail, "-", data=data)
                assert ref == expected, ("FFmpeg", label)
                assert success(binary, *NAMED, "pipe:0", *tail, "pipe:1", data=data) == expected, label
                success(binary, "-y", *PIPE, "-i", source, *tail, target)
                assert target.read_bytes() == expected, label
                limited = success(binary, *NAMED, "-", "-frames:v", "2", *tail, "-", data=data)
                assert limited == expected[:2*len(expected)//3], label


def errors(binary, folder):
    target = folder / "bad.bin"
    for index, family in enumerate(FAMILIES):
        _, native, layouts, pixels = family
        other = FAMILIES[(index+1) % len(FAMILIES)]
        first = pictures(family, 17, 13)[0]
        shallow = pictures(family, 17, 13, 8)[0]
        changed = pictures(other, 17, 13)[0]
        tail = ["-pix_fmt", layouts[-1], *RAW]
        expected = pixels(layouts[-1], 17, 13)
        one = expected[:len(expected)//3]
        for bad in (first[:-1], shallow, changed, pictures(family, 18, 13)[0], pictures(family, 17, 14)[0]):
            data = first + bad
            result = run(binary, *PIPE, "-i", "-", *tail, "-", data=data)
            assert result.returncode == 1 and result.stderr and result.stdout == one, native
            limited = success(binary, *PIPE, "-i", "-", "-frames:v", "1", *tail, "-", data=data)
            assert limited == one, native
            failed = run(binary, *NAMED, "-", *tail, target, data=data)
            assert failed.returncode == 1 and failed.stderr and not target.exists(), native
        for bad in (first[:12], first[:-1], shallow, changed):
            failed = run(binary, *NAMED, "-", *tail, "-", data=bad)
            assert failed.returncode == 1 and failed.stderr and not failed.stdout, native
        for flags in (["-vf", "hflip"], ["-s", "8x8"], ["-r", "30"]):
            failed = run(binary, *NAMED, "-", *flags, *tail, target, data=first)
            assert failed.returncode == 1 and failed.stderr and not target.exists(), native


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        conversions(sys.argv[1], Path(directory))
        errors(sys.argv[1], Path(directory))
    print("PNG16 packed layouts, alpha, frame limits and format changes passed")
