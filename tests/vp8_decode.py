"""Check the VP8 decoder: video in WebM, Matroska and IVF, lossy WebP pictures, and WebP animations.

Usage: python3 tests/vp8_decode.py out/bmpeg [CHECK]
Needs ffmpeg with libvpx and libwebp. FFmpeg makes the files and the reference pictures. Animations are
put together here from still pictures, so that every way to draw a part is there. FFmpeg reads them from
version 9 on; with an older one that check is left out, and says so.
"""
import itertools
import json
import struct

import old_tools as t

NOISE = "format=rgb24,noise=alls=12:allf=t:all_seed=5,format=yuv420p"


def video(out, size, seconds, *options, source="testsrc"):
    """A VP8 file. `testsrc` keeps odd sizes, which `testsrc2` would round."""
    t.ffmpeg("-f", "lavfi", "-i", f"{source}=size={size}:rate=25:duration={seconds}", "-vf", NOISE, "-c:v", "libvpx", *options, out)


def y4m_body(path):
    data = path.read_bytes()
    return data[data.index(b"\n"):]


def compare(work, src, name):
    """Every decoded sample is the same as FFmpeg's."""
    got, want = work / "got.y4m", work / "want.y4m"
    t.bmpeg("-y", "-i", src, "-an", got)
    t.ffmpeg("-i", src, "-fps_mode", "passthrough", "-strict", "-1", want)
    a, b = y4m_body(got), y4m_body(want)
    assert len(a) == len(b), (name, "length", len(a), len(b))
    assert a == b, (name, "samples differ")
    assert t.header(got)[1:4] == t.header(want)[1:4], (name, t.header(got), t.header(want))


def check_exact(work):
    """The tools of the format: profiles, partitions, hidden frames, golden frames, filters, segments."""
    for name, size, seconds, options in (
            ("plain", "176x144", 2, ["-b:v", "300k"]),
            ("profile 1", "176x144", 1, ["-profile:v", "1", "-b:v", "200k"]),
            ("profile 2", "176x144", 1, ["-profile:v", "2", "-b:v", "200k"]),
            ("profile 3", "176x144", 1, ["-profile:v", "3", "-b:v", "200k"]),
            ("hidden frames", "320x240", 3, ["-b:v", "200k", "-auto-alt-ref", "1", "-lag-in-frames", "16", "-arnr-maxframes", "7", "-arnr-strength", "5"]),
            ("partitions", "640x360", 1, ["-b:v", "800k", "-slices", "8"]),
            ("fine", "320x240", 1, ["-crf", "4", "-b:v", "5M", "-qmin", "0", "-qmax", "10"]),
            ("coarse", "320x240", 2, ["-b:v", "20k", "-qmin", "50", "-qmax", "63"]),
            ("sharpness", "320x240", 1, ["-b:v", "200k", "-sharpness", "5"]),
            ("resilient", "320x240", 1, ["-b:v", "200k", "-error-resilient", "partitions+default", "-slices", "4"]),
            ("realtime", "320x240", 3, ["-b:v", "150k", "-deadline", "realtime", "-cpu-used", "8", "-g", "20", "-noise-sensitivity", "4"])):
        src = work / "in.webm"
        video(src, size, seconds, *options)
        compare(work, src, name)


def check_sizes(work):
    """Sizes that are no multiple of 16, or odd, in every container."""
    for size, ext, options in (("175x141", "webm", ["-b:v", "300k"]), ("177x145", "mkv", ["-profile:v", "3", "-b:v", "200k"]),
                               ("33x17", "ivf", ["-b:v", "100k"]), ("1x1", "webm", []), ("15x47", "ivf", ["-profile:v", "1"]),
                               ("321x243", "webm", ["-b:v", "400k", "-auto-alt-ref", "1", "-lag-in-frames", "10"])):
        src = work / f"in.{ext}"
        video(src, size, 1, *options)
        compare(work, src, (size, ext))


