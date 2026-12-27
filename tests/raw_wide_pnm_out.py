"""16-bit packed rawvideo to PGM, PPM and PAM. Run with python3 -B tests/raw_wide_pnm_out.py /path/to/bmpeg."""
from pathlib import Path
import sys
import tempfile

import raw_gray16
import raw_rgb48
import raw_rgba64
import raw_ya16
from raw_rgb48 import FF, RAW, front, run, success

PIPE = ["-f", "image2pipe"]
SIZES = ((1, 1), (17, 13), (128, 96))
FAMILIES = (
    (raw_gray16.FORMATS, raw_gray16.pixels, "gray16be", "GRAYSCALE", ("pgm", "pam")),
    (raw_ya16.FORMATS, raw_ya16.pixels, "ya16be", "GRAYSCALE_ALPHA", ("pam",)),
    (raw_rgb48.FORMATS, raw_rgb48.fixture, "rgb48be", "RGB", ("ppm", "pam")),
    (raw_rgba64.FORMATS, raw_rgba64.fixture, "rgba64be", "RGB_ALPHA", ("pam",)),
)


def wire(codec, kind, w, h, raster):
    # Construct the complete stream independently from the native big-endian
    # samples. FFmpeg may order PAM fields differently, so decode its output.
    depth = ("GRAYSCALE", "GRAYSCALE_ALPHA", "RGB", "RGB_ALPHA").index(kind) + 1
    if codec == "pam":
        header = (f"P7\nWIDTH {w}\nHEIGHT {h}\nDEPTH {depth}\nMAXVAL 65535\n"
                  f"TUPLTYPE {kind}\nENDHDR\n")
    else:
        magic = {"pgm": "P5", "ppm": "P6"}[codec]
        header = f"{magic}\n{w} {h}\n65535\n"
    size = 2 * depth * w * h
    assert len(raster) == 3 * size
    return [header.encode() + raster[i:i+size] for i in range(0, len(raster), size)]


def decode(data, codec, native):
    return success(*FF, *PIPE, "-c:v", codec, "-i", "-", "-pix_fmt", native, *RAW, "-", data=data)


def encode(args, data, layout, native, tail, size):
    # PAM stores RGBA. Feed its encoder exact words even for BGRA input.
    if layout.startswith("bgra64"):
        data = raw_rgba64.lossless(args, data, layout, native)
        args = front(native, size)
    return success(*FF, *args, "-", "-pix_fmt", native, *tail, "-", data=data)


def conversions(binary, folder):
    source, target = folder / "source.bin", folder / "images.bin"
    for w, h in SIZES:
        for layouts, fixture, native, kind, codecs in FAMILIES:
            raster = fixture(native, w, h)
            for layout in layouts:
                data = fixture(layout, w, h)
                source.write_bytes(data)
                args = front(layout, f"{w}x{h}")
                for codec in codecs:
                    label = (layout, codec, w, h)
                    tail = ["-c:v", codec, *PIPE]
                    frames = wire(codec, kind, w, h, raster)
                    expected = b"".join(frames)
                    # Select the lossless encoder format explicitly for FFmpeg.
                    reference = encode(args, data, layout, native, tail, f"{w}x{h}")
                    assert decode(reference, codec, native) == raster, ("FFmpeg", label)
                    got = success(binary, *args, "pipe:0", *tail, "pipe:1", data=data)
                    assert got == expected, label
                    assert decode(got, codec, native) == raster, label
                    success(binary, "-y", *args, source, "-pix_fmt", native, *tail, target)
                    assert target.read_bytes() == expected, label
                    limited = success(binary, *args, "-", "-frames:v", "2", *tail, "-", data=data)
                    assert limited == frames[0] + frames[1], label


def refusals(binary, folder):
    target = folder / "bad.bin"
    for layouts, fixture, native, kind, codecs in FAMILIES:
        for layout in layouts:
            data = fixture(layout, 16, 16)
            args = [*front(layout, "16x16"), "-"]
            blocked = [["-c:v", codec] for codec in ("pgm", "ppm", "png", "mjpeg", "bmp") if codec not in codecs]
            for opts in ([], ["-vf", "hflip"], ["-s", "8x8"], ["-r", "30"], ["-pix_fmt", "rgb24"]):
                blocked.append(opts + (["-c:v", "pam"] if opts else []))
            for codec in codecs:
                for wrong in ("gray", native.replace("be", "le")):
                    blocked.append(["-pix_fmt", wrong, "-c:v", codec])
            for opts in blocked:
                result = run(binary, *args, *opts, *PIPE, target, data=data)
                assert result.returncode == 1 and result.stderr and not target.exists(), result
            size = len(data) // 3
            for codec in codecs:
                tail = ["-c:v", codec, *PIPE]
                short = run(binary, *args, *tail, target, data=data[:size-1])
                assert short.returncode == 69 and short.stderr and not target.exists(), short
                partial = run(binary, *args, *tail, "-", data=data[:size+1])
                first = wire(codec, kind, 16, 16, fixture(native, 16, 16))[0]
                assert partial.returncode == 0 and partial.stderr and partial.stdout == first, (layout, codec)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        binary = Path(sys.argv[1]).resolve()
        conversions(binary, Path(directory))
        refusals(binary, Path(directory))
    print("Wide PGM, PPM and PAM output, native words, frame limits and refusals passed")
