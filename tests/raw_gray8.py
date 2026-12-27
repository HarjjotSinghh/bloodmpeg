"""Full-range gray to packed RGB. Run with python3 -B tests/raw_gray8.py /path/to/bmpeg."""
from pathlib import Path
import sys
import tempfile

from raw_rgb48 import FF, RAW, front, run, success

LAYOUTS = ("rgb24", "bgr24", "rgba", "bgra")
SIZES = ((1, 1), (17, 13), (96, 64))


def fixture(w, h, layout):
    # An odd stride visits every gray code before repeating.
    gray = bytes((i * 73) % 256 for i in range(3 * w * h))
    channels = 4 if layout.endswith("a") else 3
    packed = bytearray([255]) * (channels * len(gray))
    packed[::channels] = packed[1::channels] = packed[2::channels] = gray
    return gray, bytes(packed)


def conversions(binary, folder):
    source, target = folder / "gray.bin", folder / "packed.bin"
    for w, h in SIZES:
        args = front("gray", f"{w}x{h}")
        for layout in LAYOUTS:
            data, want = fixture(w, h, layout)
            tail = ["-pix_fmt", layout, *RAW]
            label = (w, h, layout)
            source.write_bytes(data)
            success(binary, "-y", *args, source, *tail, target)
            assert target.read_bytes() == want, label
            for flags, expected in (([], want), (["-frames:v", "2"], want[:2*len(want)//3]),
                                    (["-r", "25"], want)):
                cmd = [*args, "pipe:0", *flags, *tail, "pipe:1"]
                assert success(*FF, *cmd, data=data) == expected, ("FFmpeg", label, flags)
                assert success(binary, *cmd, data=data) == expected, (label, flags)


def truncation(binary, folder):
    frame = 17 * 13
    for layout in LAYOUTS:
        data, want = fixture(17, 13, layout)
        args = [*front("gray", "17x13"), "-", "-pix_fmt", layout, *RAW]
        for n in (0, 1, frame-1, frame+1, len(data)-1):
            ref = run(*FF, *args, "-", data=data[:n])
            got = run(binary, *args, "-", data=data[:n])
            assert ref.stdout == want[:n//frame * (len(want)//3)], (layout, n)
            assert (got.returncode, got.stdout, bool(got.stderr)) == (
                ref.returncode, ref.stdout, bool(ref.stderr)), (layout, n)
        target = folder / "truncated.bin"
        short = run(binary, *args, target, data=data[:frame-1])
        assert short.returncode == 69 and short.stderr and not target.exists(), layout


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as root:
        conversions(sys.argv[1], Path(root))
        truncation(sys.argv[1], Path(root))
    print("Gray to packed RGB files, pipes, frame limits and truncation passed")
