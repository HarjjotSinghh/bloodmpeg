"""Lossless gray16 rawvideo and PNM input. Run with python3 -B tests/raw_gray16.py /path/to/bmpeg."""
from pathlib import Path
import struct
import sys
import tempfile

from raw_rgb48 import FF, RAW, front, run, success

PIPE = ["-f", "image2pipe"]
FORMATS = ("gray16be", "gray16le")
SIZES = ((1, 3), (17, 13), (96, 64), (257, 129))


def pixels(layout, w, h):
    # The largest fixture sweeps every 16-bit value. Leading words make
    # loss of low bits visible even in the smallest frame.
    seed = (1, 0x1234, 0xfffe, 0, 65535, 255, 256, 32767, 32768)
    n = 3 * w * h
    order = ">" if layout == "gray16be" else "<"
    words = [seed[i] if i < len(seed) else (i * 997 + 13) % 65536 for i in range(n)]
    return struct.pack(f"{order}{n}H", *words)


def images(codec, w, h, deep=True):
    maximum = 65535 if deep else 255
    if codec == "pgm":
        header = f"P5\n{w} {h}\n{maximum}\n"
    else:
        header = (f"P7\nWIDTH {w}\nHEIGHT {h}\nDEPTH 1\nMAXVAL {maximum}\n"
                  "TUPLTYPE GRAYSCALE\nENDHDR\n")
    raster = pixels("gray16be", w, h)
    if not deep:
        raster = raster[::2]
    step = len(raster) // 3
    return b"".join(header.encode() + raster[i:i+step] for i in range(0, len(raster), step))


def conversions(binary, folder):
    source, target = folder / "input.bin", folder / "output.bin"
    for w, h in SIZES:
        raw = {fmt: pixels(fmt, w, h) for fmt in FORMATS}
        for kind in (*FORMATS, "pgm", "pam"):
            if kind in raw:
                fronts = [front(kind, f"{w}x{h}")]
                data = native = raw[kind]
            else:
                fronts = [[*PIPE, "-c:v", kind, "-i"], [*PIPE, "-i"]]
                data = images(kind, w, h)
                native = raw["gray16be"]
            source.write_bytes(data)
            for args in fronts:
                assert success(binary, *args, "-", *RAW, "-", data=data) == native
            for layout, expected in raw.items():
                tail = ["-pix_fmt", layout, *RAW]
                label = kind, layout, w, h
                assert success(*FF, *fronts[0], "-", *tail, "-", data=data) == expected, ("FFmpeg", label)
                for args in fronts:
                    assert success(binary, *args, "pipe:0", *tail, "pipe:1", data=data) == expected, label
                    success(binary, "-y", *args, source, *tail, target)
                    assert target.read_bytes() == expected, label
                    limited = success(binary, *args, "-", "-frames:v", "1", *tail, "-", data=data)
                    assert limited == expected[:2*w*h], label


def errors(binary, folder):
    target = folder / "bad.bin"

    def reject(args, data, output=target, code=1):
        result = run(binary, *args, output, data=data)
        assert result.returncode == code and result.stderr and not output.exists(), result

    for src, dst in zip(FORMATS, reversed(FORMATS)):
        data = pixels(src, 17, 13)
        expected = pixels(dst, 17, 13)
        frame = 2 * 17 * 13
        tail = ["-pix_fmt", dst, *RAW]
        args = [*front(src, "17x13"), "-", *tail]
        for n in (0, 1, frame-1, frame+1, len(data)-1):
            ref = run(*FF, *args, "-", data=data[:n])
            got = run(binary, *args, "-", data=data[:n])
            assert ref.stdout == expected[:n//frame*frame]
            assert (got.returncode, got.stdout, bool(got.stderr)) == (ref.returncode, ref.stdout, bool(ref.stderr)), (src, n)
        reject(args, data[:frame-1], code=69)
        for size in ("0x1", "1x0", "4097x2", "2x4097", "bogus"):
            reject([*front(src, size), "-", *tail], data)

        base = [*front(src, "16x16"), "-"]
        even = pixels(src, 16, 16)
        for other in ("gray", "rgb24", "rgb48le", "rgba64be", "yuv420p", "ya16le"):
            reject([*base, "-pix_fmt", other, *RAW], even)
            reject([*front(other, "16x16"), "-", *tail], bytes(16*16*24))
        reject([*base, "-c:v", "libx264"], even, folder / "bad.mp4")
        reject([*base, "-c:v", "ppm", *PIPE], even)
        pipe = [*PIPE, "-i", "-"]
        for opts in (["-vf", "hflip"], ["-vf", f"format={dst}"], ["-s", "8x8"], ["-r", "30"]):
            reject([*base, *opts, *tail], even)
            reject([*pipe, *opts, *tail], images("pgm", 16, 16))
        for codec in ("pgm", "pam"):
            stream = images(codec, 16, 16)
            shallow = images(codec, 16, 16, False)
            for bad in (stream[:9], stream[:-1], shallow, stream + shallow, stream + images(codec, 17, 16)):
                reject([*pipe, *tail], bad)
        alpha = b"P7\nWIDTH 16\nHEIGHT 16\nDEPTH 2\nMAXVAL 65535\nTUPLTYPE GRAYSCALE_ALPHA\nENDHDR\n" + bytes(1024)
        for bad in (alpha, images("pam", 16, 16) + alpha, b"P6\n16 16\n65535\n" + bytes(1536)):
            reject([*pipe, *tail], bad)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        binary = Path(sys.argv[1]).resolve()
        conversions(binary, Path(directory))
        errors(binary, Path(directory))
    print("Gray16 raw, PGM and PAM copies, endian swaps, truncation and refusals passed")
