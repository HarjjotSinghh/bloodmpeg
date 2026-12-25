"""Check WebP output: still pictures, animations, and what they keep of the input.

Usage: python3 tests/webp.py out/bmpeg [CHECK]
Needs ffmpeg with libwebp. FFmpeg makes the inputs, reads the still pictures back, and writes the files
whose size bmpeg has to match. Animations are taken apart here, so that every part is checked by itself.
"""
import math
import struct

import old_tools as t

LOSSLESS = ["-c:v", "libwebp", "-lossless", "1"]


def chunks(data):
    """[(name, body)] of the chunks of a WebP file. The sizes have to fit exactly."""
    assert data[:4] == b"RIFF" and data[8:12] == b"WEBP", data[:12]
    assert struct.unpack("<I", data[4:8])[0] == len(data) - 8, "RIFF size"
    return inner(data[12:])


def inner(data):
    out, at = [], 0
    while at < len(data):
        size = struct.unpack("<I", data[at + 4:at + 8])[0]
        assert at + 8 + size <= len(data), "chunk size"
        out.append((data[at:at + 4], data[at + 8:at + 8 + size]))
        at += 8 + size + size % 2
    assert at == len(data), "padding"
    return out


def number(data):
    return int.from_bytes(data, "little")


class Movie:
    """An animated file: its size, rounds, the time of every part, and the whole picture after it."""

    def __init__(self, path, work):
        parts = chunks(path.read_bytes())
        assert parts[0][0] == b"VP8X" and parts[1][0] == b"ANIM", [p[0] for p in parts]
        head = parts[0][1]
        assert head[0] & 2, "animation flag"
        self.wide, self.high = number(head[4:7]) + 1, number(head[7:10]) + 1
        self.loops = number(parts[1][1][4:6])
        self.times, self.pictures, self.sizes = [], [], []
        board = bytearray(self.wide * self.high * 4)
        still = work / "part.webp"
        for name, body in parts[2:]:
            assert name == b"ANMF", name
            x, y, w, h = number(body[:3]) * 2, number(body[3:6]) * 2, number(body[6:9]) + 1, number(body[9:12]) + 1
            assert x + w <= self.wide and y + h <= self.high, (x, y, w, h)
            self.times.append(number(body[12:15]))
            self.sizes.append((w, h))
            flags = body[15]
            assert flags & 1 == 0, "a part that is cleared afterwards"
            rest = body[16:]
            if any(name == b"ALPH" for name, _ in inner(rest)):
                rest = b"VP8X" + struct.pack("<I", 10) + bytes([16, 0, 0, 0]) + body[6:12] + rest
            still.write_bytes(b"RIFF" + struct.pack("<I", len(rest) + 4) + b"WEBP" + rest)
            pixels = t.planes(still, "rgba")
            assert len(pixels) == w * h * 4
            for row in range(h):
                for column in range(w):
                    p = pixels[(row * w + column) * 4:][:4]
                    if flags & 2 or p[3] == 255:
                        at = ((y + row) * self.wide + x + column) * 4
                        board[at:at + 4] = p
                    else:
                        assert p[3] == 0, "a part of the way transparent pixel to blend"
            self.pictures.append(bytes(board))


def cleared(pixels):
    """RGBA bytes where every invisible pixel is black."""
    out = bytearray(pixels)
    for i in range(0, len(out), 4):
        if out[i + 3] == 0:
            out[i:i + 3] = b"\0\0\0"
    return bytes(out)