def check_sound(work):
    """A WebM file with Opus or Vorbis becomes MP4 and Matroska with all its pictures and its sound."""
    for codec in ("libopus", "libvorbis"):
        src = work / "in.webm"
        t.ffmpeg("-f", "lavfi", "-i", "testsrc2=size=176x144:rate=25:duration=1", "-f", "lavfi", "-i", "sine=sample_rate=48000:duration=1",
                 "-c:v", "libvpx", "-c:a", codec, src)
        for ext in ("mp4", "mkv"):
            out = work / f"out.{ext}"
            t.bmpeg("-y", "-i", src, out)
            kinds = [s["codec_name"] for s in t.streams(out)]
            assert kinds == ["h264", "aac"], (codec, ext, kinds)
            assert len(t.frames(out)) == 25, (codec, ext)
            pcm = t.ffmpeg("-i", out, "-map", "0:a", "-ac", "1", "-f", "s16le", "-")
            assert abs(len(pcm) / 96000 - 1) < 0.05, (codec, ext, len(pcm))


def check_probe(work):
    """The ffprobe mode gives the same words as ffprobe."""
    for ext, options in (("webm", []), ("webm", ["-color_range", "pc"]), ("mkv", ["-profile:v", "2"]), ("ivf", ["-profile:v", "3"]),
                         ("ivf", ["-r", "30000/1001"])):
        src = work / f"in.{ext}"
        video(src, "64x48", 1, *options)
        ask = ["-v", "error", "-show_streams", "-of", "json", src]
        want = json.loads(t.command("ffprobe", *ask))["streams"][0]
        got = json.loads(t.command(t.binary, *ask))["streams"][0]
        for key in ("codec_name", "codec_type", "profile", "width", "height", "coded_width", "coded_height", "pix_fmt", "level",
                    "color_range", "color_space", "field_order", "refs", "has_b_frames", "r_frame_rate", "avg_frame_rate"):
            assert got.get(key) == want.get(key), (ext, key, got.get(key), want.get(key))


def still(out, size, *options, alpha=False, source="testsrc", number=0):
    """A WebP picture made by libwebp, through a PNG so that the size stays odd."""
    look = f"{source}=size={size}:rate=25,trim=start_frame={number}:end_frame={number + 1}"
    if alpha:
        look += ",format=rgba,geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':a='clip(X*9+Y*5,0,255)'"
    layout = ("yuva420p" if alpha else "yuv420p") if "-lossless" not in options else "bgra"
    t.ffmpeg("-f", "lavfi", "-i", look, "-pix_fmt", layout, "-c:v", "libwebp", *options, "-frames:v", "1", "-update", "1", out)


def webp_rgb(path, size, alpha=False):
    """Decode YUV and opacity independently of the host RGB rounding."""
    w, h = map(int, size.split("x"))
    native = t.planes(path, "rgba" if alpha else "rgb24")
    if size == "1x2":
        return native
    raw = t.planes(path, "yuva420p" if alpha else "yuv420p")
    expected = t.rgb601(raw, w, h, alpha)
    t.check_rgb601(expected, native, alpha)
    return expected


