"""Check MPEG-4 Part 2 output against FFmpeg.

Usage: python3 tests/mpeg4_encode.py /absolute/path/to/bmpeg [CHECK]

FFmpeg has to read every file without a word, and to decode the same pictures as bmpeg's own decoder
within the freedom that the standard gives to the inverse transform. The size is compared with that of
FFmpeg's own encoder at the same PSNR.
"""
import math
import re
import subprocess

from old_tools import TONE, bmpeg, command, difference, ffmpeg, main, picture, streams

H264 = ["-c:v", "libx264", "-qp", "4", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-bf", "0"]


def quiet(path):
    """FFmpeg decodes all of the file and says nothing, not even a warning."""
    # With more threads than rows of macroblocks it warns about its own number of threads.
    done = subprocess.run(["ffmpeg", "-nostdin", "-v", "warning", "-threads", "1", "-i", str(path), "-f", "null", "-"],
                          capture_output=True, text=True, timeout=240)
    # It says this about its own files too: raw streams, MOV files, and AVI files with sound.
    usual = ("Estimating duration from bitrate", "Discarding stream metadata 'vendor_id'", "Guessed Channel Layout")
    said = [line for line in done.stderr.splitlines() if not any(text in line for text in usual)]
    assert done.returncode == 0 and not said, (path.name, said[:5])


def make(folder, name, *args):
    out = folder / name
    out.unlink(missing_ok=True)
    bmpeg(*args, out)
    quiet(out)
    return out


def raw(path):
    return ffmpeg("-i", path, "-map", "0:v:0", "-fps_mode", "passthrough", "-pix_fmt", "yuv420p", "-f", "rawvideo", "-")


def psnr(path, source):
    graph = "[0:v]settb=1/1000,setpts=N[a];[1:v]settb=1/1000,setpts=N[b];[a][b]psnr"
    done = subprocess.run(["ffmpeg", "-nostdin", "-i", str(path), "-i", str(source), "-lavfi", graph, "-f", "null", "-"],
                          capture_output=True, text=True, timeout=240)
    return float(re.search(r"PSNR .*average:([\d.]+|inf)", done.stderr).group(1))


def packets(path):
    """[(decoding time, time, size, key)] of the video in seconds and bytes."""
    text = command("ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time,dts_time,size,flags",
                   "-of", "csv=p=0", path).decode()
    rows = [line.strip(",").split(",") for line in text.splitlines()]
    return [(float(d) if d != "N/A" else None, float(p) if p != "N/A" else None, int(s), "K" in f) for p, d, s, f in rows]


def kinds(path):
    """The picture types in the order in which they are shown."""
    text = command("ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "frame=pict_type", "-of", "csv=p=0", path)
    return "".join(text.decode().replace(",", "").split())


def same_pictures(folder, path):
    """bmpeg's decoder and FFmpeg's agree. bmpeg does not read these videos from Matroska or MPEG-TS."""
    if path.suffix in (".mkv", ".ts"):
        return
    own = folder / "own.y4m"
    own.unlink(missing_ok=True)
    bmpeg("-i", path, own)
    worst, error = difference(raw(own), raw(path))
    assert worst <= 2 and error < 0.05, (path.name, worst, error)


def rate_curve(files, source):
    return sorted((psnr(path, source), math.log(sum(p[2] for p in packets(path)))) for path in files)


def extra_size(ours, theirs):
    """How much larger our files are at the same PSNR, as a mean over the range that both curves cover."""
    def at(curve, x):
        for (x0, y0), (x1, y1) in zip(curve, curve[1:]):
            if x0 <= x <= x1:
                return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
        raise AssertionError((curve, x))
    low, high = max(ours[0][0], theirs[0][0]), min(ours[-1][0], theirs[-1][0])
    assert high > low, (ours, theirs)
    points = [low + (high - low) * (i + 0.5) / 50 for i in range(50)]
    return math.exp(sum(at(ours, x) - at(theirs, x) for x in points) / 50) - 1


def compare(folder, codec, name, limit, *flags):
    """Compares the sizes at four quantizers with those of FFmpeg's encoder."""
    source = folder / "a.mp4"
    for clip in (picture("640x360", seconds="1"), ["-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=1"],
                 ["-f", "lavfi", "-i", "mandelbrot=size=640x360:rate=25", "-t", "1"]):
        ffmpeg(*clip, *H264, source)
        ours, theirs = [], []
        for q in ("2", "4", "8", "16"):
            ours.append(make(folder, f"ours{q}_{name}", "-i", source, "-c:v", codec, "-q:v", q, *flags))
            theirs.append(folder / f"theirs{q}_{name}")
            ffmpeg("-i", source, "-c:v", codec, "-q:v", q, *flags, theirs[-1])
        more = extra_size(rate_curve(ours, source), rate_curve(theirs, source))
        print(f"     {codec} {' '.join(flags)} {clip[3][:20]}: {more:+.1%} bytes at the same PSNR")
        assert more < limit, (codec, clip[3], more)


def containers(folder):
    source = folder / "a.mp4"
    ffmpeg(*picture(), *TONE, *H264, "-c:a", "aac", "-shortest", source)
    for name, sound in (("a_.mp4", "aac"), ("a.mov", "aac"), ("a.mkv", "aac"), ("a.avi", "pcm_s16le")):
        for bframes in ("0", "2"):
            out = make(folder, name, "-i", source, "-c:v", "mpeg4", "-q:v", "3", "-bf", bframes, "-g", "12")
            video, audio = streams(out)
            assert (video["codec_name"], video["width"], video["height"], video["pix_fmt"]) == ("mpeg4", 160, 96, "yuv420p"), video
            assert audio["codec_name"] == sound, audio
            assert video["avg_frame_rate"] == "25/1", video["avg_frame_rate"]
            same_pictures(folder, out)
            assert len(raw(out)) == 30 * 160 * 96 * 3 // 2, name
            assert psnr(out, source) > 36, (name, psnr(out, source))
            types = kinds(out)
            assert ("B" in types) == (bframes == "2") and [i for i, t in enumerate(types) if t == "I"][:2] in ([0, 12], [0, 10]), types
            if name != "a.avi":
                times = sorted(p[1] for p in packets(out))
                assert all(abs(t - times[0] - i * 0.04) < 0.0011 for i, t in enumerate(times)), times
    out = make(folder, "a.avi", "-i", source, "-c:v", "libxvid", "-q:v", "3", "-c:a", "mp3", "-b:a", "128k")
    assert [s["codec_name"] for s in streams(out)] == ["mpeg4", "mp3"]
    for name in ("a_.mp4", "a.mov"):
        assert streams(make(folder, name, "-i", source, "-c:v", "mpeg4", "-an"))[0]["codec_tag_string"] == "mp4v"


def shapes(folder):
    source = folder / "a.mp4"
    for size, rate in (("162x90", "30"), ("66x50", "30000/1001"), ("16x16", "24"), ("720x406", "60")):
        ffmpeg(*picture(size, rate, "0.3"), *H264, source)
        out = make(folder, "out.mp4", "-i", source, "-c:v", "mpeg4", "-q:v", "2", "-bf", "1")
        video = streams(out)[0]
        assert f'{video["width"]}x{video["height"]}' == size, video
        same_pictures(folder, out)
        assert psnr(out, source) > 36, (size, psnr(out, source))
        for q in ("1", "31"):
            same_pictures(folder, make(folder, "out.avi", "-i", source, "-c:v", "mpeg4", "-q:v", q, "-bf", "2"))


def bitrate(folder):
    source = folder / "a.mp4"
    ffmpeg(*picture("640x360", seconds="4"), *H264, source)
    for want in (800000, 2500000):
        for bframes in ("0", "2"):
            out = make(folder, "out.mp4", "-i", source, "-c:v", "mpeg4", "-b:v", str(want), "-bf", bframes)
            got = sum(p[2] for p in packets(out)) * 8 / 4
            print(f"     asked {want}, got {got:.0f}")
            assert 0.85 * want < got < 1.15 * want, (want, got)


def quality(folder):
    compare(folder, "mpeg4", "x.mp4", 0.10, "-g", "12", "-bf", "0")
    compare(folder, "mpeg4", "x.mp4", 0.10, "-g", "12", "-bf", "2")


def edits(folder):
    source = folder / "a.mp4"
    ffmpeg(*picture("320x180"), *TONE, *H264, "-c:a", "aac", source)
    out = make(folder, "out.mp4", "-ss", "0.4", "-i", source, "-t", "0.4", "-vf", "scale=160:90,hflip", "-c:v", "mpeg4", "-q:v", "3")
    assert len(packets(out)) == 10 and streams(out)[0]["width"] == 160
    for name in ("out.avi", "out.mkv"):
        assert len(packets(make(folder, name, "-i", source, "-frames:v", "7", "-c:v", "mpeg4", "-q:v", "3", "-bf", "2"))) == 7


def pcm_in_mp4(folder):
    """FFmpeg accepts integer PCM next to MPEG-4 Part 2 in MP4."""
    source = folder / "a.mp4"
    ffmpeg(*picture(seconds="0.2"), *TONE, *H264, "-c:a", "aac", source)
    args = ["-i", source, "-c:v", "mpeg4", "-c:a", "pcm_s16le"]
    ref = folder / "ref.mp4"
    ffmpeg(*args, ref)
    out = make(folder, "out.mp4", *args)
    for path in (ref, out):
        assert [s["codec_name"] for s in streams(path)] == ["mpeg4", "pcm_s16le"]
    assert len(raw(out)) == len(raw(ref)) == 5 * 160 * 96 * 3 // 2
    same_pictures(folder, out)
    a, b = [memoryview(ffmpeg("-i", path, "-f", "s16le", "-")).cast("h") for path in (out, ref)]
    assert len(a) == len(b) == 57600
    assert max(abs(x - y) for x, y in zip(a, b)) <= 1


def refusals(folder):
    source, out = folder / "a.mp4", folder / "out.mp4"
    ffmpeg(*picture(seconds="0.2"), *TONE, *H264, "-c:a", "aac", source)
    base = ["-i", source, "-c:v", "mpeg4"]
    for more, text in (
            (["-crf", "20"], "does not take the options of H.264"), (["-q:v", "3", "-b:v", "1M"], "either -q:v or -b:v"),
            (["-q:v", "0"], ""), (["-q:v", "32"], ""), (["-g", "601"], "-g"), (["-bf", "17"], ""),
            (["-pix_fmt", "yuv422p10le"], "yuv420p"), (["-profile:v", "3"], "need ProRes"), (["-maxrate", "1M"], "-b:v"),
            (["-c:a", "pcm_f32le"], "takes -c:a"), (["-movflags", "rtphint"], "-movflags")):
        bmpeg(*base, *more, out, reject=text)
        assert not out.exists()
    for name in ("out.ts", "out.webm", "out.mpg", "out.m2v"):
        bmpeg(*base, folder / name, reject="MPEG-4 Part 2 video goes to")
    broken = folder / "broken.mp4"
    broken.write_bytes(source.read_bytes()[:900])
    bmpeg("-i", broken, "-c:v", "mpeg4", out, reject="")
    assert not out.exists()


if __name__ == "__main__":
    main([containers, shapes, bitrate, quality, edits, pcm_in_mp4, refusals], __doc__)