def clip(work, size="64x48", rate="10", seconds="0.8"):
    out = work / f"clip{size}{rate}.mp4"
    if not out.exists():
        t.ffmpeg(*t.picture(size, rate, seconds), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20", out)
    return out


def check_pictures(work):
    """A lossless picture holds the pixels of its input, in a file about as small as libwebp's."""
    src, got, want = work / "in.png", work / "got.webp", work / "want.webp"
    ours = theirs = 0
    for source in ("testsrc2=size=160x120", "mandelbrot=size=129x77", "color=c=red:s=31x17", "testsrc=size=150x137,format=pal8",
                   "testsrc2=size=90x60,noise=alls=40:all_seed=3", "color=c=blue:s=2x2,format=rgb24,crop=1:1",
                   "testsrc2=size=40x30,format=rgba,geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':a='min(X*8,255)'",
                   "testsrc2=size=120x90,format=gray"):
        t.ffmpeg("-f", "lavfi", "-i", source, "-frames:v", "1", src)
        t.ffmpeg("-i", src, *LOSSLESS, "-pix_fmt", "bgra", want)
        t.bmpeg("-y", "-i", src, *LOSSLESS, got)
        assert cleared(t.planes(got, "rgba")) == cleared(t.planes(src, "rgba")), source
        a, b = got.stat().st_size, want.stat().st_size
        assert a < b * 1.35 + 60, (source, a, b)
        ours, theirs = ours + a, theirs + b
    print("     bytes of the pictures:", ours, "libwebp:", theirs)
    assert ours < theirs * 1.15, (ours, theirs)


def check_efforts(work):
    """Every level and quality gives the same pixels, and more effort no larger file."""
    src, got = work / "in.png", work / "got.webp"
    t.ffmpeg("-f", "lavfi", "-i", "mandelbrot=size=200x150", "-frames:v", "1", src)
    want, sizes = t.planes(src, "rgba"), []
    for level in range(7):
        t.bmpeg("-y", "-i", src, "-lossless", "1", "-compression_level", level, "-quality", 100, got)
        assert t.planes(got, "rgba") == want, level
        sizes.append(got.stat().st_size)
    assert sizes[6] <= sizes[0], sizes
    t.bmpeg("-y", "-i", src, "-lossless", "1", "-q:v", "0", "-c:v", "libwebp_anim", got)
    assert t.planes(got, "rgba") == want


def check_numbered(work):
    """`%03d.webp` gives one still picture for each frame, as FFmpeg does with -c:v libwebp."""
    src = clip(work)
    t.bmpeg("-i", src, *LOSSLESS, work / "a%03d.webp")
    t.ffmpeg("-i", src, *LOSSLESS, work / "b%03d.webp")
    ours, theirs = sorted(work.glob("a*.webp")), sorted(work.glob("b*.webp"))
    assert len(ours) == len(theirs) == 8, (len(ours), len(theirs))
    for a, b in zip(ours, theirs):
        # libwebp turns 4:2:0 into RGB by itself, and so does bmpeg.
        assert t.planes(a, "rgb24") == t.planes(b, "rgb24"), a.name


def check_animation(work):
    """A video becomes an animation with the right pictures, times and rounds."""
    src, out = clip(work), work / "out.webp"
    for options, loops in (([], 1), (["-loop", "0"], 0), (["-loop", "3"], 3)):
        t.bmpeg("-y", "-i", src, "-lossless", "1", *options, out)
        movie = Movie(out, work)
        assert (movie.wide, movie.high, movie.loops) == (64, 48, loops), (movie.wide, movie.high, movie.loops)
        assert movie.times == [100] * 8, movie.times
    t.ffmpeg("-i", src, *LOSSLESS, work / "want%d.webp")
    for i, picture in enumerate(movie.pictures):
        assert picture == t.planes(work / f"want{i + 1}.webp", "rgba"), i


def check_changes(work):
    """Only what changed is stored, and a picture that stands still is stored once."""
    src, out = work / "in.gif", work / "out.webp"
    t.ffmpeg("-f", "lavfi", "-i", "color=c=navy:s=80x60:r=10:d=1,format=rgb24,"
             "geq=r='255*between(X-20*floor(T*2.01),10,18)*between(Y,20,28)':g=0:b=128", src)
    t.bmpeg("-y", "-i", src, "-lossless", "1", "-loop", "0", out)
    movie = Movie(out, work)
    assert sum(movie.times) == 1000 and len(movie.times) == 2, movie.times
    assert movie.sizes[0] == (80, 60) and movie.sizes[1][0] < 40 and movie.sizes[1][1] < 14, movie.sizes
    want = t.planes(src, "rgba")
    size = 80 * 60 * 4
    assert movie.pictures[0] == want[:size] and movie.pictures[-1] == want[-size:]


def check_alpha(work):
    """A GIF with a clear background and moving parts keeps both."""
    src, out = work / "in.gif", work / "out.webp"
    t.ffmpeg("-f", "lavfi", "-i", "color=c=red:s=40x30:r=5:d=1,format=rgba,geq=r=255:g='40*N':b=0:a='if(lt(hypot(X-10-4*N,Y-15),8),255,0)'",
             "-filter_complex", "split[a][b];[a]palettegen[p];[b][p]paletteuse", src)
    t.bmpeg("-y", "-i", src, "-lossless", "1", out)
    movie, size = Movie(out, work), 40 * 30 * 4
    want = t.planes(src, "rgba")
    assert len(movie.pictures) == 5 and movie.times == [200] * 5, movie.times
    for i, picture in enumerate(movie.pictures):
        assert cleared(picture) == cleared(want[i * size:(i + 1) * size]), i


def check_graph(work):
    """The end of a filter graph goes into WebP with the colours a palette gave it."""
    src, out, gif = clip(work), work / "out.webp", work / "out.gif"
    graph = "fps=5,split[a][b];[a]palettegen=max_colors=20[p];[b][p]paletteuse=dither=none"
    t.bmpeg("-i", src, "-vf", graph, "-lossless", "1", out)
    t.bmpeg("-i", src, "-vf", graph, gif)
    movie, want, size = Movie(out, work), t.planes(gif, "rgba"), 64 * 48 * 4
    assert len(movie.pictures) == 4 and movie.times == [200] * 4, movie.times
    for i, picture in enumerate(movie.pictures):
        assert picture == want[i * size:(i + 1) * size], i
    t.bmpeg("-y", "-i", src, "-filter_complex", "[0:v]hflip[v]", "-map", "[v]", "-lossless", "1", out)
    assert len(Movie(out, work).pictures) == 8


def check_round_trip(work):
    """bmpeg reads its own still pictures and FFmpeg's."""
    src, webp, png = work / "in.png", work / "a.webp", work / "a.png"
    t.ffmpeg("-f", "lavfi", "-i", "testsrc2=size=70x50", "-frames:v", "1", src)
    t.bmpeg("-i", src, "-lossless", "1", webp)
    t.bmpeg("-i", webp, "-frames:v", "1", png)
    assert t.planes(png, "rgba") == t.planes(src, "rgba")


def closeness(path, want):
    """PSNR of the 4:2:0 samples of a file against `want`, in dB."""
    got = t.planes(path, "yuv420p")
    assert len(got) == len(want), (path, len(got), len(want))
    error = sum((a - b) ** 2 for a, b in zip(got, want)) / len(want)
    return 99.0 if error == 0 else 10 * math.log10(255 * 255 / error)


def check_lossy(work):
    """With loss, size and closeness are near those of libwebp at the same quality."""
    src, got, want = work / "in.mp4", work / "got.webp", work / "want.webp"
    for source in ("testsrc2=size=320x240", "mandelbrot=size=258x176:start_scale=0.4",
                   "testsrc2=size=160x128,noise=alls=25:all_seed=3",
                   "gradients=size=320x200:n=3:c0=navy:c1=orange:c2=teal:x0=20:y0=10:x1=300:y1=190"):
        # H.264 of high quality, so that both coders start from the same 4:2:0 samples.
        t.ffmpeg("-y", "-f", "lavfi", "-i", source, "-frames:v", "1", "-pix_fmt", "yuv420p", "-c:v", "libx264", "-crf", "6", src)
        exact = t.planes(src, "yuv420p")
        last = 0
        for quality in (10, 50, 75, 95):
            t.ffmpeg("-y", "-i", src, "-c:v", "libwebp", "-quality", quality, want)
            t.bmpeg("-y", "-i", src, "-c:v", "libwebp", "-quality", quality, got)
            a, b = got.stat().st_size, want.stat().st_size
            ours, theirs = closeness(got, exact), closeness(want, exact)
            print(f"     {source.split('=')[0]} q{quality}: {a} bytes {ours:.2f} dB, libwebp {b} bytes {theirs:.2f} dB")
            # A smooth picture may lose more, if it is smaller for it: flat blocks give up their last coefficients.
            lost = 3 if a < b * 0.85 else 1.5 if a < b else 0.7
            assert a < b * 1.15 + 60 and ours > theirs - lost, (source, quality, a, b, ours, theirs)
            assert a > last, (source, quality)
            last = a


def check_lossy_alpha(work):
    """The transparency of a lossy picture is kept exactly, and invisible pixels cost almost nothing."""
    src, got, want = work / "in.png", work / "got.webp", work / "want.webp"
    t.ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x120,format=rgba,geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':"
             "a='clip(255*(70-hypot(X-80,Y-60))/20,0,255)'", "-frames:v", "1", src)
    t.ffmpeg("-i", src, "-c:v", "libwebp", want)
    t.bmpeg("-i", src, "-c:v", "libwebp", got)
    names = [name for name, _ in chunks(got.read_bytes())]
    assert names == [b"VP8X", b"ALPH", b"VP8 "], names
    a, b = t.planes(got, "rgba"), t.planes(src, "rgba")
    assert a[3::4] == b[3::4], "alpha"
    seen = [abs(x - y) for i, (x, y) in enumerate(zip(a, b)) if b[i | 3] == 255]
    assert sum(seen) / len(seen) < 8, sum(seen) / len(seen)
    assert got.stat().st_size < want.stat().st_size * 1.2, (got.stat().st_size, want.stat().st_size)


