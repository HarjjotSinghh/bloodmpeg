"""Check the ProRes 422 decoder against FFmpeg.

Usage: python3 tests/prores.py /absolute/path/to/bmpeg [CHECK]

The 10-bit 4:2:2 samples that go to a Y4M file have to be identical to those of FFmpeg's decoder run
with `-cpuflags 0`. FFmpeg's SSE transform rounds the same way unless it overflows, which noise at a
coarse quantizer can cause, so default flags are checked with an ordinary picture. As 8-bit 4:2:0
the luma has to be identical to what FFmpeg's scaler makes. Chroma is the average of two lines where
FFmpeg uses a bicubic filter, so it only has to be close.
"""
from old_tools import (TONE, bmpeg, damage, difference, ffmpeg, frames, main, picture, raw, streams, survives)

PLAIN = ["-cpuflags", "0"]


def profile(n, *more):
    return ["-c:v", "prores_ks", "-profile:v", n, "-vendor", "apl0", "-pix_fmt", "yuv422p10le", *more]


def deep(path, *flags):
    return ffmpeg(*flags, "-i", path, "-map", "0:v:0", "-fps_mode", "passthrough", "-pix_fmt", "yuv422p10le", "-f", "rawvideo", "-")


def wide(folder, source, name, flags=PLAIN):
    out = folder / "wide.y4m"
    out.unlink(missing_ok=True)
    bmpeg("-i", source, "-pix_fmt", "yuv422p10le", out)
    got, want = deep(out), deep(source, *flags)
    assert want and len(got) == len(want), (name, len(got), len(want))
    assert got == want, (name, "samples differ")


def profiles(folder):
    source = folder / "a.mov"
    for n in ("0", "1", "2", "3"):
        for size in ("160x96", "176x144", "322x242"):
            ffmpeg(*picture(size, seconds="0.3"), *profile(n), source)
            wide(folder, source, (n, size))
    for encoder in ("prores", "prores_aw"):
        ffmpeg(*picture("208x120", seconds="0.3"), "-c:v", encoder, "-profile:v", "3", "-pix_fmt", "yuv422p10le", source)
        wide(folder, source, encoder)


def default_flags(folder):
    source = folder / "a.mov"
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x192:rate=25:duration=0.4", *profile("2"), source)
    wide(folder, source, "default flags", [])


def interlaced(folder):
    source = folder / "a.mov"
    for order in ("tff", "bff"):
        for size in ("160x96", "176x120"):
            ffmpeg("-f", "lavfi", "-i", f"testsrc2=size={size}:rate=50:duration=0.4,noise=alls=16:allf=t:all_seed=7,setfield={order}",
                   *profile("2", "-flags", "+ildct"), source)
            wide(folder, source, (order, size))


def quantizers(folder):
    """Coarse and fine quantizers with every size of number in the code tables."""
    source = folder / "a.mov"
    for bits in ("200", "1000", "8000"):
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x96:rate=25:duration=0.3,noise=alls=80:allf=t:all_seed=3",
               *profile("3", "-bits_per_mb", bits), source)
        wide(folder, source, bits)


def small(folder):
    """8-bit 4:2:0 for the encoders."""
    source, out = folder / "a.mov", folder / "a.y4m"
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x96:rate=25:duration=0.4", *profile("3"), source)
    bmpeg("-i", source, out)
    got, want = raw(out), raw(source)
    whole, luma = 160 * 96 * 3 // 2, 160 * 96
    assert len(got) == len(want) == whole * 10, (len(got), len(want))
    for at in range(0, len(got), whole):
        assert got[at:at + luma] == want[at:at + luma], "luma"
        _, square = difference(got[at + luma:at + whole], want[at + luma:at + whole])
        assert square < 60, ("chroma", square)


def converted(folder):
    source, out = folder / "a.mov", folder / "a.mp4"
    ffmpeg(*picture("320x192", rate="30000/1001"), *TONE, "-map", "0:v", "-map", "1:a", *profile("1"), "-c:a", "pcm_s16le", source)
    bmpeg("-i", source, "-vf", "scale=160:96", "-crf", "20", out)
    kinds = [(s["codec_name"], s.get("width")) for s in streams(out)]
    assert kinds == [("h264", 160), ("aac", None)], kinds
    got, want = frames(out), frames(source)
    assert len(got) == len(want)
    assert all(abs(a[0] - b[0]) <= 1.01 for a, b in zip(got, want)), (got[:3], want[:3])


def refusals(folder):
    ffmpeg(*picture(seconds="0.2"), "-c:v", "prores_ks", "-profile:v", "4", "-pix_fmt", "yuv444p10le", folder / "four.mov")
    bmpeg("-i", folder / "four.mov", folder / "x.mp4", reject="ProRes 4444 is not supported")
    ffmpeg(*picture(seconds="0.2"), *profile("2"), folder / "a.mov")
    bmpeg("-i", folder / "a.mov", "-c:v", "copy", folder / "x.mp4", reject="bmpeg:")
    bmpeg("-i", folder / "a.mov", "-pix_fmt", "yuv422p10le", folder / "x.mp4", reject="Y4M")
    bmpeg("-i", folder / "a.mov", "-pix_fmt", "yuv444p", folder / "x.y4m", reject="-pix_fmt")
    ffmpeg(*picture(seconds="0.2"), "-c:v", "libx264", "-pix_fmt", "yuv420p", folder / "h.mov")
    bmpeg("-i", folder / "h.mov", "-pix_fmt", "yuv422p10le", folder / "x.y4m", reject="needs ProRes")


def damaged(folder):
    source, bad, out = folder / "a.mov", folder / "bad.mov", folder / "x.mp4"
    ffmpeg(*picture(seconds="0.1"), *profile("0"), source)
    codes = [survives(bad, out, "-qp", "30") for _ in damage(source, bad, 80, 1)]
    codes += [survives(bad, out, "-qp", "30") for _ in damage(source, bad, 60, 2, last=600)]
    assert 0 < sum(codes), "no damaged file was refused"


if __name__ == "__main__":
    main([profiles, default_flags, interlaced, quantizers, small, converted, refusals, damaged], __doc__)
