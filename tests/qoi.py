"""Compare QOI stills with FFmpeg. Run with an absolute path to bmpeg."""
import json
import os
import random
import subprocess
import sys
import tempfile
from pathlib import Path


def ff(*args, data=None):
    return subprocess.check_output(["ffmpeg", "-v", "error", "-xerror", *args], input=data, timeout=30)


def run(src, dst, reject=False):
    result = subprocess.run([sys.argv[1], "-i", src, "-frames:v", "1", dst], env={**os.environ, "PATH": ""},
                            capture_output=True, timeout=30)
    if reject:
        assert result.returncode == 1 and b"QOI" in result.stderr and not dst.exists(), result
    else:
        assert result.returncode == 0, result.stderr


def fixtures(tmp):
    for fmt, step in (("rgb24", 3), ("rgba", 4)):
        rng = random.Random(377)
        dark = bytes([0, 0, 0, 255][:step])
        bright = bytes([255, 254, 253, 8][:step])
        for i, (w, h, pixels) in enumerate([
            (1, 1, dark),
            (127, 1, dark * 63 + bright * 63 + dark),
            (17, 9, rng.randbytes(17 * 9 * step)),
            (31, 5, b"".join(bytes([v % 256, (v + 1) % 256, (v + 2) % 256, 123][:step])
                              for v in range(245, 400))),
        ]):
            source = tmp / f"{fmt}-{i}.qoi"
            ff("-f", "rawvideo", "-pix_fmt", fmt, "-s", f"{w}x{h}", "-i", "-", "-frames:v", "1", source, data=pixels)
            check(source, "qoi", fmt, w, h, pixels)
            yield source, fmt, w, h, pixels


def check(path, codec, fmt, w, h, pixels):
    info = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-of", "json",
                      "-show_entries", "stream=codec_name,width,height,pix_fmt", path], timeout=30))["streams"]
    assert info == [dict(width=w, height=h, pix_fmt=fmt, codec_name=codec)], info
    assert ff("-i", path, "-f", "rawvideo", "-pix_fmt", fmt, "-") == pixels, path


def main(tmp):
    for source, fmt, w, h, pixels in fixtures(tmp):
        decoded = source.with_suffix(".png")
        run(source, decoded)
        check(decoded, "png", fmt, w, h, pixels)
        encoded = tmp / ("out-" + source.name)
        run(decoded, encoded)
        check(encoded, "qoi", fmt, w, h, pixels)
        assert encoded.read_bytes()[:14] == source.read_bytes()[:14]

    gray = tmp / "gray.pgm"
    gray.write_bytes(b"P5\n1 1\n255\nA")
    run(gray, tmp / "gray.qoi", reject=True)

    one = (tmp / "rgb24-0.qoi").read_bytes()
    for i, bad in enumerate([one[:13], one[:-1], one[:-8] + bytes(8), one[:4] + bytes(4) + one[8:],
                             one[:4] + b"\xff" * 8 + one[12:], one[:12] + b"\x02" + one[13:],
                             one[:13] + b"\x02" + one[14:],
                             *(one[:14] + payload + one[-8:] for payload in
                               [b"\xfe\x00", b"\xff\x00", b"\x80", b"\xc1", b"\xc0\xc0"])]):
        src = tmp / f"bad-{i}.qoi"
        src.write_bytes(bad)
        run(src, src.with_suffix(".png"), reject=True)
    print("QOI round-trip pixels, metadata and malformed files passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        main(Path(folder))
