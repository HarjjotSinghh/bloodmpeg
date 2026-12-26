"""Packed 16-bit gray and alpha. Run with python3 -B tests/raw_ya16.py /path/to/bmpeg."""
from pathlib import Path
import struct
import sys
import tempfile

from raw_gray16 import PIPE, images
from raw_rgb48 import FF, RAW, front, run, success

FORMATS = ("ya16be", "ya16le")
SIZES = ((1, 1), (17, 13), (96, 64), (257, 86))


def pixels(layout, w, h):
    # All 65536 values occur in each channel of the largest fixture.
    # The first transparent pixel has nonzero gray even in the tiny case.
    pack = struct.Struct(">HH" if layout == "ya16be" else "<HH")
    seed = [(0x1234, 0), (0xfffe, 1), (0x8001, 0xffff)]
    data = bytearray()
    for i in range(3*w*h):
        y, a = seed[i] if i < len(seed) else ((i*997+13) & 65535, (i*73+17) & 65535)
        data.extend(pack.pack(y, a))
    return bytes(data)


def pam(w, h, deep=True):
    maximum = 65535 if deep else 255
    head = (f"P7\nWIDTH {w}\nHEIGHT {h}\nDEPTH 2\nMAXVAL {maximum}\n"
            "TUPLTYPE GRAYSCALE_ALPHA\nENDHDR\n").encode()
    data = pixels("ya16be", w, h)
    if not deep:
        data = data[::2]
    frame = len(data) // 3
    return b"".join(head + data[i:i+frame] for i in range(0, len(data), frame))


def conversions(binary, folder):
    source, output = folder / "input.bin", folder / "out.bin"
    for w, h in SIZES:
        raw = {name: pixels(name, w, h) for name in FORMATS}
        for src in (*FORMATS, "pam"):
            if src == "pam":
                fronts = [[*PIPE, "-c:v", "pam", "-i"], [*PIPE, "-i"]]
                data, native = pam(w, h), raw["ya16be"]
            else:
                fronts = [front(src, f"{w}x{h}")]
                data = native = raw[src]
            source.write_bytes(data)
            for args in fronts:
                assert success(binary, *args, "-", *RAW, "-", data=data) == native
            for dst, expected in raw.items():
                tail = ["-pix_fmt", dst, *RAW]
                label = (w, h, src, dst)
                assert success(*FF, *fronts[0], "-", *tail, "-", data=data) == expected, ("FFmpeg", label)
                for args in fronts:
                    assert success(binary, *args, "pipe:0", *tail, "pipe:1", data=data) == expected, label
                    success(binary, "-y", *args, source, *tail, output)
                    assert output.read_bytes() == expected, label
                    limited = success(binary, *args, "-", "-frames:v", "1", *tail, "-", data=data)
                    assert limited == expected[:4*w*h], label


def errors(binary, folder):
    def reject(args, data, code=1, filename="bad.bin"):
        target = folder / filename
        result = run(binary, *args, target, data=data)
        assert result.returncode == code and result.stderr and not target.exists(), result

    pipe = [*PIPE, "-i", "-"]
    stream, shallow = pam(16, 16), pam(16, 16, False)
    for src, dst in zip(FORMATS, reversed(FORMATS)):
        data = pixels(src, 17, 13)
        expected = pixels(dst, 17, 13)
        frame = 4 * 17 * 13
        tail = ["-pix_fmt", dst, *RAW]
        args = [*front(src, "17x13"), "-", *tail]
        for n in (0, 1, 2, 3, frame-1, frame+1, len(data)-1):
            ref = run(*FF, *args, "-", data=data[:n])
            got = run(binary, *args, "-", data=data[:n])
            assert ref.stdout == expected[:n//frame*frame]
            assert (got.returncode, got.stdout, bool(got.stderr)) == (ref.returncode, ref.stdout, bool(ref.stderr)), (src, n)
        reject(args, data[:frame-1], code=69)
        for size in ("0x1", "1x0", "4097x2", "bogus"):
            reject([*front(src, size), "-", *tail], data)
        base = [*front(src, "16x16"), "-"]
        even = pixels(src, 16, 16)
        for other in ("gray16be", "gray16le", "gray", "ya8", "rgba64be", "rgb24"):
            reject([*base, "-pix_fmt", other, *RAW], even)
            reject([*front(other, "16x16"), "-", *tail], bytes(16*16*24))
        reject([*base, "-c:v", "libx264"], even, filename="bad.mp4")
        reject([*base, "-c:v", "pgm", *PIPE], even)
        for opts in (["-vf", "hflip"], ["-vf", f"format={dst}"], ["-s", "8x8"], ["-r", "30"]):
            reject([*base, *opts, *tail], even)
            reject([*pipe, *opts, *tail], stream)
        gray = images("pam", 16, 16)
        for bad in (stream[:10], stream[:-1], shallow, stream + shallow, stream + pam(17, 16),
                    gray, stream + gray, images("pgm", 16, 16), b"P6\n16 16\n65535\n" + bytes(1536)):
            reject([*pipe, *tail], bad)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        binary = Path(sys.argv[1]).resolve()
        conversions(binary, Path(directory))
        errors(binary, Path(directory))
    print("YA16 copies, byte order, PAM, frame limits, truncation and refusals passed")
