"""Concatenated binary PAM pictures. Run with python3 -B tests/raw_pam.py /path/to/bmpeg."""
from pathlib import Path
import struct
import subprocess
import sys
import tempfile


PIPE = ["-f", "image2pipe"]
PAM = ["-c:v", "pam"]
RAW = ["-f", "rawvideo"]
FF = ["ffmpeg", "-v", "error"]
cases = 0


def run(*args, data=None, bad=False):
    result = subprocess.run(args, input=data, capture_output=True, timeout=45)
    if bad:
        assert result.returncode == 1 and result.stderr and not result.stdout, (args, result.returncode, result.stderr)
    else:
        assert result.returncode == 0, (args, result.returncode, result.stderr)
    return result.stdout


def compare(got, want, label):
    global cases
    assert got == want and want, (label, len(got), len(want))
    cases += 1


def pictures(w, h, layout):
    step = {"gray": 1, "rgb24": 3, "rgba": 4}[layout]
    frames = []
    for i in range(3):
        data = bytearray((x*73 + i*19 + x//step) % 256 for x in range(w*h*step))
        if step == 4:
            # Exercise both transparent and opaque pixels with nonzero RGB.
            data[3::4] = bytes((x*17+i) % 256 for x in range(w*h))
        marker = b"#\nENDHDR\nP7\n"
        data[:len(marker)] = marker
        frames.append(data)
    return b"".join(frames)


def verify(binary, folder, w, h, layout):
    samples = pictures(w, h, layout)
    label = (w, h, layout)
    raw_input = [*RAW, "-pixel_format", layout, "-video_size", f"{w}x{h}", "-i", "-"]
    raw_output = ["-pix_fmt", layout, *RAW, "-"]
    decode = [*PIPE, *PAM, "-i", "-"]
    reference = run(*FF, *raw_input, *PAM, *PIPE, "-", data=samples)
    compare(run(*FF, *decode, *raw_output, data=reference), samples, ("FFmpeg source", label))
    source = folder / "pictures.bin"
    source.write_bytes(reference)
    for codec in ([], PAM):
        front = [*PIPE, *codec, "-i"]
        compare(run(binary, *front, "pipe:0", *raw_output, data=reference), samples, ("stdin", label, codec))
        compare(run(binary, *front, source, *RAW, "-"), samples, ("native", label, codec))
        compare(run(binary, *front, "-", "-frames:v", "1", *raw_output, data=reference),
                samples[:len(samples)//3], ("first", label, codec))
    for args, data in [(raw_input, samples), (decode, reference)]:
        encoded = run(binary, *args, *PAM, *PIPE, "pipe:1", data=data)
        compare(run(*FF, *decode, *raw_output, data=encoded), samples, ("encoded", label, args))
    output = folder / "stream.bin"
    run(binary, "-y", *PIPE, "-i", source, *PAM, *PIPE, output)
    compare(run(*FF, *decode, *raw_output, data=output.read_bytes()), samples, ("file", label))
    if layout == "rgba":
        for fmt in ("rgb24", "bgra"):
            args = [*decode, "-pix_fmt", fmt, *RAW, "-"]
            compare(run(binary, *args, data=reference), run(*FF, *args, data=reference), ("channels", label, fmt))


def alpha_fixture(w, h, native):
    # Build P7 directly so neither encoder can define the expected channel
    # order. Unequal high and low bytes expose endian swaps and 8-bit detours.
    depth, maximum, kind = {
        "ya8": (2, 255, "GRAYSCALE_ALPHA"),
        "rgba64be": (4, 65535, "RGB_ALPHA"),
    }[native]
    header = (f"P7\nWIDTH {w}\nHEIGHT {h}\nDEPTH {depth}\nMAXVAL {maximum}\n"
              f"TUPLTYPE {kind}\nENDHDR\n").encode()
    frames = []
    for frame in range(3):
        raster = bytearray()
        for i in range(w*h):
            j = frame*w*h + i
            if native == "ya8":
                raster.extend(((j*37+11) % 256, (j*71+19) % 256))
            else:
                alpha = (0, 1, 0x1234, 0x807f, 0xfffe, 0xffff)[j % 6]
                raster.extend(struct.pack(">4H", (j*257+0x1234) % 65536,
                                          (j*997+0x5678) % 65536, (j*73+0x9abc) % 65536, alpha))
        frames.append(raster)
    return b"".join(header + frame for frame in frames), b"".join(frames)


def verify_alpha(binary, folder, native):
    stream, samples = alpha_fixture(17, 13, native)
    source = folder / f"{native}.bin"
    source.write_bytes(stream)
    decode = [*PIPE, *PAM, "-i", "-"]
    raw = ["-pix_fmt", native, *RAW, "-"]
    compare(run(*FF, *decode, *raw, data=stream), samples, ("native fixture", native))
    for codec, path, data in [([], source, None), (PAM, "pipe:0", stream)]:
        front = [*PIPE, *codec, "-i", path]
        compare(run(binary, *front, *RAW, "-", data=data), samples, ("native input", native, codec))
        encoded = run(binary, *front, *PAM, *PIPE, "pipe:1", data=data)
        compare(run(*FF, *decode, *raw, data=encoded), samples, ("native round trip", native, codec))
    for fmt in ("gray", "rgba", "bgra"):
        output = ["-pix_fmt", fmt, *RAW, "-"]
        expected = run(*FF, *decode, *output, data=stream)
        if native == "ya8":
            # Gray expands equally to R, G and B. Alpha must stay unassociated.
            expanded = b"".join(bytes((y, y, y, a)) for y, a in zip(samples[::2], samples[1::2]))
            compare(expected, samples[::2] if fmt == "gray" else expanded, ("gray alpha oracle", fmt))
        compare(run(binary, *decode, *output, data=stream), expected, ("explicit layout", native, fmt))

    destination = folder / f"protected-{native}.pam"
    sentinel = b"existing destination\x00\xff"
    destination.write_bytes(sentinel)
    run(binary, "-n", *decode, *PAM, *PIPE, destination, data=stream, bad=True)
    compare(destination.read_bytes(), sentinel, ("refused overwrite", native))


def boundaries(binary, folder):
    header = b"P7\n# ENDHDR\nWIDTH 2\nHEIGHT 1\nDEPTH 4\nMAXVAL 255\nTUPLTYPE RGB_ALPHA\nENDHDR\n"
    body = b"\n#P7\x00\x80\xfe\xff"
    frame = header + body
    args = [*PIPE, *PAM, "-i", "-", "-pix_fmt", "rgba", *RAW]
    crlf = header.replace(b"\n", b"\r\n") + body
    compare(run(binary, *args, "-", data=crlf + frame), body*2, "CRLF and LF")
    # A regular file gives the reader a 64 KiB first read. Place the second
    # header across its boundary. The first raster is exactly 8 bytes.
    first = header.replace(b"# ENDHDR", b"#" + b"x"*(65536-5-len(frame)+7)) + body
    assert len(first) == 65536-5
    split = folder / "split.bin"
    split.write_bytes(first + frame)
    compare(run(binary, *PIPE, "-i", split, "-pix_fmt", "rgba", *RAW, "-"), body*2, "split header")
    wide = header.replace(b"255", b"65535") + body*2
    compare(run(binary, *PIPE, "-i", "-", *RAW, "-", data=wide*2), body*4, "native RGBA16")
    out = folder / "bad.raw"
    for bad in (b"", b"P7\n", header[:-1], frame[:-1], frame + frame[:-1], frame + b"P7",
                frame + wide, frame + frame.replace(b"DEPTH 4", b"DEPTH 3")[:-2],
                frame + frame.replace(b"WIDTH 2", b"WIDTH 1")[:-4],
                frame.replace(b"WIDTH 2", b"WIDTH 0"), frame.replace(b"DEPTH 4", b"DEPTH 5"),
                frame.replace(b"255", b"65536"), frame.replace(b"255", b"0"),
                frame.replace(b"WIDTH 2\nHEIGHT 1", b"WIDTH 65535\nHEIGHT 65535"),
                frame.replace(b"WIDTH 2", b"WIDTH " + b"9"*100), b"P7\n#" + b"x"*65536,
                b"P6\n1 1\n255\nabc"):
        run(binary, *args, out, data=bad, bad=True)
        assert not out.exists(), "failed PAM conversion left an output"
    run(binary, *PIPE, "-c:v", "ppm", "-i", "-", *RAW, "-", data=frame, bad=True)


if __name__ == "__main__":
    program = str(Path(sys.argv[1]).resolve())
    with tempfile.TemporaryDirectory() as root:
        folder = Path(root)
        for fmt in ("gray", "rgb24", "rgba"):
            for size in ((17, 13), (258, 257)):
                verify(program, folder, *size, fmt)
        for native in ("ya8", "rgba64be"):
            verify_alpha(program, folder, native)
        boundaries(program, folder)
    print(f"{cases} exact PAM comparisons and refusal checks passed")
