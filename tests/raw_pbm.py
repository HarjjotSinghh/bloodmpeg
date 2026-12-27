"""Binary P4 image2pipe input. Run with python3 -B tests/raw_pbm.py /path/to/bmpeg."""
from pathlib import Path
import sys
import tempfile

from raw_pam import FF, PIPE, RAW, run

PBM = ["-c:v", "pbm"]


def fixture(w, h, comments=False):
    stride = (w + 7) // 8
    frames = bytearray()
    gray = bytearray()
    for frame, first in enumerate((b"#", b"\n", b" ")):
        header = f"P4\n{w} {h}\n".encode()
        if comments:
            header = f"P4\n# dimensions\n{w}\t# rows\n{h}\n".encode()
        raster = bytearray((i * 73 + 37 * frame) % 256 for i in range(stride * h))
        marker = first + b"P4\n1 1\n"
        raster[:min(len(marker), len(raster))] = marker[:len(raster)]
        # Unused low bits vary between rows. Expand only the high w bits.
        for start in range(0, len(raster), stride):
            bits = int.from_bytes(raster[start:start + stride], "big")
            gray.extend(0 if bits & (1 << (8 * stride - x - 1)) else 255 for x in range(w))
        frames.extend(header + raster)
    return bytes(frames), bytes(gray)


def oracle(w, h):
    data, gray = fixture(w, h)
    for layout in ("gray", "rgb24"):
        tail = ["-pix_fmt", layout, *RAW, "-"]
        expected = run(*FF, *PIPE, *PBM, "-i", "-", *tail, data=data)
        channels = 1 if layout == "gray" else 3
        assert all(expected[i::channels] == gray for i in range(channels)), layout
        yield tail, expected


def verify(binary, folder):
    for w, h in ((17, 13), (32, 16), (1025, 513)):
        plain, gray = fixture(w, h)
        commented, _ = fixture(w, h, comments=True)
        source = folder / "pictures.bin"
        source.write_bytes(commented)
        for tail, expected in oracle(w, h):
            for codec in ([], PBM):
                front = [binary, *PIPE, *codec, "-i"]
                for name, data in (("pipe:0", plain), (source, None)):
                    assert run(*front, name, *tail, data=data) == expected, (w, h, codec, name, tail)
        assert run(binary, *PIPE, "-i", "-", "-frames:v", "1", *RAW, "-", data=commented) == gray[:w*h]

    # The shortest legal frame is exactly eight bytes, including its raster.
    tiny = b"P4\n1 1\n"
    tail = ["-pix_fmt", "gray", *RAW]
    assert run(binary, *PIPE, *PBM, "-i", "-", *tail, "-", data=tiny + b"\x7f" + tiny + b"\x80") == b"\xff\x00"
    data, _ = fixture(17, 13, comments=True)
    pgm = b"P5\n17 13\n255\n" + bytes(17*13)
    target = folder / "failed.bin"
    for codec in ([], PBM):
        for bad in (data[:10], data[:-1], data + b"P", data + fixture(18, 13)[0],
                    data + fixture(17, 14)[0], data + pgm, b"P1\n2 1\n0 1\n",
                    b"P4\n0 3\nabc", b"P4\n1 1#\xff", b"P4\n65536 1\n"):
            run(binary, *PIPE, *codec, "-i", "-", *tail, target, data=bad, bad=True)
            assert not target.exists()
    for codec, wrong in (("pbm", pgm), ("pgm", data), ("ppm", data)):
        run(binary, *PIPE, "-c:v", codec, "-i", "-", *tail, "-", data=wrong, bad=True)
    run(binary, *PIPE, "-i", "-", *PBM, *PIPE, "-", data=data, bad=True)
    print("P4 PBM automatic and explicit input, gray/RGB, row padding and refusals passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        verify(Path(sys.argv[1]).resolve(), Path(directory))
