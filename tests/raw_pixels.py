"""Raw pictures and image pipes, compared to the local FFmpeg oracle."""
import math
import os
import platform
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

bmpeg = str(Path(sys.argv[1]).resolve())
formats = "rgb24 bgr24 rgba bgra gray yuv420p yuv422p yuv444p nv12 nv21".split()
cases = 0


def run(*args, data=None, bad=False):
    p = subprocess.run(args, input=data, capture_output=True, timeout=45)
    assert bool(p.returncode) == bad, (args, p.returncode, p.stderr)
    if bad:
        assert p.stderr and not p.stdout, args
    return p.stdout


def ff(*args, **kw):
    return run("ffmpeg", "-v", "error", *args, **kw)


def check(ok, label):
    global cases
    assert ok, label
    cases += 1


def compare(got, want, label, limit=0):
    assert len(got) == len(want) > 0, (label, len(got), len(want))
    diff = max(abs(a - b) for a, b in zip(got, want))
    check(diff <= limit, (label, diff, limit))


def scaled_output(src, raw):
    size = [*src, "-s", "48x32", *raw, "-"]
    scaled = [*src, "-vf", "scale=48:32", *raw, "-"]
    accurate = [*src, "-vf", "scale=48:32:flags=bicubic+accurate_rnd", *raw, "-"]
    got, want = run(bmpeg, *size), ff(*size)
    compare(got, run(bmpeg, *scaled), "bmpeg -s versus scale")
    compare(want, ff(*scaled), "FFmpeg -s versus scale")
    compare(run(bmpeg, *accurate), ff(*accurate), "accurate bicubic rounding")
    compare_scale(got, want, size, 59)


def compare_scale(got, want, label, floor):
    if platform.machine() in ("x86_64", "AMD64"):
        compare(got, want, label)
    else:
        # The FFmpeg C scaler rounds differently from x86. Use the film and plain
        # bicubic bounds from filters.py in addition to the exact checks above.
        compare(got, want, label, 1)
        mse = sum((a - b) ** 2 for a, b in zip(got, want)) / len(got)
        psnr = 10 * math.log10(255 ** 2 / mse) if mse else math.inf
        print(f"{label} C scaler PSNR {psnr:.2f} dB")
        check(psnr >= floor, (label, psnr))


