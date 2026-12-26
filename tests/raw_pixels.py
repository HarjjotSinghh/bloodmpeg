"""Raw pictures and image pipes, compared to the local FFmpeg oracle."""
import hashlib
import math
import os
import platform
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

from raw_yvyu import ffmpeg_422_expected, mismatch_422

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


def ten_film():
    # -qp 0 preserves the reduced 8-bit planes exactly. Use each input's
    # direct conversion, since FFmpeg phases V differently for P010.
    encode = ["-c:v", "libx264", "-qp", "0", "-pix_fmt", "yuv420p"]
    decode = ["-pix_fmt", "yuv420p", "-f", "rawvideo", "-"]
    for w, h, rate in [(18, 18, 25), (96, 64, 30)]:
        size = w*h*3//2
        for src, data in zip(("yuv420p10le", "p010le"), p010_fixture(w, h)):
            label = (src, w, h, rate)
            args = ["-f", "rawvideo", "-video_size", f"{w}x{h}", "-pixel_format", src,
                    "-framerate", str(rate), "-i"]
            expected = raw_reference(w, h, src, "yuv420p", data)
            check(len(expected) == 3*size, ("ten-bit reference", label))
            Path("ten-film.in").write_bytes(data)
            for source, frames in [("ten-film.in", 3), ("pipe:0", 2)]:
                limit = ["-frames:v", "2"] if frames == 2 else []
                path = "ten-film.mp4"
                run(bmpeg, "-y", *args, source, *limit, *encode, path,
                    data=data if source == "pipe:0" else None)
                count(path, frames, f"{rate}/1")
                info = run("ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                           "stream=codec_name,width,height,pix_fmt", "-of", "csv=p=0", path)
                check(info.strip() == f"h264,{w},{h},yuv420p".encode(), (label, info))
                compare(ff("-i", path, *decode), expected[:frames*size], ("ten-bit MP4", label, source))

            # A short first picture fails without publishing a file. A partial
            # final picture warns and leaves only complete decoded frames.
            short = f"short-{src}-{w}.mp4"
            for length in (1, 2*size-1, len(data)-1):
                result = subprocess.run([bmpeg, "-y", *args, "-", *encode, short],
                                        input=data[:length], capture_output=True, timeout=45)
                complete = length // (2*size)
                check(result.returncode == (0 if complete else 69) and result.stderr and not result.stdout,
                      ("short ten-bit MP4", label, length, result.stderr))
                if complete:
                    count(short, complete, f"{rate}/1")
                    compare(ff("-i", short, *decode), expected[:complete*size], ("short film planes", label))
                else:
                    check(not Path(short).exists(), ("partial film left output", label))

    for index, src in enumerate(("yuv420p10le", "p010le")):
        for w, h in [(17, 16), (16, 17), (16, 16)]:
            data = p010_fixture(w, h)[index]
            args = ["-f", "rawvideo", "-s", f"{w}x{h}", "-pix_fmt", src, "-i", "-"]
            if w % 2 or h % 2:
                run(bmpeg, *args, *encode, "odd-ten.mp4", data=data, bad=True)
            else:
                for opts in (["-vf", "hflip"], ["-pix_fmt", "yuv420p10le"], ["-pix_fmt", "nv12"]):
                    run(bmpeg, *args, "-c:v", "libx264", *opts, "bad-ten.mp4", data=data, bad=True)
                run(bmpeg, *args, "-c:v", "ffv1", "bad-ten.mkv", data=data, bad=True)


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


def capture_fixture(w, h, padding=None):
    # Build planes independently. Each chroma pair belongs to two horizontal
    # pixels on the same row, including the last odd pixel. Give unused luma
    # a recognizable value when checking that packed copies preserve it.
    streams = {name: bytearray() for name in ("yuyv422", "uyvy422", "yvyu422", "yuv422p")}
    pairs = (w+1)//2
    for frame in range(3):
        y = bytes((19*i + 23*frame + 1) % 256 for i in range(w*h))
        u = bytes((73*i + 31*frame + 2) % 256 for i in range(pairs*h))
        v = bytes(255-x for x in u)
        streams["yuv422p"].extend(y + u + v)
        for row in range(h):
            for col in range(pairs):
                i, j = row*w + 2*col, row*pairs + col
                second = y[i+1] if 2*col+1 < w else (y[i] if padding is None else padding)
                streams["yuyv422"].extend((y[i], u[j], second, v[j]))
                streams["uyvy422"].extend((u[j], y[i], v[j], second))
                streams["yvyu422"].extend((y[i], v[j], second, u[j]))
    return streams


def compare_422(got, want, label, w, h, layout):
    if got != want:
        label = (*label, mismatch_422(got, want, w, h, layout))
    compare(got, want, label)


def capture_422():
    raw = ["-f", "rawvideo"]
    for w, h in [(640, 360), (16, 13), (17, 13), (3, 2), (1, 1)]:
        streams = capture_fixture(w, h, padding=0xA5)
        repacked = capture_fixture(w, h) if w % 2 else streams
        for src, data in streams.items():
            front = [*raw, "-video_size", f"{w}x{h}", "-pixel_format", src, "-i"]
            Path("capture.in").write_bytes(data)
            compare_422(run(bmpeg, *front, "-", *raw, "-", data=data), data, ("implicit 422", w, h, src), w, h, src)
            for dst in streams:
                # Passthrough retains padding. Layout conversion duplicates
                # the last visible Y in the spare slot of every odd row.
                expected = data if src == dst else repacked[dst]
                label = (w, h, src, dst)
                back = ["-pix_fmt", dst, *raw]
                ref = raw_reference(w, h, src, dst, data)
                compare_422(ref, ffmpeg_422_expected(expected, w, src, dst), ("FFmpeg 422", label), w, h, dst)
                got = run(bmpeg, *front, "pipe:0", *back, "pipe:1", data=data)
                compare_422(got, expected, ("pipe 422", label), w, h, dst)
                run(bmpeg, "-y", *front, "capture.in", *back, "capture.out")
                compare_422(Path("capture.out").read_bytes(), expected, ("file 422", label), w, h, dst)
                size = h * (w + 2*((w+1)//2) if dst == "yuv422p" else 4*((w+1)//2))
                check(len(got) == 3*size, ("422 dimensions and count", label))
                compare_422(run(bmpeg, *front, "-", "-frames:v", "1", *back, "-", data=data),
                            expected[:size], ("422 first frame", label), w, h, dst)
            if src != "yuv422p":
                for length in (len(data)//3-1, len(data)-1):
                    args = [*front, "-", "-pix_fmt", src, *raw, "-"]
                    part = subprocess.run([bmpeg, *args], input=data[:length], capture_output=True, timeout=45)
                    oracle = subprocess.run(["ffmpeg", "-v", "error", *args], input=data[:length],
                                            capture_output=True, timeout=45)
                    detail = ("422 short", w, h, src, length)
                    if part.stdout != oracle.stdout:
                        detail += (mismatch_422(part.stdout, oracle.stdout, w, h, src),)
                    check((part.returncode, bool(part.stderr), part.stdout) ==
                          (oracle.returncode, bool(oracle.stderr), oracle.stdout), detail)
    for src in ("yuyv422", "uyvy422", "yvyu422"):
        args = [*raw, "-s", "16x16", "-pix_fmt", src, "-i", "-"]
        data = capture_fixture(16, 16)[src]
        for opts in (["-vf", "hflip"], ["-pix_fmt", "nv12"], ["-pix_fmt", "rgb24"]):
            run(bmpeg, *args, *opts, *raw, "-", data=data, bad=True)
        run(bmpeg, *args, "-vf", "hflip", "-c:v", "libx264", "capture.mp4", data=data, bad=True)
        run(bmpeg, *args, "-c:v", "ffv1", "capture.mkv", data=data, bad=True)
        for w, h in [(17, 16), (16, 17)]:
            odd = [*raw, "-s", f"{w}x{h}", "-pix_fmt", src, "-i", "-"]
            frame = capture_fixture(w, h)[src]
            run(bmpeg, *odd, "-pix_fmt", "yuv420p", *raw, "-", data=frame, bad=True)
            run(bmpeg, *odd, "-c:v", "libx264", "-qp", "0", "odd.mp4", data=frame, bad=True)
        run(bmpeg, "-i", "film.mp4", "-pix_fmt", src, *raw, "-", bad=True)


def capture_average(w, h, planar):
    # FFmpeg uses a two-row box filter for packed camera input, whereas
    # converting planar 422 directly to 420 uses a wider vertical kernel.
    out = bytearray()
    pixels = w*h
    stride = w//2
    for start in range(0, len(planar), 2*pixels):
        out.extend(planar[start:start+pixels])
        for plane in (start+pixels, start+pixels+pixels//2):
            for row in range(0, h, 2):
                first = plane + row*stride
                out.extend((a+b+1)//2 for a, b in zip(planar[first:first+stride],
                                                     planar[first+stride:first+w]))
    return out


# FFmpeg 9.1 x86-64 output for all three frames of each YVYU fixture.
# The Blood scaler implements this kernel on every CPU.
YVYU_420 = {
    (18, 18): "54c6cdc534611d411b631274c9a8786f098b173deee89c6a8461d0dd32064001",
    (96, 64): "dfac309b8eb2421bfdb6aa5bf2415f4a0a84869dcce753d04465cbf6b97fe30e",
    (640, 360): "7ab3393d3d2b8fdc4f8acfeb8115d812a89e88ccf02cadc8ae81808dff89f486",
}


def capture_video():
    raw = ["-pix_fmt", "yuv420p", "-f", "rawvideo"]
    for w, h, rate in [(18, 18, 25), (96, 64, 30), (640, 360, 30)]:
        streams = capture_fixture(w, h)
        averaged = capture_average(w, h, streams["yuv422p"])
        size = w*h*3//2
        for src in ("yuyv422", "uyvy422", "yvyu422"):
            data = streams[src]
            label = (src, w, h, rate)
            args = ["-f", "rawvideo", "-video_size", f"{w}x{h}", "-pixel_format", src,
                    "-framerate", str(rate), "-i"]
            expected = ff(*args, "-", *raw, "-", data=data)
            scalar = ff("-cpuflags", "0", *args, "-", *raw, "-", data=data)
            if src == "yvyu422":
                # Each FFmpeg scaler must treat YVYU exactly like its planar
                # equivalent. Scalar and SIMD bicubic kernels round differently.
                planar = raw_reference(w, h, "yuv422p", "yuv420p", streams["yuv422p"])
                compare(expected, planar, ("YVYU planar scaler", label))
                planar_args = ["-f", "rawvideo", "-s", f"{w}x{h}", "-pix_fmt", "yuv422p", "-i", "-"]
                plain = ff("-cpuflags", "0", *planar_args, *raw, "-", data=streams["yuv422p"])
                compare(scalar, plain, ("YVYU scalar planar scaler", label))
            else:
                compare(expected, averaged, ("422 row averages", label))
                compare(scalar, expected, ("422 scalar oracle", label))
            check(len(expected) == 3*size, ("camera frame count", label))
            frames420 = run(bmpeg, *args, "pipe:0", *raw, "pipe:1", data=data)
            if src == "yvyu422":
                check(hashlib.sha256(frames420).hexdigest() == YVYU_420[w, h], ("420 exact x86 scaler", label))
                compare(frames420, scalar, ("420 scalar rounding", label), 1)
                compare_scale(frames420, expected, ("420 native scaler", label), 60)
            else:
                compare(frames420, expected, ("420 pipe", label))
            Path("camera.422").write_bytes(data)
            run(bmpeg, "-y", *args, "camera.422", "-frames:v", "2", *raw, "camera.420")
            compare(Path("camera.420").read_bytes(), frames420[:2*size], ("420 file", label))
            for source, frames in [("pipe:0", 2), ("camera.422", 3)]:
                limit = ["-frames:v", str(frames)] if frames == 2 else []
                path = "camera-lossless.mp4"
                run(bmpeg, "-y", *args, source, *limit, "-c:v", "libx264", "-qp", "0",
                    "-pix_fmt", "yuv420p", path, data=data if frames == 2 else None)
                count(path, frames, f"{rate}/1")
                info = run("ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                           "stream=codec_name,width,height,pix_fmt", "-of", "csv=p=0", path)
                check(info.strip() == f"h264,{w},{h},yuv420p".encode(), (label, info))
                compare(ff("-i", path, *raw, "-"), frames420[:frames*size], ("camera MP4", label, source))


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


def bmp_fixture(w, h, index):
    # Alternating orientations, nonzero row padding, and a BM inside the payload.
    rgb = bytearray((i * 37 + index * 61) % 256 for i in range(w * h * 3))
    rgb[0:3] = b"XMB"
    stride = (w * 3 + 3) & ~3
    top = index % 2
    rows = bytearray()
    for y in range(h) if top else reversed(range(h)):
        row = rgb[y*w*3:(y+1)*w*3]
        rows.extend(bytes(v for i in range(0, len(row), 3) for v in row[i:i+3][::-1]))
        rows.extend(bytes([173]) * (stride - w * 3))
    header = struct.pack("<2sIHHIIiiHHIIiiII", b"BM", 54 + len(rows), 0, 0, 54,
                         40, w, -h if top else h, 1, 24, 0, len(rows), 0, 0, 0, 0)
    return header + rows, bytes(rgb)


def bmp_inputs():
    front = ["-f", "image2pipe"]
    named = ["-c:v", "bmp"]
    raw = ["-pix_fmt", "rgb24", "-f", "rawvideo"]
    # 258x90 crosses the reader's 64 KiB boundary. The smaller frames share a read.
    for w, h in [(18, 16), (17, 13), (258, 90)]:
        frames, rgb = zip(*(bmp_fixture(w, h, i) for i in range(3)))
        data = b"".join(frames)
        Path("pictures.bin").write_bytes(data)
        ref = ff(*front, *named, "-i", "-", *raw, "-", data=data)
        compare(ref, b"".join(rgb), ("BMP fixture", w, h))
        for decoder in ([], named):
            args = [*front, *decoder, "-framerate", "10", "-i"]
            compare(run(bmpeg, *args, "pipe:0", *raw, "pipe:1", data=data), ref, ("BMP stdin", w, decoder))
            run(bmpeg, "-y", *args, "pictures.bin", *raw, "pictures.rgb")
            compare(Path("pictures.rgb").read_bytes(), ref, ("BMP file", w, decoder))
            compare(run(bmpeg, *args, "-", "-frames:v", "1", *raw, "-", data=data),
                    rgb[0], ("first BMP", w, decoder))

    # Compare each decoded plane in a lossless video. Solid primaries avoid
    # differences from chroma resampling. RGB conversion can round by one code.
    colours = [bytes(c) * (18 * 16) for c in [(255, 0, 0), (0, 255, 0), (0, 0, 255)]]
    seq = ff("-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "18x16", "-i", "-",
             "-c:v", "bmp", *front, "-", data=b"".join(colours))
    args = [*front, *named, "-framerate", "10", "-i", "-"]
    yuv = ["-pix_fmt", "yuv420p", "-f", "rawvideo", "-"]
    expected = ff(*args, *yuv, data=seq)
    run(bmpeg, *args, "-c:v", "libx264", "-qp", "0", "bmp-film.mp4", data=seq)
    count("bmp-film.mp4", 3, "10/1")
    dims = run("ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
               "stream=width,height", "-of", "csv=p=0", "bmp-film.mp4")
    check(dims.strip() == b"18,16", dims)
    compare(ff("-i", "bmp-film.mp4", *yuv), expected, "decoded BMP YUV planes", 1)

    first = bmp_fixture(18, 16, 0)[0]
    changed = bmp_fixture(20, 16, 1)[0]
    invalid = [b"", first[:1], first[:17], first[:-1], first + first[:12], first + changed]
    for offset, value in [(2, 0), (2, 0xffffffff), (10, 20), (14, 19), (18, 0xffffffff), (30, 5)]:
        broken = bytearray(first)
        struct.pack_into("<I", broken, offset, value)
        invalid.append(broken)
    for data in invalid:
        run(bmpeg, *args, *raw, "bad-bmp.rgb", data=data, bad=True)
        check(not Path("bad-bmp.rgb").exists(), "failed BMP left output")
    for codec in ("png", "mjpeg", "tiff"):
        run(bmpeg, *front, "-c:v", codec, "-i", "-", *raw, "-", data=first, bad=True)
    run(bmpeg, *args, *raw, "-", data=Path("png.stream").read_bytes(), bad=True)


def pnm_fixture(codec, w, h):
    magic, step = (b"P6", 3) if codec == "ppm" else (b"P5", 1)
    frames, planes = [], []
    for i, first in enumerate((b"#", b"\n", b" ")):
        header = magic + b"\n# first comment\n" + str(w).encode() + b"\t# columns\n" + str(h).encode() + b"\n255\n"
        body = bytearray((j * 73 + i) % 256 for j in range(w*h*step))
        marker = first + b"P6\n1 1\n255\n!"
        body[:len(marker)] = marker
        frames.append(header + body)
        planes.append(body)
    return b"".join(frames), b"".join(planes)


def pnm_pipes():
    pipe = ["-f", "image2pipe"]
    for codec, name, step in [("ppm", "rgb24", 3), ("pgm", "gray", 1)]:
        named = ["-c:v", codec]
        raw = ["-pix_fmt", name, "-f", "rawvideo"]
        decode = [*pipe, *named, "-i", "-"]
        for w, h in [(17, 13), (258, 257)]:
            data, planes = pnm_fixture(codec, w, h)
            frame = w*h*step
            expected = ff(*decode, *raw, "-", data=data)
            compare(expected, planes, ("PNM three frames", codec, w))
            for decoder in ([], named):
                args = [*pipe, *decoder, "-i", "-"]
                compare(run(bmpeg, *args, *raw, "-", data=data), expected, ("PNM input", codec, w, decoder))
                compare(run(bmpeg, *args, "-frames:v", "1", "-f", "rawvideo", "-", data=data),
                        planes[:frame], ("PNM implicit", codec, w, decoder))
            source = ["-f", "rawvideo", "-pix_fmt", name, "-s", f"{w}x{h}", "-i", "-"]
            for args, samples in [(source, planes), (decode, data)]:
                encoded = run(bmpeg, *args, *named, *pipe, "pipe:1", data=samples)
                compare(ff(*decode, *raw, "-", data=encoded), expected, ("PNM output", codec, w, args))
            Path("pnm.in").write_bytes(data)
            run(bmpeg, "-y", *pipe, "-i", "pnm.in", *named, *pipe, "pnm.out")
            compare(ff(*decode, *raw, "-", data=Path("pnm.out").read_bytes()), expected, ("PNM file", codec, w))

        magic = b"P6" if codec == "ppm" else b"P5"
        for maxval, samples in [(15, bytes([0, 1, 7, 15])), (65535, bytes.fromhex("000001018080ffff"))]:
            header = magic + f"\n2 2\n{maxval}\n".encode()
            data = (header + samples * step) * 3
            expected = ff(*decode, "-f", "rawvideo", "-", data=data)
            compare(run(bmpeg, *decode, "-f", "rawvideo", "-", data=data), expected,
                    ("PNM native sample depth", codec, maxval))
        # Both paths start from decoded YUV. As in outputs(), conversion to
        # RGB can differ by four codes with different swscale implementations.
        # Full-range gray only rounds the expanded luma, allowing one code.
        args = ["-i", "film.mp4", "-frames:v", "3", *named, *pipe, "-"]
        actual = ff(*decode, *raw, "-", data=run(bmpeg, *args))
        check(len(actual) == 3*96*64*step, ("PNM count", codec))
        compare(actual, ff(*decode, *raw, "-", data=ff(*args)), ("PNM film", codec), 4 if step == 3 else 1)
        data, _ = pnm_fixture(codec, 17, 13)
        other = "pgm" if codec == "ppm" else "ppm"
        for bad in (data[:9], data[:-1], data + b"P", data + pnm_fixture(codec, 18, 13)[0],
                    pnm_fixture(other, 17, 13)[0], data.replace(b"255\n", b"0\n", 1),
                    data.replace(b"255\n", b"65536\n", 1)):
            run(bmpeg, *decode, *raw, "bad-pnm.bin", data=bad, bad=True)
            check(not Path("bad-pnm.bin").exists(), "failed PNM left output")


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
    ten_film()
    capture_422()
    capture_video()
    image_outputs()
    image_inputs()
    bmp_inputs()
    pnm_pipes()
    graph()
    wide()
print(f"{cases} cases passed")
