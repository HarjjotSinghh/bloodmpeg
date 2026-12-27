"""One-bit rawvideo input. Run with python3 -B tests/raw_mono.py /path/to/bmpeg."""
from pathlib import Path
import subprocess
import sys
import tempfile

RAW = ["-f", "rawvideo"]
FF = ["ffmpeg", "-v", "error"]


def run(*args, data=None):
    return subprocess.run(args, input=data, capture_output=True, timeout=45)


def success(*args, data=None):
    result = run(*args, data=data)
    assert result.returncode == 0, (args, result.stderr)
    return result.stdout


def fixture(w, h):
    # Distinct rows, including arbitrary low padding bits. The second stream
    # changes only the padding, so expansions must agree and copies must not.
    stride = (w + 7) // 8
    packed = bytearray((i * 73 + 129) % 256 for i in range(3 * h * stride))
    alternate = packed.copy()
    for end in range(stride - 1, len(packed), stride):
        alternate[end] ^= (1 << (stride * 8 - w)) - 1
    return bytes(packed), bytes(alternate)


def expand(data, w, name):
    stride = (w + 7) // 8
    white = "0" if name == "monow" else "1"
    gray = bytearray()
    for at in range(0, len(data), stride):
        row = "".join(f"{byte:08b}" for byte in data[at:at + stride])
        gray.extend(255 if bit == white else 0 for bit in row[:w])
    return bytes(gray)


def verify(binary, folder, name, w, h):
    front = [*RAW, "-pixel_format", name, "-video_size", f"{w}x{h}", "-i"]
    packed, alternate = fixture(w, h)
    gray = expand(packed, w, name)
    assert expand(alternate, w, name) == gray
    assert len(gray) == 3 * w * h
    source = folder / "bits.bin"
    output = folder / "out.bin"
    source.write_bytes(alternate)
    for layout in (name, "gray", "rgb24", "bgr24", "rgba", "bgra"):
        tail = ["-pix_fmt", layout, *RAW]
        expected = success(*FF, *front, "-", *tail, "-", data=packed)
        if layout == name:
            assert expected == packed
        else:
            channels = 1 if layout == "gray" else 4 if layout.endswith("a") else 3
            assert all(expected[i::channels] == gray for i in range(min(channels, 3))), (name, layout, w, h)
            if channels == 4:
                assert expected[3::4] == bytes([255]) * len(gray), (name, layout, w, h)
        assert success(binary, *front, "pipe:0", *tail, "pipe:1", data=packed) == expected
        assert success(binary, *front, "-", "-frames:v", "1", *tail, "-", data=packed) == expected[:len(expected)//3]
        success(binary, "-y", *front, source, *tail, output)
        assert output.read_bytes() == (alternate if layout == name else expected)
    assert success(binary, *front, "-", *RAW, "-", data=alternate) == alternate


def errors(binary, folder, name, other):
    packed, _ = fixture(17, 13)
    size = len(packed) // 3
    front = [*RAW, "-pixel_format", name, "-video_size", "17x13", "-i", "-"]
    for layout in ("gray", "bgr24", "rgba", "bgra"):
        args = [*front, "-pix_fmt", layout, *RAW, "-"]
        for data in (b"", packed[:1], packed[:size-1], packed[:size+1], packed[:-1]):
            ref = run(*FF, *args, data=data)
            got = run(binary, *args, data=data)
            assert (got.returncode, got.stdout, bool(got.stderr)) == (
                ref.returncode, ref.stdout, bool(ref.stderr)), (name, layout, len(data), got.stderr)
    target = folder / "bad.bin"
    bad = [front + ["-pix_fmt", fmt] for fmt in (other, "yuv420p", "argb")]
    bad += [front + ["-vf", vf] for vf in ("hflip", "format=rgb24")]
    bad += [[*RAW, "-pixel_format", name, "-s", dim, "-i", "-"]
            for dim in ("0x2", "2x0", "4097x2", "2x4097", "bogus", "18446744073709551616x2")]
    bad.append([*RAW, "-pixel_format", "gray", "-s", "3x3", "-i", "-", "-pix_fmt", name])
    for args in bad:
        result = run(binary, *args, *RAW, target, data=packed)
        assert result.returncode == 1 and result.stderr and not target.exists(), result
    result = run(binary, *front, *RAW, target, data=packed[:size-1])
    assert result.returncode == 69 and result.stderr and not target.exists(), result


if __name__ == "__main__":
    binary = Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        for name, other in (("monow", "monob"), ("monob", "monow")):
            for w, h in ((1, 3), (8, 4), (9, 5), (17, 13), (96, 64), (1025, 513)):
                verify(binary, folder, name, w, h)
            errors(binary, folder, name, other)
    print("monow and monob copies, gray/RGB expansion, padding, truncation and refusals passed")
