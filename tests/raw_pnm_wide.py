"""16-bit PPM and PAM to packed rawvideo. Run with python3 -B tests/raw_pnm_wide.py /path/to/bmpeg."""
from pathlib import Path
import struct
import sys
import tempfile
import zlib

import raw_rgb48
import raw_rgba64
from raw_pam import FF, PIPE, RAW, run

INPUTS = (("ppm", 3), ("pam", 3), ("pam", 4))


def fixture(codec, channels, w, h, deep=True):
    model = raw_rgba64 if channels == 4 else raw_rgb48
    native = "rgba64be" if channels == 4 else "rgb48be"
    pixels = model.fixture(native, w, h)
    if not deep:
        pixels = pixels[::2]
    maximum = 65535 if deep else 255
    if codec == "ppm":
        assert channels == 3
        header = f"P6\n{w} {h}\n{maximum}\n"
    else:
        kind = "RGB_ALPHA" if channels == 4 else "RGB"
        header = (f"P7\nWIDTH {w}\nHEIGHT {h}\nDEPTH {channels}\nMAXVAL {maximum}\n"
                  f"TUPLTYPE {kind}\nENDHDR\n")
    size = len(pixels) // 3
    stream = b"".join(header.encode() + pixels[i:i+size] for i in range(0, len(pixels), size))
    return stream, pixels


def png16():
    # A valid 16-bit RGB PNG matches depth and channels but is not a PNM.
    def chunk(tag, payload):
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload))

    header = struct.pack(">IIBBBBB", 2, 2, 16, 2, 0, 0, 0)
    row = b"\0" + bytes(range(12))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) +
            chunk(b"IDAT", zlib.compress(row * 2)) + chunk(b"IEND", b""))


def conversions(binary, folder):
    source = folder / "input.bin"
    for codec, channels in INPUTS:
        model = raw_rgba64 if channels == 4 else raw_rgb48
        for w, h in ((17, 13), (128, 96)):
            stream, native = fixture(codec, channels, w, h)
            source.write_bytes(stream)
            named = [*PIPE, "-c:v", codec, "-i"]
            assert run(binary, *named, "-", *RAW, "-", data=stream) == native
            assert run(binary, *PIPE, "-i", source, *RAW, "-") == native
            for layout in model.FORMATS:
                expected = model.fixture(layout, w, h)
                tail = ["-pix_fmt", layout, *RAW, "-"]
                label = (codec, channels, w, h, layout)
                if channels == 4:
                    reference = raw_rgba64.lossless(named, stream, "rgba64be", layout)
                else:
                    reference = run(*FF, *named, "-", *tail, data=stream)
                assert reference == expected, ("FFmpeg", label)
                for front in (named, [*PIPE, "-i"]):
                    assert run(binary, *front, "pipe:0", *tail, data=stream) == expected, label
                    assert run(binary, *front, source, "-frames:v", "2", *tail) == expected[:2*len(expected)//3], label


def refusals(binary, folder):
    target = folder / "bad.bin"

    def reject(data, layout, *opts):
        run(binary, *PIPE, "-i", "-", *opts, "-pix_fmt", layout, *RAW, target, data=data, bad=True)
        assert not target.exists()

    for codec, channels in INPUTS:
        layout = "bgra64le" if channels == 4 else "bgr48le"
        other = "rgb48be" if channels == 4 else "rgba64be"
        stream, _ = fixture(codec, channels, 16, 16)
        shallow, _ = fixture(codec, channels, 16, 16, False)
        changed, _ = fixture(codec, channels, 17, 16)
        for bad in (stream[:10], stream[:-1], stream + changed, shallow, stream + shallow):
            reject(bad, layout)
        reject(stream, other)
        reject(stream, layout, "-t", "0.04")
        # Do not reinterpret subsequent frames under a different decoder,
        # even when their depth, dimensions and channel count match.
        if channels == 3:
            alternate = "ppm" if codec == "pam" else "pam"
            reject(stream + fixture(alternate, 3, 16, 16)[0], layout)
        if codec == "pam":
            reject(stream + fixture("pam", 7 - channels, 16, 16)[0], layout)
        for opts in (("-vf", "hflip"), ("-vf", f"format={layout}"), ("-s", "8x8"), ("-r", "30")):
            reject(stream, layout, *opts)
    # PNG and PPM decode individually, but cannot share a single image pipe.
    rgb = png16()
    assert run(binary, *PIPE, "-i", "-", "-pix_fmt", "rgb48be", *RAW, "-", data=rgb) == bytes(range(12)) * 2
    ppm = fixture("ppm", 3, 2, 2)[0]
    reject(ppm + rgb, "rgb48be")
    reject(rgb + ppm, "rgb48be")
    reject(rgb, "rgba64be")
    reject(b"P5\n2 2\n65535\n" + bytes(8), "rgb48be")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        binary = Path(sys.argv[1]).resolve()
        conversions(binary, Path(directory))
        refusals(binary, Path(directory))
    print("Wide PPM and PAM packed layouts, native words, frame limits and refusals passed")
