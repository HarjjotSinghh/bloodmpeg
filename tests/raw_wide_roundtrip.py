"""Wide rawvideo through a PNM pipe and back. Run with python3 -B tests/raw_wide_roundtrip.py /path/to/bmpeg."""
from pathlib import Path
import struct
import sys
import tempfile

from raw_rgb48 import RAW, front, run, success
from raw_wide_pnm_out import FAMILIES, PIPE, decode, wire

W, H = 17, 13
MARKERS = (b"# P7\nENDHDR\n", b"\nP7\n#\tENDHDR", b" \tENDHDR\nP7\n")


def rasters(channels):
    """Three big-endian rasters. No separator follows the last sample."""
    frames = []
    stride = 2 * channels
    for index, marker in enumerate(MARKERS):
        data = bytearray((i * 73 + index * 19 + i // stride) % 256 for i in range(W * H * stride))
        data[:len(marker)] = marker
        data[-len(marker):] = MARKERS[(index + 1) % 3]
        # Each sample pair differs in the low bit. Retain nonzero gray or
        # RGB under transparent alpha, then alpha 1 in the adjacent pixel.
        middle = W * H // 2 * stride
        for low in (0, 1):
            words = [0x1234 + 0x2000 * c + low for c in range(channels)]
            if channels in (2, 4):
                words[-1] = low
            struct.pack_into(f">{channels}H", data, middle + low * stride, *words)
        frames.append(bytes(data))
    return b"".join(frames)


def packed(native, channels, layout):
    order = "<" if layout.endswith("le") else ">"
    pack = struct.Struct(f"{order}{channels}H")
    result = bytearray()
    for words in struct.iter_unpack(f">{channels}H", native):
        if layout.startswith("bgr"):
            words = words[2::-1] + words[3:]
        result.extend(pack.pack(*words))
    return bytes(result)


def changed_frames(codec, kind, channels, native):
    """Replace only frame two, retaining the valid first and third frames."""
    first, second, third = wire(codec, kind, W, H, native)
    size = W * H * channels * 2
    header = second[:-size].replace(b"65535", b"255")
    yield "depth", first + header + second[-size::2] + third
    if codec == "pam":
        other = 2 if channels == 1 else channels - 1
        other_kind = FAMILIES[other - 1][3]
        replacement = wire(codec, other_kind, W, H, rasters(other))[1]
        yield "channels", first + replacement + third


def verify(binary, folder):
    count = 0
    for channels, (layouts, _, native, kind, codecs) in enumerate(FAMILIES, 1):
        raster = rasters(channels)
        raw = {name: packed(raster, channels, name) for name in layouts}
        assert raw[native] == raster
        for codec in codecs:
            expected = b"".join(wire(codec, kind, W, H, raster))
            for src, data in raw.items():
                stream = success(binary, *front(src, f"{W}x{H}"), "pipe:0",
                                 "-c:v", codec, *PIPE, "pipe:1", data=data)
                assert stream == expected, (src, codec, "wire")
                # One independent decode per codec and channel count, since
                # every source permutation must produce the same wire bytes.
                if src == native:
                    assert decode(stream, codec, native) == data, (src, codec, "FFmpeg")
                for dst, want in raw.items():
                    # Exercise native defaults and explicit reader conversions.
                    layout = [] if dst == native else ["-pix_fmt", dst]
                    decoder = [] if src == dst else ["-c:v", codec]
                    got = success(binary, *PIPE, *decoder, "-i", "pipe:0",
                                  *layout, *RAW, "pipe:1", data=stream)
                    assert got == (data if src == dst else want), (src, codec, dst)
                    count += 1
            for change, broken in changed_frames(codec, kind, channels, raster):
                target = folder / f"{native}-{codec}-{change}.bin"
                result = run(binary, *PIPE, "-i", "-", *RAW, target, data=broken)
                assert result.returncode == 1 and result.stderr and not target.exists(), (target, result)
    print(f"{count} wide PNM round trips, FFmpeg decodes and frame-two refusals passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        verify(Path(sys.argv[1]).resolve(), Path(directory))
