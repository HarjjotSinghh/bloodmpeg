"""Planar 8-bit RGB (gbrp) and RGBA (gbrap) rawvideo. Run with python3 -B tests/raw_gbrp.py /path/to/bmpeg."""
from pathlib import Path
import subprocess
import sys
import tempfile

PLANAR = ("gbrp", "gbrap")
PACKED = ("rgb24", "bgr24", "rgba", "bgra", "argb", "abgr")
FORMATS = PLANAR + PACKED
SIZES = ((1, 1), (17, 13), (96, 64))
RAW = ["-f", "rawvideo"]
FF = ["ffmpeg", "-v", "error"]


def run(*args, data=None):
    return subprocess.run(args, input=data, capture_output=True, timeout=45)


def success(*args, data=None):
    result = run(*args, data=data)
    assert result.returncode == 0, (args, result.stderr)
    return result.stdout


def frame_bytes(layout, w, h, frame_index=0, opaque=False):
    # Pixel 0 of frame 0 has alpha=0 and nonzero RGB to verify no premultiplication.
    n = w * h
    start = frame_index * n
    values = {
        "r": bytes(((start + i) * 37 + 11) % 256 for i in range(n)),
        "g": bytes(((start + i) * 73 + 19) % 256 for i in range(n)),
        "b": bytes(((start + i) * 131 + 29) % 256 for i in range(n)),
        "a": bytes([255]) * n if opaque else bytes((0, 1, 127, 128, 254, 255)[(start + i) % 6] for i in range(n)),
    }
    if layout == "gbrp":
        return values["g"] + values["b"] + values["r"]
    if layout == "gbrap":
        return values["g"] + values["b"] + values["r"] + values["a"]
    order = layout.removesuffix("24")
    result = bytearray(n * len(order))
    for i, channel in enumerate(order):
        result[i::len(order)] = values[channel]
    return bytes(result)


def stream(layout, w, h, frames=3, opaque=False):
    return b"".join(frame_bytes(layout, w, h, f, opaque=opaque) for f in range(frames))


def front(src, w, h):
    return [*RAW, "-pixel_format", src, "-video_size", f"{w}x{h}", "-i"]


def cases():
    for w, h in SIZES:
        for src in FORMATS:
            data = stream(src, w, h, frames=3)
            for dst in FORMATS:
                if src not in PLANAR and dst not in PLANAR:
                    continue
                tail = ["-pix_fmt", dst, *RAW]
                expected = success(*FF, *front(src, w, h), "-", *tail, "-", data=data)
                assert expected == stream(dst, w, h, frames=3, opaque="a" not in src), (src, dst, w, h)
                yield src, dst, w, h, data, tail, expected


def partials():
    for src, dst in (("gbrp", "gbrp"), ("gbrp", "rgba"), ("gbrap", "gbrap"), ("gbrap", "argb"), ("gbrap", "rgb24")):
        data = stream(src, 17, 13, frames=3)
        size = len(data) // 3
        args = [*front(src, 17, 13), "-", "-pix_fmt", dst, *RAW, "-"]
        for n in (0, 1, size - 1, size + 1, len(data) - 1):
            ref = run(*FF, *args, data=data[:n])
            assert ref.stdout == stream(dst, 17, 13, frames=n // size, opaque="a" not in src), (src, dst, n)
            yield args, data[:n], ref


def verify(binary, folder):
    source, output = folder / "in.bin", folder / "out.bin"
    for src, dst, w, h, data, tail, expected in cases():
        args = front(src, w, h)
        label = (src, dst, w, h)
        assert success(binary, *args, "pipe:0", *tail, "pipe:1", data=data) == expected, label
        source.write_bytes(data)
        success(binary, "-y", *args, source, *tail, output)
        assert output.read_bytes() == expected, label
        if src == dst:
            assert success(binary, *args, "-", *RAW, "-", data=data) == data, label
        one = success(binary, *args, "-", "-frames:v", "1", *tail, "-", data=data)
        assert one == expected[:len(expected) // 3], label
        two = success(binary, *args, "-", "-frames:v", "2", *tail, "-", data=data)
        assert two == expected[:2 * (len(expected) // 3)], label

    for args, data, ref in partials():
        got = run(binary, *args, data=data)
        assert (got.returncode, got.stdout, bool(got.stderr)) == (ref.returncode, ref.stdout, bool(ref.stderr))

    for src in PLANAR:
        data = stream(src, 16, 16, frames=1)
        target = folder / "bad.bin"
        args = [*front(src, 16, 16), "-"]
        bad = [args + opts + RAW + [target] for opts in (
            ["-vf", "hflip"], ["-vf", "format=rgba"], ["-vf", f"format={src}"],
            ["-filter_complex", "[0:v]hflip[v]", "-map", "[v]"],
            ["-s", "8x8"], ["-r", "30"], ["-color_range", "tv"],
            ["-pix_fmt", "gray"], ["-pix_fmt", "ya8"], ["-pix_fmt", "yuv420p"],
            ["-pix_fmt", "nv12"], ["-pix_fmt", "rgb0"], ["-pix_fmt", "0bgr"],
            ["-pix_fmt", "rgb48le"], ["-pix_fmt", "gray16le"], ["-pix_fmt", "monow"],
        )]
        for other in ("gray", "ya8", "yuv420p", "rgb0", "0bgr", "rgb48le", "gray16le", "monow"):
            bad.append([*front(other, 16, 16), "-", "-pix_fmt", src, *RAW, target])
        bad.append([*front("rgb24", 16, 16), "-", "-vf", "hflip", "-pix_fmt", src, *RAW, target])
        bad.append([*front("rgb24", 16, 16), "-", "-vf", f"format={src}", *RAW, target])
        bad.append([*front("argb", 16, 16), "-", "-r", "30", "-pix_fmt", src, *RAW, target])
        bad.append([*args, "-c:v", "libx264", folder / "bad.mp4"])
        bad.append([*args, "-f", "image2pipe", "-c:v", "png", target])
        bad.append([*args, "-frames:v", "1", folder / "bad.png"])
        for size in ("0x2", "2x0", "4097x2", "2x4097", "bogus"):
            bad.append([*RAW, "-pixel_format", src, "-video_size", size, "-i", "-", *RAW, target])
        for cmd in bad:
            result = run(binary, *cmd, data=data)
            assert result.returncode == 1 and result.stderr and not cmd[-1].exists(), (cmd, result)
        short = run(binary, *args, *RAW, target, data=data[:-1])
        assert short.returncode == 69 and short.stderr and not target.exists(), short
    print("All 28 planar RGB/RGBA conversions, copies, multi-frame, truncation and refusals passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        verify(Path(sys.argv[1]).resolve(), Path(directory))
