"""Check Motion JPEG in AVI and MOV, decoded and encoded, against FFmpeg.

Usage: python3 tests/mjpeg.py /absolute/path/to/bmpeg [CHECK]

A Y4M file keeps the chroma layout and the full range of the pictures, and has to be the one FFmpeg
writes, line for line. For the encoders 4:2:0 pictures have to come out exactly as FFmpeg decodes and
converts them to limited range. There 4:2:2 and 4:4:4 chroma is made smaller with the average of two
lines, where FFmpeg uses a bicubic filter, so only luma is exact and chroma has to be close. FFmpeg has to read what bmpeg writes, and
the error against the source may not be larger than that of FFmpeg's own encoder by more than a fifth.
"""
from images import make_jpeg
from old_tools import (TONE, bmpeg, damage, difference, ffmpeg, frames, main, picture, raw, same_frames, streams,
                       survives)

# bmpeg makes limited range video, as `-vf scale=out_range=tv` does.
LIMITED = "scale=out_range=tv"
JPEG = ["-c:v", "mjpeg", "-q:v", "3"]


def decoded(folder):
    for size, pixels, more in (("160x96", "yuvj420p", []), ("162x98", "yuvj420p", ["-huffman", "optimal"]),
                               ("322x242", "yuvj420p", ["-q:v", "1"])):
        for kind in ("avi", "mov"):
            source, out = folder / f"{size}.{kind}", folder / f"{size}_{kind}.mp4"
            ffmpeg(*picture(size), *JPEG, "-pix_fmt", pixels, *more, source)
            bmpeg("-i", source, "-qp", "0", out)
            same_frames(frames(out), frames(source, video=LIMITED), (size, kind))


def same_file(source, folder, name):
    """bmpeg makes the same Y4M file as FFmpeg, apart from words in the first line about the shape of a pixel."""
    out, want = folder / "same.y4m", folder / "want.y4m"
    for path in (out, want):
        path.unlink(missing_ok=True)
    bmpeg("-i", source, out)
    ffmpeg("-i", source, "-fps_mode", "passthrough", "-strict", "-1", want)
    (a, x), (b, y) = (path.read_bytes().split(b"\n", 1) for path in (out, want))
    words = [[w for w in line.split() if w[:1] != b"A"] for line in (a, b)]
    assert words[0] == words[1], (name, a, b)
    assert len(x) == len(y) and x == y, (name, len(x), len(y), "samples differ")


def native(folder):
    source = folder / "a.avi"
    for pixels in ("yuvj420p", "yuvj422p", "yuvj444p"):
        for size in ("160x96", "162x98", "35x21"):
            ffmpeg("-f", "lavfi", "-i", f"testsrc2=size={size}:rate=25:duration=0.4,noise=alls=20:allf=t:all_seed=5",
                   *JPEG, "-pix_fmt", pixels, source)
            same_file(source, folder, (pixels, size))


def joined(folder, pictures):
    """An AVI file with the JPEG pictures given."""
    for old in folder.glob("p*.jpg"):
        old.unlink()
    for i, data in enumerate(pictures):
        (folder / f"p{i}.jpg").write_bytes(data)
    ffmpeg("-f", "image2", "-framerate", "25", "-i", folder / "p%d.jpg", "-c", "copy", folder / "joined.avi")
    return folder / "joined.avi"


def progressive(folder):
    """Progressive pictures with refinement scans, and restart markers in both kinds."""
    for sampling in ((2, 2), (2, 1), (1, 1)):
        for kind in ("progressive", "baseline"):
            pictures = [make_jpeg(70, 45, kind, sampling=sampling, restart=n) for n in (0, 1, 3, 7)]
            same_file(joined(folder, pictures), folder, (sampling, kind))


def deep_samples(folder):
    """12-bit pictures are refused with the reason."""
    data = make_jpeg(64, 48, "baseline")
    at = data.index(b"\xFF\xC0") + 4
    assert data[at] == 8
    source = joined(folder, [data[:at] + bytes([12]) + data[at + 1:]])
    bmpeg("-i", source, folder / "x.y4m", reject="8-bit")
    bmpeg("-i", source, folder / "x.mp4", reject="8-bit")


