"""Packed RGB with an unused byte. Run with python3 -B tests/raw_rgb0.py /path/to/bmpeg."""
from pathlib import Path
import sys
import tempfile

from raw_argb import FF, FORMATS, RAW, front, pixels, run, success

PADDED = ("rgb0", "bgr0", "0rgb", "0bgr")


def samples(name, count):
    if name not in PADDED:
        return pixels(name, count)
    data = bytearray(pixels(name.replace("0", "a"), count))
    data[name.index("0")::4] = bytes((i * 53 + 7) % 256 for i in range(count))
    return bytes(data)


def expected(src, dst, data, count):
    if dst not in PADDED:
        return pixels(dst, count, opaque="a" not in src)
    result = bytearray(pixels(dst.replace("0", "a"), count, opaque=True))
    if src in PADDED:
        result[dst.index("0")::4] = data[src.index("0")::4]
    elif "a" in src:
        result[dst.index("0")::4] = data[src.index("a")::4]
    return bytes(result)


def cases():
    for w, h in ((17, 13), (96, 64)):
        count = 3 * w * h
        for src in PADDED + FORMATS:
            data = samples(src, count)
            for dst in PADDED + FORMATS:
                if src not in PADDED and dst not in PADDED:
                    continue
                tail = ["-pix_fmt", dst, *RAW]
                args = [*front(src, w, h), "-", *tail, "-"]
                normal = success(*FF, *args, data=data)
                scalar = success(*FF, "-cpuflags", "0", *args, data=data)
                yield src, dst, w, h, data, tail, normal, scalar


def partials():
    for src in PADDED:
        data = samples(src, 3 * 17 * 13)
        size = len(data) // 3
        args = [*front(src, 17, 13), "-", "-pix_fmt", "rgb24", *RAW, "-"]
        for n in (0, 1, size - 1, size + 1, len(data) - 1):
            ref = run(*FF, *args, data=data[:n])
            assert ref.stdout == pixels("rgb24", (n // size) * 17 * 13)
            yield args, data[:n], ref


def verify(binary, folder):
    source, output = folder / "packed.in", folder / "packed.out"
    failures = []
    for src, dst, w, h, data, tail, normal, scalar in cases():
        label = (src, dst, w, h)
        want = expected(src, dst, data, 3 * w * h)
        for mode, actual in (("native", normal), ("scalar", scalar)):
            if actual != want:
                first = next((i for i, (x, y) in enumerate(zip(actual, want)) if x != y), min(len(actual), len(want)))
                failures.append((label, mode, "offset", first, "got", actual[first:first+4], "expected", want[first:first+4]))
        if normal != want or scalar != want:
            continue
        args = front(src, w, h)
        assert success(binary, *args, "pipe:0", *tail, "pipe:1", data=data) == normal, label
        source.write_bytes(data)
        success(binary, "-y", *args, source, *tail, output)
        assert output.read_bytes() == normal, label
        if src == dst:
            assert normal == data
            assert success(binary, *args, "-", *RAW, "-", data=data) == data
    assert not failures, (len(failures), "FFmpeg reference differences", failures[:12])
    for args, data, ref in partials():
        got = run(binary, *args, data=data)
        assert (got.returncode, got.stdout, bool(got.stderr)) == (ref.returncode, ref.stdout, bool(ref.stderr))
    for name in PADDED:
        data = samples(name, 256)
        target = folder / "bad.bin"
        for src, dst, filters in ((name, "gray", []), ("gray", name, []), (name, "rgba", ["-vf", "hflip"]),
                                  ("rgb24", name, ["-vf", "format=rgb24"])):
            result = run(binary, *front(src, 16, 16), "-", *filters, "-pix_fmt", dst, *RAW, target, data=data)
            assert result.returncode == 1 and result.stderr and not target.exists(), result
        result = run(binary, *front(name, 16, 16), "-", *RAW, target, data=data[:-1])
        assert result.returncode == 69 and result.stderr and not target.exists(), result
    print("Padded RGB copies, conversions, alpha, truncation and refusals passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        verify(Path(sys.argv[1]).resolve(), Path(directory))
