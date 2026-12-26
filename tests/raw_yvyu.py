"""Byte-exact camera layout tests for YVYU422 rawvideo."""
from pathlib import Path
import subprocess
import sys
import tempfile


def run(*args, data=None):
    p = subprocess.run(args, input=data, capture_output=True, timeout=45)
    assert p.returncode == 0, (args, p.returncode, p.stderr)
    return p.stdout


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
                assert run(binary, *front, "-", "-f", "rawvideo", "-", data=data) == data, (w, h, src)
                cases += 1
            for dst in inputs:
                if "yvyu422" not in (src, dst):
                    continue
                label = (w, h, src, dst)
                back = ["-pix_fmt", dst, "-f", "rawvideo"]
                expected = data if src == dst else canonical[dst]
                reference = run("ffmpeg", "-v", "error", *front, "-", *back, "-", data=data)
                assert reference == expected, ("FFmpeg byte order and padding", label)
                got = run(binary, *front, "pipe:0", *back, "pipe:1", data=data)
                assert got == reference, ("pipe", label)
                run(binary, "-y", *front, source, *back, output)
                assert output.read_bytes() == reference, ("file", label)
                first = run(binary, *front, "-", "-frames:v", "1", *back, "-", data=data)
                assert first == reference[:len(reference)//3], ("first frame", label)
                cases += 4
    return cases


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        total = verify(str(Path(sys.argv[1]).resolve()), Path(directory))
    print(f"{total} cases passed")