def wider_chroma(folder):
    for pixels in ("yuvj422p", "yuvj444p"):
        source, out = folder / f"{pixels}.avi", folder / f"{pixels}.y4m"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x96:rate=25:duration=0.4", *JPEG, "-pix_fmt", pixels, source)
        bmpeg("-i", source, "-pix_fmt", "yuv420p", out)
        got, want = raw(out), raw(source, video=LIMITED)
        whole, luma = 160 * 96 * 3 // 2, 160 * 96
        assert len(got) == len(want) == whole * 10, (pixels, len(got), len(want))
        for at in range(0, len(got), whole):
            assert got[at:at + luma] == want[at:at + luma], (pixels, "luma")
            _, square = difference(got[at + luma:at + whole], want[at + luma:at + whole])
            assert square < 60, (pixels, "chroma", square)


def gaps(folder):
    source, out = folder / "gap.avi", folder / "gap.mp4"
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x96:rate=25:duration=1,select='not(between(n,5,6))'",
           "-fps_mode", "passthrough", *JPEG, source)
    bmpeg("-i", source, "-qp", "0", out)
    same_frames(frames(out), frames(source, video=LIMITED), "gaps")


def encoded(folder):
    source = folder / "a.mp4"
    ffmpeg(*picture("176x112"), *TONE, "-map", "0:v", "-map", "1:a", "-c:v", "libx264", "-crf", "12", "-pix_fmt", "yuv420p", "-c:a", "aac", source)
    plain = raw(source)
    for quality in ("2", "6", "20"):
        ffmpeg("-i", source, "-an", "-c:v", "mjpeg", "-q:v", quality, "-huffman", "default", folder / "ref.avi")
        _, reference = difference(raw(folder / "ref.avi"), plain)
        for kind, sound in (("avi", "pcm_s16le"), ("mov", "aac")):
            out = folder / f"o{quality}.{kind}"
            bmpeg("-i", source, "-c:v", "mjpeg", "-q:v", quality, out)
            kinds = [s["codec_name"] for s in streams(out)]
            assert kinds == ["mjpeg", sound], (kind, kinds)
            got, want = frames(out), frames(source)
            assert len(got) == len(want), (kind, len(got), len(want))
            assert all(abs(a[0] - b[0]) <= 1.01 for a, b in zip(got, want)), (kind, got[:3], want[:3])
            _, square = difference(raw(out), plain)
            assert square <= reference * 1.2 + 0.5, (kind, quality, square, reference)


def filtered(folder):
    source, out = folder / "a.avi", folder / "b.avi"
    ffmpeg(*picture("320x192"), *JPEG, source)
    bmpeg("-i", source, "-vf", "scale=160:96", "-c:v", "mjpeg", out)
    video = streams(out)[0]
    assert (video["codec_name"], video["width"], video["height"]) == ("mjpeg", 160, 96), video
    bmpeg("-i", out, folder / "c.mp4")
    assert [f[0] for f in frames(folder / "c.mp4")] == [f[0] for f in frames(source)]


def refusals(folder):
    ffmpeg(*picture(), *JPEG, folder / "a.avi")
    bmpeg("-i", folder / "a.avi", "-c:v", "copy", folder / "x.mp4", reject="bmpeg:")
    bmpeg("-i", folder / "a.avi", "-c:v", "mjpeg", "-q:v", "40", folder / "x.avi", reject="bmpeg:")
    bmpeg("-i", folder / "a.avi", "-c:v", "mjpeg", folder / "x.mp4", reject="bmpeg:")


def damaged(folder):
    source, bad, out = folder / "a.mov", folder / "bad.mov", folder / "x.mp4"
    ffmpeg(*picture(seconds="0.3"), *JPEG, source)
    size = source.stat().st_size
    codes = [survives(bad, out, "-qp", "30") for _ in damage(source, bad, 60, 1)]
    codes += [survives(bad, out, "-qp", "30") for _ in damage(source, bad, 100, 2, first=size - 900)]
    assert 0 < sum(codes), "no damaged file was refused"


if __name__ == "__main__":
    main([decoded, native, progressive, deep_samples, wider_chroma, gaps, encoded, filtered, refusals, damaged], __doc__)
