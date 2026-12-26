"""Packed RGBA64/BGRA64. Run with python3 -B tests/raw_rgba64.py /path/to/bmpeg."""
from pathlib import Path
import struct
import sys
import tempfile

from raw_rgb48 import FF, RAW, front, run, success

FORMATS = ("rgba64le", "rgba64be", "bgra64le", "bgra64be")
FIRST = {
    "rgba64le": "23016745ab890000feff008001003412",
    "rgba64be": "0123456789ab0000fffe800000011234",
    "bgra64le": "ab8967452301000001000080feff3412",
    "bgra64be": "89ab45670123000000018000fffe1234",
}


def fixture(layout, w, h):
    # Pack each layout directly from named components. Keep distinct colors
    # at zero alpha and cover all 65536 alpha words in the largest case.
    pack = struct.Struct("<4H" if layout.endswith("le") else ">4H")
    initial = [(0x0123, 0x4567, 0x89ab, 0), (65534, 32768, 1, 0x1234), (1, 255, 256, 65535)]
    data = bytearray()
    for i in range(3 * w * h):
        if i < len(initial):
            r, g, b, a = initial[i]
        else:
            r, g, b = (257*i+3) & 65535, (997*i+7) & 65535, (73*i+13) & 65535
            a = (i - len(initial)) & 65535
        data.extend(pack.pack(r, g, b, a) if layout.startswith("rgba") else pack.pack(b, g, r, a))
    assert data[:16] == bytes.fromhex(FIRST[layout])
    assert len(data) == 24 * w * h
    return bytes(data)


def reference(args, data, src, dst):
    # FFmpeg 9.1 swscale quantizes color when crossing RGBA64/BGRA64.
    # Decode and change endianness within the source family, then exchange
    # whole R/B words independently of fixture()'s numeric sample packing.
    layout = src[:-2] + dst[-2:]
    result = run(*FF, *args, "-", "-pix_fmt", layout, *RAW, "-", data=data)
    if layout != dst:
        packed = bytearray(result.stdout)
        assert len(packed) % 8 == 0
        for byte in (0, 1):
            packed[byte::8], packed[byte+4::8] = packed[byte+4::8], packed[byte::8]
        result.stdout = bytes(packed)
    return result


def lossless(args, data, src, dst):
    result = reference(args, data, src, dst)
    assert result.returncode == 0, (result.args, result.stderr)
    return result.stdout


def conversions(binary, folder):
    source, target = folder / "input.bin", folder / "output.bin"
    for w, h in ((1, 1), (17, 13), (96, 64), (257, 86)):
        frames = {name: fixture(name, w, h) for name in FORMATS}
        for src, data in frames.items():
            args = front(src, f"{w}x{h}")
            source.write_bytes(data)
            assert success(binary, *args, "-", *RAW, "-", data=data) == data
            for dst, expected in frames.items():
                tail = ["-pix_fmt", dst, *RAW]
                label = (src, dst, w, h)
                assert lossless(args, data, src, dst) == expected, ("FFmpeg", label)
                assert success(binary, *args, "pipe:0", *tail, "pipe:1", data=data) == expected, label
                success(binary, "-y", *args, source, *tail, target)
                assert target.read_bytes() == expected, label
                limited = success(binary, *args, "-", "-frames:v", "2", *tail, "-", data=data)
                assert limited == expected[:2*w*h*8], label


def refusals(binary, folder):
    target = folder / "bad.bin"
    for src, dst in zip(FORMATS, reversed(FORMATS)):
        data = fixture(src, 17, 13)
        expected = fixture(dst, 17, 13)
        frame = 17 * 13 * 8
        args = [*front(src, "17x13"), "-"]
        tail = ["-pix_fmt", dst, *RAW, "-"]
        for n in (0, 1, 7, frame-1, frame+1, len(data)-1):
            ref = reference(args[:-1], data[:n], src, dst)
            got = run(binary, *args, *tail, data=data[:n])
            assert ref.stdout == expected[:n//frame*frame]
            assert (got.returncode, got.stdout, bool(got.stderr)) == (ref.returncode, ref.stdout, bool(ref.stderr)), (src, n)
        short = run(binary, *args, *RAW, target, data=data[:frame-1])
        assert short.returncode == 69 and short.stderr and not target.exists(), short

        base = [*front(src, "16x16"), "-"]
        commands = [base + opts + RAW + [target] for opts in (
            ["-pix_fmt", "rgb48le"], ["-pix_fmt", "bgr48be"], ["-pix_fmt", "rgba"],
            ["-pix_fmt", "yuv420p"], ["-vf", "hflip"], ["-vf", f"format={dst}"],
            ["-s", "8x8"], ["-r", "30"])]
        commands += [[*front(other, "16x16"), "-", "-pix_fmt", dst, *RAW, target]
                     for other in ("rgb48be", "bgr48le", "bgra", "rgba64xx")]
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
    print("RGBA64 and BGRA64 copies, alpha, swaps, truncation and refusals passed")