def outputs():
    ff("-f", "lavfi", "-i", "testsrc2=size=96x64:rate=10:duration=1",
       "-c:v", "libx264", "-pix_fmt", "yuv420p", "film.mp4")
    src = ["-i", "film.mp4"]
    raw = ["-f", "rawvideo"]
    plain = ff(*src, *raw, "-")
    run(bmpeg, *src, "plain.yuv")
    compare(Path("plain.yuv").read_bytes(), plain, "unscaled")
    run(bmpeg, *src, "plain.yuv", bad=True)
    run(bmpeg, "-y", *src, "-frames:v", "1", "plain.yuv")
    compare(Path("plain.yuv").read_bytes(), plain[:96*64*3//2], "replace")
    for name in formats:
        args = [*src, "-an", "-c:v", "rawvideo", *raw, "-pix_fmt", name]
        want = ff(*args, "-")
        limit = 0 if name in ("yuv420p", "nv12", "nv21") else 4
        compare(run(bmpeg, *args, "pipe:1"), want, name, limit)
        run(bmpeg, *args, name + ".bin")
        compare(Path(name + ".bin").read_bytes(), want, name, limit)
    run(bmpeg, *src, "-pix_fmt", "rgb24", "inferred.rgb")
    compare(Path("inferred.rgb").read_bytes(), Path("rgb24.bin").read_bytes(), "rgb suffix")
    scaled_output(src, raw)
    for opts in (["-vf", "format=gray"], ["-vf", "hflip,format=bgr24"],
                 ["-ss", "0.2", "-t", "0.4", "-vf", "vflip"],
                 ["-frames:v", "3", "-pix_fmt", "nv12"]):
        args = [*src, *opts, *raw, "-"]
        compare(run(bmpeg, *args), ff(*args), opts, 4 if "format=" in str(opts) else 0)
    for rate in ("5", "12", "15", "20", "25"):
        args = [*src, "-r", rate, *raw, "-"]
        compare(run(bmpeg, *args), ff(*args), "rate " + rate)
    run(bmpeg, *src, "-pix_fmt", "unknown", *raw, "-", bad=True)


def count(path, frames, rate, audio=False):
    import json
    info = json.loads(run("ffprobe", "-v", "error", "-count_frames", "-show_streams",
                          "-of", "json", path))["streams"]
    video = next(x for x in info if x["codec_type"] == "video")
    check(int(video["nb_read_frames"]) == frames and video["r_frame_rate"] == rate
          and any(x["codec_type"] == "audio" for x in info) == audio, (path, info))


def inputs():
    raw = ["-f", "rawvideo"]
    for name in formats:
        path = name + ".bin"
        data = Path(path).read_bytes()
        if name.endswith("a"):
            data = bytearray(data)
            data[3::4] = bytes(i % 256 for i in range(len(data)//4))
            Path(path).write_bytes(data)
        args = [*raw, "-pixel_format", name, "-video_size", "96x64", "-framerate", "10"]
        compare(run(bmpeg, *args, "-c:v", "rawvideo", "-i", "pipe:0", *raw, "-", data=data),
                data, name + " stdin")
        compare(run(bmpeg, *args, "-i", path, "-pix_fmt", name, *raw, "-"), data, name + " file")
        run(bmpeg, *args, "-i", path, "-vf", "hflip", name + ".mp4")
        count(name + ".mp4", 10, "10/1")
    src = [*raw, "-s", "96x64", "-pix_fmt", "rgb24", "-vcodec", "rawvideo"]
    run(bmpeg, *src, "-i", "rgb24.bin", "default.mkv")
    count("default.mkv", 10, "25/1")
    run(bmpeg, *src, "-r", "10", "-i", "rgb24.bin", "-frames:v", "1", "one.png")
    compare(ff("-i", "one.png", *raw, "-"), Path("rgb24.bin").read_bytes()[:96*64*3], "packed picture")
    ff("-f", "lavfi", "-i", "sine=d=0.5", "short.wav")
    run(bmpeg, *src, "-r", "10", "-i", "rgb24.bin", "-i", "short.wav", "-shortest", "short.mp4")
    count("short.mp4", 5, "10/1", True)
    data = Path("yuv420p.bin").read_bytes()
    for partial in (data[:17], data[:96*64*3//2+17], data[:-1], b""):
        args = [*raw, "-s", "96x64", "-i", "-", *raw, "-"]
        ref = subprocess.run(["ffmpeg", "-v", "error", *args], input=partial, capture_output=True)
        got = subprocess.run([bmpeg, *args], input=partial, capture_output=True)
        check((got.returncode, got.stdout, bool(got.stderr)) ==
              (ref.returncode, ref.stdout, bool(ref.stderr)), ("partial", len(partial), got.stderr))
    run(bmpeg, *raw, "-s", "96x64", "-i", "-", "from.y4m", data=data)
    compare(ff("-i", "from.y4m", *raw, "-"), data, "Y4M")
    for opts in ([], ["-s", "1.5x20"], ["-s", "96x64", "-pix_fmt", "nonsense"]):
        run(bmpeg, *raw, *opts, "-i", "-", *raw, "-", data=data, bad=True)


def ten_bit():
    ten, eight = "yuv420p10le", "yuv420p"
    raw = ["-f", "rawvideo"]
    for w, h in [(96, 64), (17, 13), (3, 3)]:
        # Two independently rounded chroma planes. An odd stride cycles through
        # all 1024 codes including all four low-bit patterns and clipping at 255.
        samples = w * h + 2 * ((w + 1) // 2) * ((h + 1) // 2)
        codes = [(i * 197 + 11) % 1024 for i in range(3 * samples)]
        words = struct.pack(f"<{len(codes)}H", *codes)
        narrow = bytes(v % 256 for v in codes)
        for src, dst, data in [(ten, ten, words), (eight, ten, narrow), (ten, eight, words)]:
            front = [*raw, "-video_size", f"{w}x{h}", "-pixel_format", src, "-i"]
            back = ["-pix_fmt", dst, *raw]
            label = (w, h, src, dst)
            ref = ff(*front, "-", *back, "-", data=data)
            if src == dst:
                compare(ref, words, ("oracle passthrough", label))
                compare(run(bmpeg, *front, "pipe:0", *raw, "pipe:1", data=data), words, ("implicit", label))
            compare(run(bmpeg, *front, "-", *back, "-", data=data), ref, ("pipe", label))
            Path("ten.in").write_bytes(data)
            run(bmpeg, "-y", *front, "ten.in", *back, "ten.out")
            compare(Path("ten.out").read_bytes(), ref, ("file", label))
            size = samples * (2 if dst == ten else 1)
            compare(run(bmpeg, *front, "-", "-frames:v", "1", *back, "-", data=data),
                    ref[:size], ("one frame", label))
        args = [*raw, "-s", f"{w}x{h}", "-pix_fmt", ten, "-i", "-", *raw, "-"]
        for partial in (b"", words[:1], words[:2*samples-1], words[:2*samples+1], words[:-1]):
            oracle = subprocess.run(["ffmpeg", "-v", "error", *args], input=partial, capture_output=True, timeout=45)
            got = subprocess.run([bmpeg, *args], input=partial, capture_output=True, timeout=45)
            check((got.returncode, got.stdout, bool(got.stderr)) ==
                  (oracle.returncode, oracle.stdout, bool(oracle.stderr)), ("short ten", w, len(partial), got.stderr))
    for size in ["0x2", "4097x2", "2x4097", "18446744073709551616x2"]:
        run(bmpeg, *raw, "-pix_fmt", ten, "-s", size, "-i", "-", *raw, "-", data=words, bad=True)
    for opts in (["-vf", "hflip"], ["-pix_fmt", "rgb24"]):
        run(bmpeg, *raw, "-pix_fmt", ten, "-s", "3x3", "-i", "-", *opts, *raw, "-", data=words, bad=True)
    run(bmpeg, *raw, "-pix_fmt", ten, "-s", "3x3", "-i", "-", *raw, "short-ten.yuv", data=words[:33], bad=True)
    check(not Path("short-ten.yuv").exists(), "truncated first ten-bit frame left an output")


def p010_fixture(w, h):
    # Distinct U and V patterns expose a swapped pair even when the plane size
    # is a multiple of 1024. Exercise both low bits of every ten-bit code.
    planar, packed = bytearray(), bytearray()
    n = ((w + 1) // 2) * ((h + 1) // 2)
    for frame in range(3):
        y = [(i * 197 + frame * 31) % 1024 for i in range(w * h)]
        u = [(i * 73 + frame + 1) % 1024 for i in range(n)]
        v = [1023 - x for x in u]
        uv = [x for pair in zip(u, v) for x in pair]
        planar.extend(struct.pack(f"<{len(y)+2*n}H", *y, *u, *v))
        packed.extend(struct.pack(f"<{len(y)+2*n}H", *(x << 6 for x in y + uv)))
    return bytes(planar), bytes(packed)


def raw_reference(w, h, src, dst, data):
    return ff("-f", "rawvideo", "-video_size", f"{w}x{h}", "-pixel_format", src, "-i", "-",
              "-pix_fmt", dst, "-f", "rawvideo", "-", data=data)


def nv_fixture(w, h):
    streams = {name: bytearray() for name in ("yuv420p", "nv12", "nv21")}
    count = ((w + 1) // 2) * ((h + 1) // 2)
    for frame in range(3):
        y = bytes((i * 19 + frame) % 256 for i in range(w * h))
        u = bytes((i * 37 + frame + 1) % 256 for i in range(count))
        v = bytes(255 - x for x in u)
        streams["yuv420p"].extend(y + u + v)
        for name, first, second in [("nv12", u, v), ("nv21", v, u)]:
            streams[name].extend(y + bytes(x for pair in zip(first, second) for x in pair))
    return streams


def nv_camera():
    raw = ["-f", "rawvideo"]
    for w, h in [(96, 64), (17, 12), (16, 13), (17, 13), (3, 3), (3, 2), (2, 3)]:
        streams = nv_fixture(w, h)
        frame = len(streams["nv21"]) // 3
        for src, data in streams.items():
            front = [*raw, "-s", f"{w}x{h}", "-pix_fmt", src, "-i"]
            Path("camera.in").write_bytes(data)
            for dst, expected in streams.items():
                label = (w, h, src, dst)
                back = ["-pix_fmt", dst, *raw]
                ref = raw_reference(w, h, src, dst, data)
                compare(ref, expected, ("NV oracle", label))
                compare(run(bmpeg, *front, "pipe:0", *back, "pipe:1", data=data), ref, ("NV pipes", label))
                run(bmpeg, "-y", *front, "camera.in", *back, "camera.out")
                compare(Path("camera.out").read_bytes(), ref, ("NV file", label))
                compare(run(bmpeg, *front, "-", "-frames:v", "1", *back, "-", data=data),
                        ref[:frame], ("NV first frame", label))
        args = [*raw, "-video_size", f"{w}x{h}", "-pixel_format", "nv21", "-i", "-", *raw, "-"]
        data = streams["nv21"]
        compare(run(bmpeg, *args, data=data), data, "implicit NV21 layout")
        for length in (0, 1, frame - 1, frame + 1, len(data) - 1):
            partial = data[:length]
            ref = subprocess.run(["ffmpeg", "-v", "error", *args], input=partial, capture_output=True, timeout=45)
            got = subprocess.run([bmpeg, *args], input=partial, capture_output=True, timeout=45)
            check((got.returncode, got.stdout, bool(got.stderr)) ==
                  (ref.returncode, ref.stdout, bool(ref.stderr)), ("short NV21", w, h, length, got.stderr))
    Path("short.nv21").write_bytes(data[:frame-1])
    run(bmpeg, *raw, "-s", "3x3", "-pix_fmt", "nv21", "-i", "short.nv21", "-pix_fmt", "nv12",
        *raw, "short.nv12", bad=True)
    check(not Path("short.nv12").exists(), "truncated NV21 left a file")


def check_p010_loss(w, h, planar, expected, ref):
    # FFmpeg 9.1 zeroes the last U and V word of every chroma row when
    # packing 17x12, 17x13, 3x3 and 3x2. Odd height alone is unaffected.
    # Check the entire direct output, including the exact lost words. A
    # corrected FFmpeg instead takes the ordinary equality branch below.
    assert w % 2 == 1
    frame = len(expected) // 3
    stride = 4 * ((w + 1) // 2)
    lost = bytearray(expected)
    for start in range(0, len(expected), frame):
        for end in range(start + 2*w*h + stride, start + frame + 1, stride):
            lost[end-4:end] = bytes(4)
    compare(ref, lost, ("FFmpeg 9.1 P010 right edge", w, h))
    decoded = raw_reference(w, h, "p010le", "yuv420p10le", ref)
    check(decoded != planar, ("expected FFmpeg chroma loss", w, h))
    print(f"FFmpeg P010 packing loses the last UV pair at {w}x{h}. bmpeg preserves it.")


def p010():
    ten, semi = "yuv420p10le", "p010le"
    raw = ["-f", "rawvideo"]
    for w, h in [(96, 64), (17, 12), (16, 13), (17, 13), (3, 3), (3, 2), (2, 3)]:
        planar, packed = p010_fixture(w, h)
        frame = len(packed) // 3
        for src, dst, data, expected in [(semi, semi, packed, packed), (ten, semi, planar, packed),
                                          (semi, ten, packed, planar)]:
            label = (w, h, src, dst)
            front = [*raw, "-video_size", f"{w}x{h}", "-pixel_format", src, "-i"]
            back = ["-pix_fmt", dst, *raw]
            ref = raw_reference(w, h, src, dst, data)
            got = run(bmpeg, *front, "pipe:0", *back, "pipe:1", data=data)
            compare(got, expected, ("P010 samples", label))
            if dst == semi and src == ten:
                reverse = [*raw, "-s", f"{w}x{h}", "-pix_fmt", semi, "-i", "-", "-pix_fmt", ten, *raw, "-"]
                compare(run(bmpeg, *reverse, data=got), planar, ("P010 round trip", label))
                compare(ff(*reverse, data=got), planar, ("P010 FFmpeg unpack", label))
            if dst == semi and src == ten and ref != expected:
                check_p010_loss(w, h, planar, expected, ref)
            else:
                compare(got, ref, ("P010 direct FFmpeg", label))
            Path("p010.in").write_bytes(data)
            run(bmpeg, "-y", *front, "p010.in", *back, "p010.out")
            compare(Path("p010.out").read_bytes(), expected, ("file", label))
            compare(run(bmpeg, *front, "-", "-frames:v", "1", *back, "-", data=data),
                    expected[:frame], ("first P010 frame", label))
        args = [*raw, "-s", f"{w}x{h}", "-pix_fmt", semi, "-i", "-", *raw, "-"]
        padded = bytearray(packed)
        padded[::2] = bytes(x | 63 for x in padded[::2])
        compare(run(bmpeg, *args, data=padded), padded, "implicit P010 preserves padding")
        for partial in (b"", packed[:1], packed[:frame-1], packed[:frame+1], packed[:-1]):
            ref = subprocess.run(["ffmpeg", "-v", "error", *args], input=partial, capture_output=True, timeout=45)
            got = subprocess.run([bmpeg, *args], input=partial, capture_output=True, timeout=45)
            check((got.returncode, got.stdout, bool(got.stderr)) ==
                  (ref.returncode, ref.stdout, bool(ref.stderr)), ("short P010", label, len(partial), got.stderr))
    for src, opts in [(semi, ["-vf", "hflip"]), (semi, ["-pix_fmt", "nv21"]),
                      ("nv21", ["-pix_fmt", semi]), (ten, ["-vf", "vflip", "-pix_fmt", semi]),
                      ("nv12", ["-vf", "hflip", "-pix_fmt", semi]), (semi, ["-vf", "hflip", "-pix_fmt", "yuv420p"])]:
        run(bmpeg, *raw, "-pix_fmt", src, "-s", "3x3", "-i", "-", *opts, *raw, "-", data=packed, bad=True)


def p010_references(w, h, planar):
    # Use the independent planar ten-bit stream. FFmpeg's planar-to-planar
    # path restarts the same 2x2 rounding pattern on every plane. Its P010
    # reader instead offsets planar V by one column, and uses byte positions
    # in NV12. Verify all three layouts with integer arithmetic, no tolerance.
    cw, ch = (w + 1) // 2, (h + 1) // 2
    y, c = w*h, cw*ch
    size = y + 2*c
    base = bytearray(len(planar)//2)
    split = bytearray(len(base))
    nv = bytearray(len(base))
    tail = bytearray(len(base))
    for i, (code,) in enumerate(struct.iter_unpack("<H", planar)):
        start, pos = divmod(i, size)
        start *= size
        if pos < y:
            row, x = divmod(pos, w)
            channel, column, stride, j = 0, x, w, i
        else:
            channel, offset = divmod(pos-y, c)
            row, x = divmod(offset, cw)
            column, stride = 2*x + channel, 2*cw
            j = start + y + 2*offset + channel
        bias = ((1, 2), (3, 0))[row % 2]
        base[i] = min(255, (code + bias[x % 2]) // 4)
        split[i] = min(255, (code + bias[(x + channel) % 2]) // 4)
        nv[j] = min(255, (code + bias[column % 2]) // 4)
        # FFmpeg 9.1's NV12 scalar tail maps code 400 to 231 instead of
        # 100. This exact mapping was measured for all 1024 clean codes.
        # Never accept this loss in bmpeg, even on frames narrower than 8.
        tail[j] = ((16*code - code//16) & 255) if column >= stride - stride%8 else nv[j]
    compare(raw_reference(w, h, "yuv420p10le", "yuv420p", planar), base, ("planar dither", w, h))
    return {"nv12": nv, "yuv420p": split}, tail


def check_camera_reference(w, h, dst, packed, expected, tail):
    ref = raw_reference(w, h, "p010le", dst, packed)
    if dst == "nv12" and w % 8 and ref != expected:
        compare(ref, tail, ("FFmpeg 9.1 NV12 partial group", w, h))
    else:
        compare(ref, expected, ("direct P010 reduction", w, h, dst))


def camera_p010():
    raw = ["-f", "rawvideo"]
    for w, h in [(640, 360), (641, 361), (96, 64), (7, 8), (17, 12), (16, 13), (17, 13), (3, 3), (3, 2), (2, 3)]:
        streams = nv_fixture(w, h)
        planar, packed = p010_fixture(w, h)
        expanded = bytearray(len(packed))
        expanded[1::2] = streams["nv12"]
        references, tail = p010_references(w, h, planar)
        for eight in ("nv12", "yuv420p"):
            reduced = references[eight]
            check_camera_reference(w, h, eight, packed, reduced, tail)
            for src, dst, data, expected in [(eight, "p010le", streams[eight], expanded),
                                              ("p010le", eight, packed, reduced)]:
                label = (w, h, src, dst)
                front = [*raw, "-video_size", f"{w}x{h}", "-pixel_format", src, "-i"]
                back = ["-pix_fmt", dst, *raw]
                got = run(bmpeg, *front, "pipe:0", *back, "pipe:1", data=data)
                compare(got, expected, ("camera samples", label))
                if dst == "p010le":
                    ref = raw_reference(w, h, src, dst, data)
                    if src == "yuv420p" and ref != expected:
                        # Accept only the verified pattern of an entire zero UV
                        # pair at each odd right edge. Never pad the reference.
                        codes = struct.pack(f"<{len(data)}H", *(x << 2 for x in streams["yuv420p"]))
                        check_p010_loss(w, h, codes, expected, ref)
                    else:
                        compare(got, ref, ("camera direct FFmpeg", label))
                Path("camera.in").write_bytes(data)
                run(bmpeg, "-y", *front, "camera.in", *back, "camera.out")
                compare(Path("camera.out").read_bytes(), expected, ("camera file", label))
                size = len(expected) // 3
                compare(run(bmpeg, *front, "-", "-frames:v", "1", *back, "-", data=data),
                        expected[:size], ("camera frame", label))
                if dst == "p010le":
                    compare(run(bmpeg, *raw, "-s", f"{w}x{h}", "-pix_fmt", dst, "-i", "-",
                                "-pix_fmt", src, *raw, "-", data=got), data, ("camera round trip", label))
                else:
                    dirty = bytearray(data)
                    dirty[::2] = bytes(x | 63 for x in dirty[::2])
                    compare(run(bmpeg, *front, "-", *back, "-", data=dirty), expected, ("padding", label))
                for length in (len(data) // 3 - 1, len(data) - 1):
                    part = subprocess.run([bmpeg, *front, "-", *back, "-"], input=data[:length],
                                          capture_output=True, timeout=45)
                    complete = length // (len(data) // 3)
                    check(part.returncode == (0 if complete else 69) and part.stderr and
                          part.stdout == expected[:complete*size], ("short camera frame", label, length))


def image_outputs():
    for codec in ("mjpeg", "png", "bmp"):
        args = ["-i", "film.mp4", "-frames:v", "3", "-c:v", codec, "-f", "image2pipe"]
        data = run(bmpeg, *args, "pipe:1")
        run(bmpeg, *args, codec + ".stream")
        compare(data, Path(codec + ".stream").read_bytes(), codec + " stream")
        decoded = ff("-f", "image2pipe", "-c:v", codec, "-i", "-", "-pix_fmt", "rgb24",
                     "-f", "rawvideo", "-", data=data)
        check(len(decoded) == 3 * 96 * 64 * 3, codec)
        if codec != "mjpeg":
            compare(decoded, Path("rgb24.bin").read_bytes()[:len(decoded)], codec + " samples")
    one = run(bmpeg, "-i", "film.mp4", "-frames:v", "1", "-f", "image2", "-c:v", "mjpeg", "pipe:1")
    check(one.startswith(b"\xff\xd8") and one.endswith(b"\xff\xd9")
          and Path("mjpeg.stream").read_bytes().startswith(one), "one JPEG")


def image_inputs():
    for codec in ("mjpeg", "png"):
        data = ff("-i", "film.mp4", "-frames:v", "4", "-c:v", codec, "-f", "image2pipe", "-")
        for flag, decoder in (("-r", []), ("-framerate", ["-c:v", codec])):
            path = codec + flag + ".mp4"
            run(bmpeg, "-f", "image2pipe", *decoder, flag, "10", "-i", "pipe:0", path, data=data)
            count(path, 4, "10/1")
        run(bmpeg, "-f", "image2pipe", "-i", "-", "bad.mp4", data=data[:-5], bad=True)


def graph():
    args = ["-i", "film.mp4", "-filter_complex", "[0:v]scale=32:24[v]", "-map", "[v]"]
    run(bmpeg, *args, "out-%03d.png")
    check(len(list(Path(".").glob("out-*.png"))) == 10, "numbered pictures")
    run(bmpeg, *args, "out-%03d.png", bad=True)
    got = ff("-i", "out-%03d.png", "-f", "rawvideo", "-")
    raw = ["-pix_fmt", "yuv420p", "-f", "rawvideo", "-"]
    want = ff(*args, *raw)
    if platform.machine() not in ("x86_64", "AMD64"):
        # Check scaling before RGB conversion amplifies a one-level chroma difference.
        # Give FFmpeg the same YUV planes as the PNG writer for the RGB check.
        planes = run(bmpeg, *args, *raw)
        compare_scale(planes, want, "graph scale", 58)
        accurate = [*args[:3], "[0:v]scale=32:24:flags=bicubic+accurate_rnd[v]", *args[4:]]
        compare(run(bmpeg, *accurate, *raw), ff(*accurate, *raw), "accurate graph rounding")
        want = planes
    rgb = ff("-f", "rawvideo", "-s", "32x24", "-pix_fmt", "yuv420p", "-i", "-",
             "-pix_fmt", "rgb24", "-f", "rawvideo", "-", data=want)
    compare(got, rgb, "graph order and samples", 4)


def wide():
    for name in ("yuv422p", "yuv444p"):
        path = name + ".y4m"
        run(bmpeg, "-i", "film.mp4", "-pix_fmt", name, path)
        compare(ff("-i", path, "-f", "rawvideo", "-"), Path(name + ".bin").read_bytes(), name)


with tempfile.TemporaryDirectory() as folder:
    os.chdir(folder)
    outputs()
    inputs()
    ten_bit()
    p010()
    nv_camera()
    camera_p010()
    image_outputs()
    image_inputs()
    graph()
    wide()
print(f"{cases} cases passed")
