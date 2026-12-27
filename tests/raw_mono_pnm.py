"""One-bit rawvideo to PGM/PPM. Run with python3 -B tests/raw_mono_pnm.py /path/to/bmpeg."""
from pathlib import Path
import sys
import tempfile

from raw_mono import expand, fixture
from raw_rgb48 import FF, RAW, front, run, success

PIPE = ["-f", "image2pipe"]
CODECS = (("pgm", "gray"), ("ppm", "rgb24"))


def wire(data, name, w, h, codec):
    gray = expand(data, w, name)
    magic, channels = ("P5", 1) if codec == "pgm" else ("P6", 3)
    header = f"{magic}\n{w} {h}\n255\n".encode()
    raster = bytearray(len(gray) * channels)
    for c in range(channels):
        raster[c::channels] = gray
    size = w * h * channels
    return [header + raster[i:i+size] for i in range(0, len(raster), size)], bytes(raster)


def verify(binary, folder, name, w, h):
    source, target = folder / "bits.bin", folder / "images.bin"
    packed, alternate = fixture(w, h)
    # Repeat frame one with changed pad bits after two distinct frames.
    size = len(packed) // 3
    data = packed + alternate[:size]
    source.write_bytes(alternate + packed[:size])
    args = front(name, f"{w}x{h}")
    for codec, layout in CODECS:
        label = name, codec, w, h
        frames, raster = wire(data, name, w, h, codec)
        assert len(frames) == 4 and frames[0] == frames[-1], label
        expected = b"".join(frames)
        tail = ["-c:v", codec, *PIPE]
        got = success(binary, *args, "pipe:0", *tail, "pipe:1", data=data)
        assert got == expected, label
        decode = [*PIPE, "-c:v", codec, "-i", "-", "-pix_fmt", layout, *RAW, "-"]
        assert success(*FF, *decode, data=got) == raster, label
        ref = success(*FF, *args, "-", "-pix_fmt", layout, *tail, "-", data=data)
        assert success(*FF, *decode, data=ref) == raster, ("FFmpeg", label)
        success(binary, "-y", *args, source, "-pix_fmt", layout, *tail, target)
        assert target.read_bytes() == expected, label
        limited = success(binary, *args, "-", "-frames:v", "2", *tail, "-", data=data)
        assert limited == frames[0] + frames[1], label
        short = run(binary, *args, "-", *tail, folder / "short.bin", data=data[:size-1])
        assert short.returncode == 69 and short.stderr and not (folder / "short.bin").exists(), label
        partial = run(binary, *args, "-", *tail, "-", data=data[:size+1])
        assert partial.returncode == 0 and partial.stderr and partial.stdout == frames[0], label


def refusals(binary, folder, name):
    data, _ = fixture(16, 16)
    args = [*front(name, "16x16"), "-"]
    target = folder / "bad.bin"
    blocked = [["-c:v", codec] for codec in ("pam", "pbm", "png")]
    for codec, wrong in (("pgm", "rgb24"), ("ppm", "gray")):
        for opts in (["-vf", "hflip"], ["-s", "8x8"], ["-r", "30"], ["-pix_fmt", wrong]):
            blocked.append(["-c:v", codec, *opts])
    for opts in blocked:
        result = run(binary, *args, *opts, *PIPE, target, data=data)
        assert result.returncode == 1 and result.stderr and not target.exists(), (name, opts, result)


if __name__ == "__main__":
    binary = Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        for name in ("monob", "monow"):
            for w, h in ((1, 3), (8, 4), (9, 5), (17, 13), (96, 64)):
                verify(binary, folder, name, w, h)
            refusals(binary, folder, name)
    print("One-bit PGM and PPM wire bytes, decoding, limits, truncation and refusals passed")