def check_lossy_efforts(work):
    """Every -compression_level gives a good picture, and the highest is no larger than the lowest."""
    src, got, sizes = clip(work, "160x120"), work / "got.webp", []
    exact = t.planes(src, "yuv420p")[:160 * 120 * 3 // 2]
    for level in range(7):
        t.bmpeg("-y", "-i", src, "-frames:v", "1", "-compression_level", level, "-q:v", "80", got)
        assert closeness(got, exact) > 30, level
        sizes.append(got.stat().st_size)
    assert sizes[6] <= sizes[0], sizes


def check_lossy_animation(work):
    """A video becomes a lossy animation without any option, close to every frame."""
    out, want, still = work / "out.webp", work / "want.webp", work / "still.webp"
    quiet, size = work / "quiet.mp4", 160 * 120 * 4
    t.ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x120:rate=10:duration=0.8", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20", quiet)
    for src in (clip(work, "160x120"), quiet):
        t.bmpeg("-y", "-i", src, "-loop", "0", out)
        t.ffmpeg("-y", "-i", src, "-c:v", "libwebp_anim", "-loop", "0", want)
        movie, frames = Movie(out, work), t.planes(src, "rgba")
        assert (movie.wide, movie.high, movie.loops) == (160, 120, 0) and sum(movie.times) == 800, movie.times
        assert any(name == b"VP8 " for _, body in chunks(out.read_bytes())[2:] for name, _ in inner(body[16:]))
        assert len(movie.pictures) == 8, len(movie.pictures)

        def far(pictures):
            return [sum(abs(a - b) for a, b in zip(p, frames[i * size:(i + 1) * size])) / size for i, p in enumerate(pictures)]

        ours, theirs = far(movie.pictures), far(Movie(want, work).pictures)
        assert max(ours) < 4 and all(a < b for a, b in zip(ours, theirs)), (ours, theirs)
        # libwebp_anim codes from RGB with much more loss, so in a noisy film its size is no measure. The
        # same frames as single libwebp pictures start from the same samples as ours.
        limit = want.stat().st_size * 1.15
        if src != quiet:
            limit = 0
            for i in range(8):
                t.ffmpeg("-y", "-i", src, "-vf", f"select=eq(n\\,{i})", "-frames:v", "1", "-c:v", "libwebp", still)
                limit += still.stat().st_size * 1.15
        print(f"     {src.stem}: {out.stat().st_size} bytes, libwebp_anim {want.stat().st_size}, limit {limit:.0f}")
        assert out.stat().st_size < limit, src.stem


