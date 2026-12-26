"""Byte-exact camera layout tests for YVYU422 rawvideo."""
from functools import lru_cache
from pathlib import Path
import subprocess
import sys
import tempfile


def run(*args, data=None):
    p = subprocess.run(args, input=data, capture_output=True, timeout=45)
    assert p.returncode == 0, (args, p.returncode, p.stderr)
    return p.stdout


def mismatch_422(got, want, w, h, layout):
    """Describe the first difference using zero-based output coordinates."""
    pairs = (w + 1) // 2
    differences = (i for i, (a, b) in enumerate(zip(got, want)) if a != b)
    offset = next(differences, min(len(got), len(want)))
    if offset == len(got) == len(want):
        return "identical bytes"
    padding_only = False
    if layout == "yuv422p":
        frame, pos = divmod(offset, (w + 2*pairs)*h)
        if pos < w*h:
            row, x = divmod(pos, w)
            pair, role = x//2, f"Y{x%2}"
        else:
            plane, pos = divmod(pos - w*h, pairs*h)
            row, pair = divmod(pos, pairs)
            role = "UV"[plane]
    else:
        roles = {"yuyv422": ("Y0", "U", "Y1", "V"), "yvyu422": ("Y0", "V", "Y1", "U"),
                 "uyvy422": ("U", "Y0", "V", "Y1")}[layout]
        stride = 4*pairs
        line, pos = divmod(offset, stride)
        frame, row = divmod(line, h)
        pair, slot = divmod(pos, 4)
        role = roles[slot]
        if w % 2 and pair == pairs - 1 and role == "Y1":
            role = "unused Y"
            padding_only = len(got) == len(want) and all(i % stride == pos for i in differences)
    expected = want[offset] if offset < len(want) else "EOF"
    actual = got[offset] if offset < len(got) else "EOF"
    return (f"{layout} offset={offset} frame={frame} row={row} pair={pair} role={role} "
            f"expected={expected} actual={actual} padding_only={padding_only}")


@lru_cache(maxsize=None)
def neutral_padding(src, dst):
    # FFmpeg's scalar packer writes 128 in the unused Y slot. Some SIMD
    # packers repeat the last luma. Determine which with a separate 1x1
    # frame, never from the image under test or from bmpeg's output.
    def pixel(layout, pad):
        return bytes({"yuv422p": (31, 67, 97), "yuyv422": (31, 67, pad, 97),
                      "uyvy422": (67, 31, 97, pad), "yvyu422": (31, 97, pad, 67)}[layout])

    got = run("ffmpeg", "-v", "error", "-f", "rawvideo", "-pixel_format", src,
              "-video_size", "1x1", "-i", "-", "-pix_fmt", dst, "-f", "rawvideo", "-",
              data=pixel(src, 199))
    assert got in (pixel(dst, 31), pixel(dst, 128)), ("FFmpeg padding probe", src, dst, got)
    return got == pixel(dst, 128)


def ffmpeg_422_expected(expected, w, src, dst):
    if w % 2 == 0 or src == dst or dst == "yuv422p" or not neutral_padding(src, dst):
        return expected
    stride = 2 * (w + 1)
    offset = stride - (1 if dst == "uyvy422" else 2)
    packed = bytearray(expected)
    packed[offset::stride] = bytes([128]) * (len(packed) // stride)
    return packed


def fixtures(w, h, padded):
    # Generate each plane first, independently of bmpeg's packed offsets.
    frames = {name: bytearray() for name in ("yvyu422", "yuyv422", "uyvy422", "yuv422p")}
    pairs = (w+1)//2
    for frame in range(3):
        y = bytes((i*13 + frame*31 + 3) % 256 for i in range(w*h))
        u = bytes((i*17 + frame*23 + 7) % 256 for i in range(pairs*h))
        v = bytes((i*71 + frame*11 + 101) % 256 for i in range(pairs*h))
        frames["yuv422p"].extend(y + u + v)
        for row in range(h):
            line = y[row*w:(row+1)*w]
            if w % 2:
                # Padding must survive passthrough. A new packed layout
                # duplicates the final visible luma instead.
                line += bytes([line[-1] ^ 255 if padded else line[-1]])
            for x in range(pairs):
                a, b = line[2*x:2*x+2]
                j = row*pairs + x
                frames["yvyu422"].extend((a, v[j], b, u[j]))
                frames["yuyv422"].extend((a, u[j], b, v[j]))
                frames["uyvy422"].extend((u[j], a, v[j], b))
    return frames


def verify(binary, folder):
    cases = 0
    source = folder / "input.raw"
    output = folder / "output.raw"
    for w, h in [(1, 1), (3, 2), (17, 13), (32, 17), (640, 360)]:
        inputs = fixtures(w, h, True)
        canonical = fixtures(w, h, False) if w % 2 else inputs
        for src, data in inputs.items():
            source.write_bytes(data)
            front = ["-f", "rawvideo", "-pixel_format", src, "-video_size", f"{w}x{h}", "-i"]
            if src == "yvyu422":
                implicit = run(binary, *front, "-", "-f", "rawvideo", "-", data=data)
                assert implicit == data, (w, h, src, mismatch_422(implicit, data, w, h, src))
                cases += 1
            for dst in inputs:
                if "yvyu422" not in (src, dst):
                    continue
                label = (w, h, src, dst)
                back = ["-pix_fmt", dst, "-f", "rawvideo"]
                expected = data if src == dst else canonical[dst]
                reference = run("ffmpeg", "-v", "error", *front, "-", *back, "-", data=data)
                oracle = ffmpeg_422_expected(expected, w, src, dst)
                assert reference == oracle, (
                    "FFmpeg byte order and padding", label, mismatch_422(reference, oracle, w, h, dst))
                got = run(binary, *front, "pipe:0", *back, "pipe:1", data=data)
                assert got == expected, ("pipe", label, mismatch_422(got, expected, w, h, dst))
                run(binary, "-y", *front, source, *back, output)
                saved = output.read_bytes()
                assert saved == expected, ("file", label, mismatch_422(saved, expected, w, h, dst))
                first = run(binary, *front, "-", "-frames:v", "1", *back, "-", data=data)
                one = expected[:len(expected)//3]
                assert first == one, ("first frame", label, mismatch_422(first, one, w, h, dst))
                cases += 4
    return cases


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        total = verify(str(Path(sys.argv[1]).resolve()), Path(directory))
    print(f"{total} cases passed")