def check_stills(work):
    """Lossy pictures with and without opacity: the samples are exact and the RGB is FFmpeg's."""
    src, png, y4m = work / "in.webp", work / "out.png", work / "out.y4m"
    for size, quality in itertools.product(("64x48", "61x48", "1x2", "130x90"), ("5", "75", "100")):
        still(src, size, "-quality", quality)
        t.bmpeg("-y", "-i", src, "-frames:v", "1", png)
        worst, _ = t.difference(t.planes(png, "rgb24"), webp_rgb(src, size))
        # Version 9 of FFmpeg rounds the colours of tiny pictures in another way.
        assert worst <= (2 if size == "1x2" else 0), (size, quality, worst)
    # With an odd height FFmpeg blends the colours of rows, which bmpeg does not. One more row of the same
    # samples takes FFmpeg back to its usual way.
    for w, h in ((64, 47), (33, 35)):
        still(src, f"{w}x{h}")
        t.bmpeg("-y", "-i", src, "-frames:v", "1", png)
        samples, raw = t.planes(src, "yuv420p"), work / "even.yuv"
        raw.write_bytes(samples[:w * h] + samples[w * (h - 1):w * h] + samples[w * h:])
        even = t.command("ffmpeg", "-v", "error", "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", f"{w}x{h + 1}", "-i", raw,
                         "-pix_fmt", "rgb24", "-f", "rawvideo", "-")
        expected = t.rgb601(raw.read_bytes(), w, h + 1)
        t.check_rgb601(expected, even)
        assert t.planes(png, "rgb24") == expected[:w * h * 3], (w, h)
    still(src, "64x48")
    t.bmpeg("-y", "-i", src, y4m)
    assert y4m_body(y4m).split(b"FRAME\n", 1)[1][:64 * 48 * 3 // 2] == t.planes(src, "yuv420p")


def chunk(name, body):
    return name + struct.pack("<I", len(body)) + body + b"\0" * (len(body) % 2)


def riff(*parts):
    body = b"WEBP" + b"".join(parts)
    return b"RIFF" + struct.pack("<I", len(body)) + body


def pieces(path):
    """The picture chunks of a still WebP file, with their padding: opacity and samples."""
    data, at, out = path.read_bytes(), 12, []
    while at + 8 <= len(data):
        size = struct.unpack("<I", data[at + 4:at + 8])[0]
        if data[at:at + 4] in (b"ALPH", b"VP8 ", b"VP8L"):
            out.append((data[at:at + 4], data[at + 8:at + 8 + size]))
        at += 8 + size + size % 2
    assert out, path
    return out


def sides(w, h):
    return (w - 1).to_bytes(3, "little") + (h - 1).to_bytes(3, "little")


def filtered(plane, w, kind):
    """The differences that filter `kind` stores for an opacity plane."""
    out = bytearray(plane)
    for i in range(1, len(plane)):
        x = i % w
        if i < w:
            guess = plane[i - 1]
        elif x == 0:
            guess = plane[i - w]
        else:
            left, up, corner = plane[i - 1], plane[i - w], plane[i - w - 1]
            guess = (left, up, max(0, min(255, left + up - corner)))[kind - 1]
        out[i] = (plane[i] - guess) & 255
    return bytes(out)


def check_opacity(work):
    """The opacity plane of lossy pictures: as libwebp writes it, and raw with each filter."""
    src, png = work / "in.webp", work / "out.png"
    for size in ("64x48", "61x48"):
        still(src, size, "-quality", "60", alpha=True)
        assert pieces(src)[0][0] == b"ALPH"
        t.bmpeg("-y", "-i", src, "-frames:v", "1", png)
        assert t.planes(png, "rgba") == webp_rgb(src, size, True), size
    w, h = 61, 48
    plane = bytes((x * 7 + y * y + x * y // 3) & 255 for y in range(h) for x in range(w))
    samples = pieces(src)[1]
    for kind in range(4):
        body = bytes([kind << 2]) + (filtered(plane, w, kind) if kind else plane)
        src.write_bytes(riff(chunk(b"VP8X", bytes([16, 0, 0, 0]) + sides(w, h)), chunk(b"ALPH", body), chunk(*samples)))
        t.bmpeg("-y", "-i", src, "-frames:v", "1", png)
        got = t.planes(png, "rgba")
        assert got[3::4] == plane, ("filter", kind)
        assert got == webp_rgb(src, f"{w}x{h}", True), ("filter", kind)


def check_uses(work):
    """Lossy pictures as numbered input, as the second input of a graph, and as video."""
    src, clip, out = work / "p.webp", work / "in.mp4", work / "out.mp4"
    for i in range(3):
        still(work / f"p{i}.webp", "64x48", number=i)
    t.bmpeg("-framerate", "5", "-i", work / "p%d.webp", out)
    assert len(t.frames(out)) == 3
    still(src, "40x30", alpha=True)
    t.ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x96:rate=25:duration=0.4", "-pix_fmt", "yuv420p", clip)
    got, want = work / "got.mp4", work / "want.mp4"
    graph = "[0:v][1:v]overlay=20:10[v]"
    t.bmpeg("-i", clip, "-i", src, "-filter_complex", graph, "-map", "[v]", "-crf", "8", got)
    t.ffmpeg("-i", clip, "-i", src, "-filter_complex", graph, "-map", "[v]", "-crf", "8", "-pix_fmt", "yuv420p", want)
    a, b = t.planes(got, "yuv420p"), t.planes(want, "yuv420p")
    worst, mean = t.difference(a, b)
    assert len(a) == len(b) and mean < 1, (len(a), len(b), worst, mean)


def part(path, x, y, w, h, ms, clear=False, over=False):
    """One picture of an animation. `over` replaces the pixels below it, `clear` empties its place afterwards."""
    head = (x // 2).to_bytes(3, "little") + (y // 2).to_bytes(3, "little") + sides(w, h) + ms.to_bytes(3, "little")
    return chunk(b"ANMF", head + bytes([clear | over << 1]) + b"".join(chunk(*p) for p in pieces(path)))


def film(out, w, h, *parts):
    out.write_bytes(riff(chunk(b"VP8X", bytes([18, 0, 0, 0]) + sides(w, h)), chunk(b"ANIM", bytes(6)), *parts))


def animations(work):
    """{name: file} that mixes kinds of pictures, places, sizes, blending and clearing."""
    kinds = {}
    for name, options, alpha in (("lossy", [], False), ("lossy_alpha", [], True), ("exact", ["-lossless", "1"], False),
                                 ("exact_alpha", ["-lossless", "1"], True)):
        for i, size in enumerate(("62x48", "20x16", "25x21")):
            path = work / f"{name}{i}.webp"
            still(path, size, *options, alpha=alpha, number=i * 3)
            kinds[name, i] = path
    full, small, odd = (0, 0, 62, 48), (6, 4, 20, 16), (36, 26, 25, 21)
    out = {}
    for name, order in (("lossy", ["lossy", "lossy_alpha", "lossy", "lossy_alpha"]), ("exact", ["exact", "exact_alpha", "exact", "exact_alpha"]),
                        ("clear", ["lossy_alpha", "lossy_alpha", "lossy", "lossy_alpha"]), ("mixed", ["lossy_alpha", "exact_alpha", "lossy_alpha", "lossy"]),
                        ("back", ["exact_alpha", "lossy", "lossy_alpha", "exact"])):
        parts, ways = [], itertools.cycle(((False, False), (True, False), (False, True), (True, True), (False, False)))
        for i, kind in enumerate(order * 3):
            place = (full, small, odd)[i % 3] if i else full
            clear, over = next(ways)
            parts.append(part(kinds[kind, i % 3], *place, 40, clear, over))
        out[name] = work / f"{name}.webp"
        film(out[name], 62, 48, *parts)
    # The first picture does not cover the canvas.
    out["island"] = work / "island.webp"
    film(out["island"], 62, 48, part(kinds["lossy_alpha", 1], *small, 40), part(kinds["lossy", 2], *odd, 40, clear=True), part(kinds["exact_alpha", 1], *small, 40))
    return out


def reads_animations():
    """Whether this ffmpeg has the animated WebP reader of version 9."""
    return b" webp_anim" in t.command("ffmpeg", "-hide_banner", "-demuxers")


def check_animations(work):
    """The canvas after every picture is the same as FFmpeg's, for all kinds of pictures and flags."""
    files = animations(work)
    if not reads_animations():
        print("skip check_animations: this ffmpeg does not read animated WebP")
    for name, src in files.items():
        folder = work / name
        folder.mkdir()
        t.bmpeg("-i", src, folder / "%03d.png")
        pictures = sorted(folder.iterdir())
        assert len(pictures) == (3 if name == "island" else 12), (name, len(pictures))
        if not reads_animations():
            continue
        want, size = t.planes(src, "rgba"), 62 * 48 * 4
        assert len(want) == size * len(pictures), (name, len(want) // size)
        for i, path in enumerate(pictures):
            worst, _ = t.difference(t.planes(path, "rgba"), want[i * size:(i + 1) * size])
            assert worst <= (0 if name == "exact" else 3), (name, i, worst)
        got = work / f"{name}.y4m"
        t.bmpeg("-i", src, got)
        t.ffmpeg("-i", src, "-pix_fmt", "yuv420p", "-strict", "-1", work / "want.y4m")
        a, b = y4m_body(got), y4m_body(work / "want.y4m")
        assert len(a) == len(b), (name, len(a), len(b))
        worst, error = t.difference(a, b)
        if name in ("lossy", "clear"):
            assert worst == 0, (name, worst, error)
            continue
        # A canvas in RGB: the brightness has at most one level of rounding, but the converter of FFmpeg takes
        # chroma from other neighbours, for PNG input as well, so chroma is only near.
        assert error < 10, (name, worst, error)
        step, luma = 62 * 48 * 3 // 2 + len(b"FRAME\n"), 62 * 48
        for at in range(1 + len(b"FRAME\n"), len(a), step):
            assert t.difference(a[at:at + luma], b[at:at + luma])[0] <= 1, (name, at // step)


def check_times(work):
    """Uneven times, a delay that is too short, -ss, -t and an fps filter."""
    paths = [work / f"s{i}.webp" for i in range(4)]
    for i, path in enumerate(paths):
        still(path, "48x32", number=i * 5)
    src = work / "in.webp"
    for name, delays in (("even", [40] * 20), ("slow", [100, 300, 100, 500]), ("odd", [33, 34, 33, 71, 120, 40, 33]),
                         ("short", [5, 10, 11, 200]), ("none", [100, 33, 5, 0, 10, 40, 70]), ("unknown", [0] * 5),
                         ("first", [0, 0, 11, 200]), ("last", [33, 33, 0]), ("one", [100])):
        film(src, 48, 32, *(part(paths[i % 4], 0, 0, 48, 32, ms) for i, ms in enumerate(delays)))
        out = work / "out.mp4"
        t.bmpeg("-y", "-i", src, out)
        assert len(t.frames(out)) == len(delays), name
        if not reads_animations():
            continue
        for ext, options in (("mp4", []), ("y4m", []), ("y4m", ["-vf", "fps=10"]), ("y4m", ["-t", "0.15"])):
            got, want = work / f"got.{ext}", work / f"want.{ext}"
            t.bmpeg("-y", "-i", src, *options, got)
            t.ffmpeg("-i", src, *options, "-pix_fmt", "yuv420p", *(["-c:v", "libx264"] if ext == "mp4" else ["-strict", "-1"]), want)
            if ext == "y4m":
                assert t.header(got)[3] == t.header(want)[3], (name, options, t.header(got), t.header(want))
                assert y4m_body(got) == y4m_body(want), (name, options, len(y4m_body(got)), len(y4m_body(want)))
            else:
                a, b = ([at for at, _ in t.frames(p, exact=True)] for p in (got, want))
                assert len(a) == len(b) and all(abs(x - y) <= 1.01 for x, y in zip(a, b)), (name, a, b)


def check_refusals(work):
    src, out = work / "in.webp", work / "out.png"
    still(src, "48x32")
    one = pieces(src)[0]
    movie = work / "movie.webp"
    film(movie, 48, 32, part(src, 0, 0, 48, 32, 100), part(src, 0, 0, 48, 32, 100))
    clip = work / "in.mp4"
    t.ffmpeg("-f", "lavfi", "-i", "testsrc2=size=64x48:rate=25:duration=0.2", "-pix_fmt", "yuv420p", clip)
    t.bmpeg("-i", clip, "-i", movie, "-filter_complex", "overlay", work / "out.mp4", reject="animation")
    t.bmpeg("-framerate", "5", "-i", movie, work / "out.mp4", reject="animation")
    bad = work / "bad.webp"
    film(bad, 40, 32, part(src, 0, 0, 48, 32, 100))
    t.bmpeg("-i", bad, work / "%d.png", reject="canvas")
    film(bad, 48, 32)
    t.bmpeg("-i", bad, work / "%d.png", reject="no picture")
    film(bad, 16000, 16000, part(src, 0, 0, 48, 32, 100))
    t.bmpeg("-i", bad, work / "%d.png", reject="size")
    # A picture that says it is far larger than its data must not take much memory.
    wide = bytearray(one[1])
    wide[6:10] = struct.pack("<HH", 16383, 16383)
    bad.write_bytes(riff(chunk(one[0], bytes(wide))))
    t.bmpeg("-i", bad, "-frames:v", "1", out, reject="size")
    video(work / "in.webm", "64x48", 1)
    t.bmpeg("-i", work / "in.webm", "-c:v", "copy", work / "out.mp4", reject="copy")


def check_damaged(work):
    """Cut and changed files are read or refused; nothing crashes."""
    clip, picture, movie = work / "in.ivf", work / "in.webp", work / "movie.webp"
    video(clip, "64x48", 1, "-b:v", "200k")
    still(picture, "64x48", alpha=True)
    film(movie, 64, 48, part(picture, 0, 0, 64, 48, 100, clear=True), part(picture, 0, 0, 64, 48, 100))
    for src, out, options in ((clip, work / "out.y4m", []), (picture, work / "out.png", ["-frames:v", "1"]), (movie, work / "out.y4m", [])):
        bad = work / f"bad{src.suffix}"
        for _ in t.damage(src, bad, 60, 3, 0, 700):
            t.survives(bad, out, *options)
        for _ in t.damage(src, bad, 40, 5):
            t.survives(bad, out, *options)
        data = src.read_bytes()
        for i in range(20):
            bad.write_bytes(data[:len(data) * i // 20])
            t.survives(bad, out, *options)


if __name__ == "__main__":
    t.main([check_exact, check_sizes, check_sound, check_probe, check_stills, check_opacity, check_uses, check_animations, check_times,
            check_refusals, check_damaged], __doc__)
