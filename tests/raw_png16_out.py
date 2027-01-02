"""Lossless packed 16-bit rawvideo to PNG. Run with python3 -B tests/raw_png16_out.py /path/to/bmpeg."""
from pathlib import Path
import struct
import sys
import tempfile
import zlib

from raw_png16 import FAMILIES, NAMED, PIPE
from raw_rgb48 import FF, RAW, front, run, success

PNG = ["-c:v", "png", *PIPE]


def split_png(stream, w, h, kind):
    # Check every IHDR before decoding. A forced FFmpeg output format alone
    # could hide an encoder that changed the channel count or sample depth.
    frames = []
    pos = 0
    while pos < len(stream):
        start = pos
        assert stream[pos:pos+8] == b"\x89PNG\r\n\x1a\n"
        pos += 8
        while True:
            size, tag = struct.unpack_from(">I4s", stream, pos)
            end = pos + 8 + size
            assert end + 4 <= len(stream)
            assert zlib.crc32(stream[pos+4:end]) == struct.unpack_from(">I", stream, end)[0]
            if pos == start + 8:
                assert tag == b"IHDR" and size == 13
                assert struct.unpack_from(">IIBB", stream, pos+8) == (w, h, 16, kind)
            pos = end + 4
            if tag == b"IEND":
                assert size == 0
                break
        frames.append(stream[start:pos])
    return frames


def conversions(binary, folder):
    source, target = folder / "source.bin", folder / "output.bin"
    for kind, native, layouts, pixels in FAMILIES:
        for w, h in ((1, 1), (17, 13), (128, 96)):
            expected = pixels(native, w, h)
            for layout in layouts:
                label = layout, w, h
                data = pixels(layout, w, h)
                args = front(layout, f"{w}x{h}")
                stream = success(binary, *args, "pipe:0", *PNG, "pipe:1", data=data)
                frames = split_png(stream, w, h, kind)
                assert len(frames) == 3, label
                # Decode in PNG's native order to avoid swscale quantization.
                decoded = success(*FF, *NAMED, "-", "-pix_fmt", native, *RAW, "-", data=stream)
                assert decoded == expected, ("FFmpeg", label)
                restored = success(binary, *NAMED, "-", "-pix_fmt", layout, *RAW, "-", data=stream)
                assert restored == data, ("round trip", label)
                source.write_bytes(data)
                success(binary, "-y", *args, source, "-pix_fmt", native, *PNG, target)
                assert target.read_bytes() == stream, label
                limited = success(binary, *args, "-", "-frames:v", "2", *PNG, "-", data=data)
                assert limited == frames[0] + frames[1], label
                size = len(data) // 3
                short = run(binary, *args, "-", *PNG, folder / "short.bin", data=data[:size-1])
                assert short.returncode == 69 and short.stderr and not (folder / "short.bin").exists(), label
                partial = run(binary, *args, "-", *PNG, "-", data=data[:size+1])
                assert partial.returncode == 0 and partial.stderr and partial.stdout == frames[0], label


def refusals(binary, folder):
    target = folder / "bad.bin"
    for _, native, layouts, pixels in FAMILIES:
        wrong = "rgba64be" if native != "rgba64be" else "rgb48be"
        for layout in layouts:
            data = pixels(layout, 16, 16)
            args = front(layout, "16x16")
            for flags in (["-vf", "hflip"], ["-s", "8x8"], ["-r", "30"],
                          ["-pix_fmt", "rgb24"], ["-pix_fmt", wrong], ["-pix_fmt", native[:-2] + "le"]):
                result = run(binary, *args, "-", *flags, *PNG, target, data=data)
                assert result.returncode == 1 and result.stderr and not target.exists(), (layout, flags)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        conversions(sys.argv[1], Path(directory))
        refusals(sys.argv[1], Path(directory))
    print("PNG16 native formats, alpha, round trips, limits, truncation and refusals passed")
