"""YA8 rawvideo and grayscale-alpha PAM. Run with python3 -B tests/raw_ya8.py /path/to/bmpeg."""
from pathlib import Path
import sys
import tempfile

from raw_pam import PAM, PIPE
from raw_rgb48 import FF, RAW, front, run, success

SIZES = ((1, 1), (17, 13), (96, 64), (257, 86))


def fixture(w, h):
    # The first transparent pixel has nonzero gray. The largest stream
    # visits every possible pair, including all gray values at zero alpha.
    count = 3 * w * h
    gray = bytes((i + 17) % 256 for i in range(count))
    alpha = bytes((i * 71 + i // 256) % 256 for i in range(count))
    packed = bytearray(2 * count)
    packed[::2], packed[1::2] = gray, alpha
    # RGB and BGR have identical triples for gray. Only the four-byte
    # layouts retain alpha, and none of the layouts premultiply gray.
    rgb = bytearray(3 * count)
    rgb[::3] = rgb[1::3] = rgb[2::3] = gray
    rgba = bytearray(4 * count)
    rgba[::4] = rgba[1::4] = rgba[2::4] = gray
    rgba[3::4] = alpha
    header = (f"P7\nWIDTH {w}\nHEIGHT {h}\nDEPTH 2\nMAXVAL 255\n"
              "TUPLTYPE GRAYSCALE_ALPHA\nENDHDR\n").encode()
    step = 2 * w * h
    stream = b"".join(header + packed[i:i+step] for i in range(0, len(packed), step))
    return stream, {
        "ya8": bytes(packed), "gray": gray, "rgba": bytes(rgba), "bgra": bytes(rgba),
        "rgb24": bytes(rgb), "bgr24": bytes(rgb),
    }


def conversions(binary, folder):
    source, output = folder / "source.bin", folder / "out.bin"
    for w, h in SIZES:
        stream, expected = fixture(w, h)
        raw = front("ya8", f"{w}x{h}")
        named = [*PIPE, *PAM, "-i"]
        for args, data in ((raw, expected["ya8"]), (named, stream), ([*PIPE, "-i"], stream)):
            source.write_bytes(data)
            assert success(binary, *args, "-", *RAW, "-", data=data) == expected["ya8"]
            for layout, want in expected.items():
                tail = ["-pix_fmt", layout, *RAW]
                label = (w, h, args, layout)
                if args in (raw, named):
                    assert success(*FF, *args, "-", *tail, "-", data=data) == want, ("FFmpeg", label)
                assert success(binary, *args, "pipe:0", *tail, "pipe:1", data=data) == want, label
                success(binary, "-y", *args, source, *tail, output)
                assert output.read_bytes() == want, label
                limited = success(binary, *args, "-", "-frames:v", "1", *tail, "-", data=data)
                assert limited == want[:len(want)//3], label


def pam_output(binary, folder):
    source, output = folder / "in.ya8", folder / "out.pam"
    for w, h in SIZES:
        expected, samples = fixture(w, h)
        data = samples["ya8"]
        source.write_bytes(data)
        args = front("ya8", f"{w}x{h}")
        tail = [*PAM, *PIPE]
        encoded = success(binary, *args, "pipe:0", *tail, "pipe:1", data=data)
        assert encoded == expected, ("PAM wire bytes", w, h)
        success(binary, "-y", *args, source, "-pix_fmt", "ya8", *tail, output)
        assert output.read_bytes() == expected, ("PAM file", w, h)

        # Decode the writer's actual bytes independently and through both
        # bmpeg reader routes. Transparent pixels must keep their gray byte.
        decode = [*PIPE, *PAM, "-i", "-", "-pix_fmt", "ya8", *RAW, "-"]
        assert success(*FF, *decode, data=encoded) == data, ("FFmpeg", w, h)
        assert success(binary, *decode, data=encoded) == data
        assert success(binary, *PIPE, "-i", output, *RAW, "-") == data

        frame = len(expected) // 3
        limited = success(binary, *args, "-", "-frames:v", "2", *tail, "-", data=data)
        assert limited == expected[:2*frame]
        size = 2 * w * h
        partial = run(binary, *args, "-", *tail, "-", data=data[:size+1])
        assert partial.returncode == 0 and partial.stderr and partial.stdout == expected[:frame], (w, h)
        failed = folder / "short.pam"
        short = run(binary, *args, "-", *tail, failed, data=data[:size-1])
        assert short.returncode == 69 and short.stderr and not failed.exists(), short


def errors(binary, folder):
    def reject(args, data, code=1, name="bad.bin"):
        target = folder / name
        result = run(binary, *args, target, data=data)
        assert result.returncode == code and result.stderr and not target.exists(), result

    _, samples = fixture(17, 13)
    data = samples["ya8"]
    frame = 17 * 13 * 2
    tail = ["-pix_fmt", "ya8", *RAW]
    for layout in ("ya8", "bgra", "rgb24", "bgr24"):
        args = [*front("ya8", "17x13"), "-", "-pix_fmt", layout, *RAW]
        out_frame = len(samples[layout]) // 3
        for n in (0, 1, frame-1, frame+1, len(data)-1):
            ref = run(*FF, *args, "-", data=data[:n])
            got = run(binary, *args, "-", data=data[:n])
            assert ref.stdout == samples[layout][:n//frame*out_frame], (layout, n)
            assert (got.returncode, got.stdout, bool(got.stderr)) == (ref.returncode, ref.stdout, bool(ref.stderr)), (layout, n)
        reject(args, data[:frame-1], code=69)

    stream, samples = fixture(16, 16)
    data = samples["ya8"]
    base = [*front("ya8", "16x16"), "-"]
    pipe = [*PIPE, "-i", "-"]
    for name in ("gray", "rgba", "ya16le", "ya16be", "rgb24", "yuv420p"):
        reject([*front(name, "16x16"), "-", *tail], bytes(16*16*12))
    for layout in ("ya16le", "ya16be", "gray16be", "argb", "yuv420p"):
        reject([*base, "-pix_fmt", layout, *RAW], data)
    for opts in (["-vf", "hflip"], ["-vf", "format=ya8"], ["-s", "8x8"], ["-r", "30"]):
        reject([*base, *opts, *tail], data)
        reject([*pipe, *opts, *tail], stream)
        reject([*base, *opts, *PAM, *PIPE], data)
    reject([*base, "-c:v", "libx264"], data, name="bad.mp4")
    reject([*base, *PIPE], data)
    for codec in ("pgm", "ppm", "png", "bmp", "mjpeg"):
        reject([*base, "-c:v", codec, *PIPE], data)
    for layout in ("gray", "rgb24", "rgba", "ya16be"):
        reject([*base, "-pix_fmt", layout, *PAM, *PIPE], data)
    first = stream[:len(stream)//3]
    gray = b"P7\nWIDTH 16\nHEIGHT 16\nDEPTH 1\nMAXVAL 255\nTUPLTYPE GRAYSCALE\nENDHDR\n" + bytes(256)
    wide = b"P7\nWIDTH 16\nHEIGHT 16\nDEPTH 2\nMAXVAL 65535\nTUPLTYPE GRAYSCALE_ALPHA\nENDHDR\n" + bytes(1024)
    for bad in (first[:-1], stream[:-1], gray, wide, first + gray, first + wide,
                first + fixture(17, 16)[0], b"P5\n16 16\n255\n" + bytes(256)):
        reject([*pipe, *tail], bad)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        binary = Path(sys.argv[1]).resolve()
        conversions(binary, Path(directory))
        pam_output(binary, Path(directory))
        errors(binary, Path(directory))
    print("YA8 copies, PAM round trips, gray and packed RGB expansion, truncation and refusals passed")
