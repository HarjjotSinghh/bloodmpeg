"""Packed 16-bit RGB and BGR. Run with python3 -B tests/raw_rgb48.py /path/to/bmpeg."""
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

FORMATS = ("rgb48le", "rgb48be", "bgr48le", "bgr48be")
RAW = ["-f", "rawvideo"]
FF = ["ffmpeg", "-v", "error"]
FIRST = {
    "rgb48le": "23016745ab89",
    "rgb48be": "0123456789ab",
    "bgr48le": "ab8967452301",
    "bgr48be": "89ab45670123",
}


def fixture(layout, w, h):
    # Pack independent 16-bit samples directly in the requested destination.
    # Include low-bit changes that an 8-bit or YUV detour cannot preserve.
    pack = struct.Struct("<HHH" if layout.endswith("le") else ">HHH")
    values = [(0x0123, 0x4567, 0x89ab), (0, 65535, 1), (65534, 32768, 32767)]
    data = bytearray()
    for i in range(w * h * 3):
        rgb = values[i] if i < len(values) else ((i*257+3) & 65535, (i*997+7) & 65535, (i*73+13) & 65535)
        data.extend(pack.pack(*(rgb if layout.startswith("rgb") else rgb[::-1])))
    assert data[:6] == bytes.fromhex(FIRST[layout])
    assert len(data) == 18 * w * h
    return bytes(data)


def front(layout, size):
    return [*RAW, "-pixel_format", layout, "-video_size", size, "-i"]


def run(*args, data=None):
    return subprocess.run(args, input=data, capture_output=True, timeout=45)


def success(*args, data=None):
    result = run(*args, data=data)
    assert result.returncode == 0, (args, result.stderr)
    return result.stdout


def conversions(binary, folder):
    source, target = folder / "input.bin", folder / "output.bin"
    for w, h in ((1, 1), (17, 13), (96, 64), (257, 43)):
        frames = {name: fixture(name, w, h) for name in FORMATS}
        for src, data in frames.items():
            args = front(src, f"{w}x{h}")
            source.write_bytes(data)
            assert success(binary, *args, "-", *RAW, "-", data=data) == data
            for dst, expected in frames.items():
                tail = ["-pix_fmt", dst, *RAW]
                label = (w, h, src, dst)
                oracle = success(*FF, *args, "-", *tail, "-", data=data)
                assert oracle == expected, ("FFmpeg", label)
                assert success(binary, *args, "pipe:0", *tail, "pipe:1", data=data) == expected, label
                success(binary, "-y", *args, source, *tail, target)
                assert target.read_bytes() == expected, label
                one = success(binary, *args, "-", "-frames:v", "1", *tail, "-", data=data)
                assert one == expected[:w*h*6], label


def refusals(binary, folder):
    target = folder / "bad.bin"
    for src, dst in zip(FORMATS, reversed(FORMATS)):
        data = fixture(src, 17, 13)
        frame = 17 * 13 * 6
        args = [*front(src, "17x13"), "-"]
        tail = ["-pix_fmt", dst, *RAW, "-"]
        for n in (0, 1, 5, frame-1, frame+1, len(data)-1):
            ref = run(*FF, *args, *tail, data=data[:n])
            got = run(binary, *args, *tail, data=data[:n])
            assert ref.stdout == fixture(dst, 17, 13)[:n//frame*frame]
            assert (got.returncode, got.stdout, bool(got.stderr)) == (ref.returncode, ref.stdout, bool(ref.stderr)), (src, n)
        short = run(binary, *args, *RAW, target, data=data[:frame-1])
        assert short.returncode == 69 and short.stderr and not target.exists(), short

        # Use even dimensions here so unrelated geometry checks cannot mask a conversion.
        base = [*front(src, "16x16"), "-"]
        commands = [base + opts + RAW + [target] for opts in (
            ["-pix_fmt", "rgb24"], ["-pix_fmt", "rgba64le"], ["-pix_fmt", "gray"],
            ["-pix_fmt", "yuv420p"], ["-vf", "hflip"], ["-vf", f"format={dst}"],
            ["-s", "8x8"], ["-r", "30"])]
        commands += [[*front(other, "16x16"), "-", "-pix_fmt", dst, *RAW, target]
                     for other in ("rgb24", "rgba", "yuv420p", "rgb48xx")]
        commands += [[*front(src, bad), "-", *RAW, target]
                     for bad in ("0x2", "2x0", "4097x2", "2x4097", "bogus", "18446744073709551616x2")]
        commands.append([*base, "-c:v", "libx264", folder / "bad.mp4"])
        for cmd in commands:
            result = run(binary, *cmd, data=fixture(src, 16, 16))
            assert result.returncode == 1 and result.stderr and not cmd[-1].exists(), result


if __name__ == "__main__":
    binary = Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory() as directory:
        conversions(binary, Path(directory))
        refusals(binary, Path(directory))
    print("RGB48 and BGR48 byte order, channel order, copies, truncation and refusals passed")
