"""Direct packed RGB conversions. Run with python3 -B tests/raw_argb.py /path/to/bmpeg."""
from pathlib import Path
import subprocess
import sys
import tempfile

FORMATS = ("argb", "abgr", "rgba", "bgra", "rgb24", "bgr24")
RAW = ["-f", "rawvideo"]
FF = ["ffmpeg", "-v", "error"]


def run(*args, data=None):
    return subprocess.run(args, input=data, capture_output=True, timeout=45)


def success(*args, data=None):
    result = run(*args, data=data)
    assert result.returncode == 0, (args, result.stderr)
    return result.stdout


def pixels(layout, count, opaque=False):
    # Name each component independently of any source or destination offsets.
    order = layout.removesuffix("24")
    values = {
        "r": bytes((i * 37 + 11) % 256 for i in range(count)),
        "g": bytes((i * 73 + 19) % 256 for i in range(count)),
        "b": bytes((i * 131 + 29) % 256 for i in range(count)),
        "a": bytes([255]) * count if opaque else bytes((0, 1, 127, 128, 254, 255)[i % 6] for i in range(count)),
    }
    result = bytearray(count * len(order))
    for i, channel in enumerate(order):
        result[i::len(order)] = values[channel]
    return bytes(result)


def front(src, w, h):
    return [*RAW, "-pixel_format", src, "-video_size", f"{w}x{h}", "-i"]


def cases():
    for w, h in ((17, 13), (96, 64)):
        count = 3 * w * h
        for src in FORMATS:
            data = pixels(src, count)
            for dst in FORMATS:
                tail = ["-pix_fmt", dst, *RAW]
                expected = success(*FF, *front(src, w, h), "-", *tail, "-", data=data)
                assert expected == pixels(dst, count, opaque="a" not in src), (src, dst, w, h)
                yield src, dst, w, h, data, tail, expected


def partials():
    for src in ("argb", "abgr"):
        data = pixels(src, 3 * 17 * 13)
        size = len(data) // 3
        args = [*front(src, 17, 13), "-", "-pix_fmt", "rgba", *RAW, "-"]
        for n in (0, 1, size - 1, size + 1, len(data) - 1):
            ref = run(*FF, *args, data=data[:n])
            assert ref.stdout == pixels("rgba", (n // size) * 17 * 13)
            yield args, data[:n], ref


def verify(binary, folder):
    source, output = folder / "in.bin", folder / "out.bin"
    for src, dst, w, h, data, tail, expected in cases():
        args = front(src, w, h)
        assert success(binary, *args, "pipe:0", *tail, "pipe:1", data=data) == expected, (src, dst, w, h)
        source.write_bytes(data)
        success(binary, "-y", *args, source, *tail, output)
        assert output.read_bytes() == expected, (src, dst, w, h)
        if src == dst:
            assert success(binary, *args, "-", *RAW, "-", data=data) == data
        if src in ("argb", "abgr"):
            one = success(binary, *args, "-", "-frames:v", "1", *tail, "-", data=data)
            assert one == expected[:len(expected)//3]
    for args, data, ref in partials():
        got = run(binary, *args, data=data)
        assert (got.returncode, got.stdout, bool(got.stderr)) == (ref.returncode, ref.stdout, bool(ref.stderr))
    for src in ("argb", "abgr"):
        data = pixels(src, 16 * 16)
        target = folder / "bad.bin"
        args = [*front(src, 16, 16), "-"]
        bad = [args + opts + RAW + [target] for opts in (
            ["-vf", "hflip"], ["-vf", "format=rgba"], ["-pix_fmt", "gray"], ["-pix_fmt", "yuv420p"])]
        bad.append([*front("gray", 16, 16), "-", "-pix_fmt", src, *RAW, target])
        bad.append([*front("rgb24", 16, 16), "-", "-vf", "hflip", "-pix_fmt", src, *RAW, target])
        bad.append([*args, "-c:v", "libx264", folder / "bad.mp4"])
        for cmd in bad:
            result = run(binary, *cmd, data=data)
            assert result.returncode == 1 and result.stderr and not cmd[-1].exists(), result
        result = run(binary, *args, *RAW, target, data=data[:-1])
        assert result.returncode == 69 and result.stderr and not target.exists(), result
    print("All 36 packed RGB conversions, copies, truncation and refusals passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        verify(Path(sys.argv[1]).resolve(), Path(directory))
