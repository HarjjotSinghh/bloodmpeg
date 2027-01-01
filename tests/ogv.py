"""Check Theora video from Ogg files against FFmpeg's own decoder.

Usage: python3 tests/ogv.py out/bmpeg [CHECK]
Needs ffmpeg with libtheora and libvorbis. Every picture must have the same pixels and the same time.
"""
import old_tools as t


def make(path, *options, size="160x96", rate="25", seconds="1.2", sound=()):
    t.ffmpeg(*t.picture(size, rate, seconds), *sound, "-pix_fmt", "yuv420p", "-c:v", "libtheora", *options, path)
    return path


def same(src, work, name):
    got = work / "got.y4m"
    got.unlink(missing_ok=True)
    t.bmpeg("-i", src, "-an", got)
    have, want = t.frames(got), t.frames(src)
    if len(want) < len(have):
        # FFmpeg leaves out pictures that repeat the one before; bmpeg shows them.
        want = [(at, [m for time, m in want if time <= at + 1][-1]) for at, _ in have]
    t.same_frames(have, want, name)


def check_quality(work):
    """Every tenth quality, low and high rates, short and long distances between intra pictures."""
    for options in (["-q:v", "0"], ["-q:v", "3"], ["-q:v", "7"], ["-q:v", "10"], ["-b:v", "60k"], ["-b:v", "900k"],
                    ["-q:v", "5", "-g", "1"], ["-q:v", "5", "-g", "4"], ["-q:v", "8", "-g", "200"]):
        same(make(work / "a.ogv", *options), work, options)


def check_sizes(work):
    """Sizes that are not whole macroblocks or superblocks, and small ones. FFmpeg reads none 16 wide."""
    for size in ("32x16", "18x34", "48x16", "32x80", "50x38", "98x130", "176x144", "322x242"):
        same(make(work / "a.ogv", "-q:v", "6", size=size, seconds="0.6"), work, size)


def check_motion(work):
    """Fast motion over the edges of the picture, still pictures, and a cut."""
    src = work / "a.ogv"
    films = {
        "fast": "testsrc2=size=160x96:rate=25:duration=1,scroll=h=0.09:v=0.13",
        "still": "smptebars=size=160x96:rate=25:duration=1",
        "zoom": "mandelbrot=size=160x96:rate=25,trim=duration=2",
        "cut": "testsrc2=size=160x96:rate=25:duration=1,negate=enable='gte(t,0.5)'",
        "noise": "color=gray:size=160x96:rate=25:duration=0.6,noise=alls=90:allf=t:all_seed=3",
    }
    for name, film in films.items():
        for quality in (2, 9):
            t.ffmpeg("-f", "lavfi", "-i", film, "-pix_fmt", "yuv420p", "-c:v", "libtheora", "-q:v", quality, src)
            same(src, work, (name, quality))


def check_rates(work):
    for rate in ("24", "30000/1001", "12.5", "60"):
        same(make(work / "a.ogv", "-q:v", "4", rate=rate), work, rate)


def check_sound(work):
    """Vorbis sound goes with the pictures; sound of another kind is refused unless it is left out."""
    src, out = make(work / "a.ogv", "-q:v", "5", "-c:a", "libvorbis", sound=t.TONE), work / "a.mp4"
    t.bmpeg("-i", src, out)
    kinds = {s["codec_type"]: s for s in t.streams(out)}
    assert kinds["video"]["codec_name"] == "h264" and kinds["audio"]["codec_name"] == "aac", kinds
    assert int(kinds["video"]["nb_frames"]) == 30 and abs(float(kinds["audio"]["duration"]) - 1.2) < 0.03, kinds
    rate, channels, got = t.ffmpeg_samples(out, work)
    want = t.ffmpeg_samples(src, work)[2]
    count = min(len(got), len(want))
    error = sum((a - b) ** 2 for a, b in zip(got[:count], want[:count])) / count
    power = sum(b * b for b in want[:count]) / count
    assert rate == 48000 and channels == 1 and error < power / 100, (rate, channels, error, power)
    src = make(work / "b.ogv", "-q:v", "5", "-c:a", "flac", sound=t.TONE)
    t.bmpeg("-i", src, work / "b.mp4", reject="-an")
    same(src, work, "with FLAC sound")


def check_window(work):
    """`-ss` and `-t` give the pictures FFmpeg gives."""
    src = make(work / "a.ogv", "-q:v", "6", "-g", "8")
    whole = t.frames(src)
    got = work / "w.y4m"
    t.bmpeg("-i", src, "-ss", "0.4", "-t", "0.4", "-an", got)
    assert [m for _, m in t.frames(got)] == [m for _, m in whole[10:20]]


def check_damage(work):
    src, bad, out = make(work / "a.ogv", "-q:v", "5", size="64x48", seconds="0.5"), work / "bad.ogv", work / "o.y4m"
    for _ in t.damage(src, bad, 60, 3):
        t.survives(bad, out, "-an")
    data = src.read_bytes()
    for part in range(1, 12):
        bad.write_bytes(data[:len(data) * part // 12])
        assert t.survives(bad, out, "-an") == 1, part
    for text in (b"", b"OggS", b"not a video"):
        bad.write_bytes(text)
        t.bmpeg("-i", bad, "-an", out, reject="")
    t.bmpeg("-i", src, "-c", "copy", work / "c.mp4", reject="copy")
    t.ffmpeg(*t.TONE, "-c:a", "libvorbis", "-f", "ogg", bad)
    t.bmpeg("-i", bad, "-an", out, reject="no Theora stream")
    for layout in ("yuv422p", "yuv444p"):
        t.ffmpeg(*t.picture(seconds="0.2"), "-pix_fmt", layout, "-c:v", "libtheora", bad)
        t.bmpeg("-i", bad, "-an", out, reject="4:2:0")


t.main([check_quality, check_sizes, check_motion, check_rates, check_sound, check_window, check_damage], __doc__)