def check_refusals(work):
    src, out = clip(work), work / "out.webp"
    for options, word in ((["-lossless", "2"], "-lossless"), (["-lossless", "1", "-quality", "101"], "-quality"), (["-lossless", "1", "-q:v", "101"], "-q:v"),
                          (["-lossless", "1", "-compression_level", "7"], "-compression_level"), (["-lossless", "1", "-loop", "-1"], "-loop"),
                          (["-lossless", "1", "-c:v", "png"], "png"), (["-lossless", "1", "-cr_threshold", "1"], "-cr_threshold"),
                          (["-lossless", "1", "-preset", "fast"], "-preset"), (["-lossless", "1", "-crf", "20"], "incompatible")):
        t.bmpeg("-i", src, *options, out, reject=word)
        assert not out.exists(), options
    t.bmpeg("-i", src, "-lossless", "1", "-frames:v", "1", work / "out.png", reject="WebP")
    t.bmpeg("-i", src, "-c:v", "libwebp", work / "out.gif", reject="libwebp")
    t.bmpeg("-i", src, "-lossless", "1", work / "out.mp4", reject="-lossless")


if __name__ == "__main__":
    t.main([check_pictures, check_efforts, check_numbered, check_animation, check_changes, check_alpha, check_graph, check_round_trip,
            check_lossy, check_lossy_alpha, check_lossy_efforts, check_lossy_animation, check_refusals], __doc__)
