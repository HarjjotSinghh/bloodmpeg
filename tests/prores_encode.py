"""Check ProRes 422 output against FFmpeg.

Usage: python3 tests/prores_encode.py /absolute/path/to/bmpeg [CHECK]

FFmpeg has to read every file without a word, and to decode the same samples as bmpeg's own decoder,
which is exact against FFmpeg. The error against the source has to be within 1 dB of prores_ks, in
a file that is not larger than 1.1 times its file.
"""
import re
import subprocess

from old_tools import TONE, bmpeg, command, ffmpeg, main, picture, streams

TAGS = {"0": "apco", "1": "apcs", "2": "apcn", "3": "apch"}
# Bits that prores_ks gives each macroblock of a small picture.
BUDGETS = {"0": 300, "1": 720, "2": 1050, "3": 1566}
H264 = ["-c:v", "libx264", "-qp", "4", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-bf", "0"]


def quiet(path, *more):
    """FFmpeg decodes all of the file and says nothing, not even a warning."""
    done = subprocess.run(["ffmpeg", "-nostdin", "-v", "warning", "-i", str(path), *more, "-f", "null", "-"],
                          capture_output=True, text=True, timeout=240)
    # It says this about the maker's name in any MOV file that it reads, its own files too.
    said = [line for line in done.stderr.splitlines() if "Discarding stream metadata 'vendor_id'" not in line]
    assert done.returncode == 0 and not said, (path.name, said[-5:])


def deep(path, *flags, video="null"):
    return ffmpeg(*flags, "-i", path, "-map", "0:v:0", "-vf", video, "-fps_mode", "passthrough", "-pix_fmt", "yuv422p10le",
                  "-f", "rawvideo", "-")


def psnr(path, source):
    """PSNR in dB of all three planes against `source`, both as 10-bit 4:2:2."""
    graph = "[0:v]format=yuv422p10le,settb=1/1000,setpts=N[a];[1:v]format=yuv422p10le,settb=1/1000,setpts=N[b];[a][b]psnr"
    done = subprocess.run(["ffmpeg", "-nostdin", "-i", str(path), "-i", str(source), "-lavfi", graph, "-f", "null", "-"],
                          capture_output=True, text=True, timeout=240)
    return float(re.search(r"PSNR .*average:([\d.]+|inf)", done.stderr).group(1))


def same_decoders(folder, path):
    """bmpeg's decoder and FFmpeg's give the same samples."""
    out = folder / "own.y4m"
    out.unlink(missing_ok=True)
    bmpeg("-i", path, "-pix_fmt", "yuv422p10le", out)
    got, want = deep(out), deep(path, "-cpuflags", "0")
    assert want and got == want, (path.name, "decoders differ", len(got), len(want))


def times(path):
    text = command("ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time,dts_time,flags",
                   "-of", "csv=p=0", path).decode()
    return [line.split(",") for line in text.splitlines()]


def make(folder, *args, name="out.mov"):
    out = folder / name
    out.unlink(missing_ok=True)
    bmpeg(*args, out)
    quiet(out)
    return out


def profiles(folder):
    source = folder / "a.mp4"
    for size in ("160x96", "322x242", "176x120"):
        ffmpeg(*picture(size, seconds="0.4"), *H264, source)
        for n, names in (("0", "proxy"), ("1", "lt"), ("2", "standard"), ("3", "hq")):
            out = make(folder, "-i", source, "-c:v", "prores_ks", "-profile:v", n)
            video = streams(out)[0]
            assert (video["codec_name"], video["codec_tag_string"], video["pix_fmt"]) == ("prores", TAGS[n], "yuv422p10le"), video
            assert f'{video["width"]}x{video["height"]}' == size and video["nb_frames"] == "10", video
            assert video["avg_frame_rate"] == "25/1" and float(video["start_time"]) == 0, video
            same_decoders(folder, out)
            named = make(folder, "-i", source, "-profile:v", names, "-c:v", "prores", name="named.mov")
            assert named.read_bytes() == out.read_bytes(), (n, names)


def default_profiles(folder):
    source = folder / "a.mp4"
    ffmpeg(*picture(seconds="0.2"), *H264, source)
    for codec in ("prores", "prores_ks"):
        theirs = folder / "theirs.mov"
        ffmpeg("-i", source, "-c:v", codec, "-pix_fmt", "yuv422p10le", theirs)
        ours = make(folder, "-i", source, "-c:v", codec)
        assert streams(ours)[0]["codec_tag_string"] == streams(theirs)[0]["codec_tag_string"], codec


def quality(folder):
    source = folder / "a.mp4"
    for clip in (picture("640x360", seconds="0.4"), ["-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=0.4"],
                 ["-f", "lavfi", "-i", "mandelbrot=size=640x360:rate=25", "-t", "0.4"]):
        ffmpeg(*clip, *H264, source)
        for n in TAGS:
            theirs = folder / "theirs.mov"
            ffmpeg("-i", source, "-c:v", "prores_ks", "-profile:v", n, "-pix_fmt", "yuv422p10le", theirs)
            ours = make(folder, "-i", source, "-c:v", "prores_ks", "-profile:v", n)
            sizes = ours.stat().st_size, theirs.stat().st_size
            quality = psnr(ours, source), psnr(theirs, source)
            print(f"     {clip[3][:20]} {TAGS[n]}: {sizes[0]} bytes {quality[0]:.2f} dB, prores_ks {sizes[1]} bytes {quality[1]:.2f} dB")
            # prores_ks leaves a part of its budget unused on easy pictures. The
            # budget is for slices: 4 KB more hold ten frame headers and the MOV index.
            budget = 10 * 40 * 23 * BUDGETS[n] // 8 + 4096
            assert sizes[0] <= max(sizes[1] * 1.1, budget) and quality[0] >= quality[1] - 1, (n, sizes, quality)


def deep_sources(folder):
    """10-bit ProRes and HEVC keep their ten bits."""
    a, b = folder / "a.mov", folder / "b.mp4"
    clip = ["-f", "lavfi", "-i", "gradients=size=320x180:rate=25:duration=0.4:seed=3:speed=0.02"]
    ffmpeg(*clip, *TONE, "-t", "0.4", "-c:v", "prores_ks", "-profile:v", "3", "-pix_fmt", "yuv422p10le", "-c:a", "aac", a)
    ffmpeg(*clip, "-c:v", "libx265", "-x265-params", "log-level=none:qp=6:bframes=2", "-pix_fmt", "yuv420p10le", "-tag:v", "hvc1", b)
    for source, floor in ((a, 50), (b, 48)):
        for sound in ([], ["-an"], ["-c:a", "pcm_s16le"]):
            out = make(folder, "-i", source, "-c:v", "prores", "-profile:v", "3", *sound)
            assert psnr(out, source) > floor, (source.name, psnr(out, source))
            assert [t[0] for t in times(out)] == [f"{i * 0.04:.6f}" for i in range(10)], times(out)
        # Samples that 8 bits cannot hold.
        values = memoryview(deep(out)).cast("H")
        assert len({v & 3 for v in values[:20000]}) == 4, source.name
    out = make(folder, "-ss", "0.12", "-i", b, "-t", "0.2", "-c:v", "prores")
    assert len(times(out)) == 5, times(out)
    assert psnr(out, b) < 60


def interlaced(folder):
    source = folder / "a.mov"
    for order in ("tff", "bff"):
        ffmpeg("-f", "lavfi", "-i", f"testsrc2=size=176x120:rate=50:duration=0.4,setfield={order}", "-c:v", "prores_ks",
               "-flags", "+ildct", "-pix_fmt", "yuv422p10le", source)
        out = make(folder, "-i", source, "-c:v", "prores_ks")
        same_decoders(folder, out)
        assert psnr(out, source) > 44, (order, psnr(out, source))
        got = command("ffprobe", "-v", "error", "-show_entries", "frame=interlaced_frame,top_field_first", "-of", "csv=p=0", out).decode()
        assert set(got.split()) == {"1,1" if order == "tff" else "1,0"}, (order, got[:40])


def colours(folder):
    source = folder / "a.mp4"
    known = "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709"
    ffmpeg(*picture(seconds="0.2"), "-vf", known, *H264, source)
    video = streams(make(folder, "-i", source, "-c:v", "prores"))[0]
    assert [video.get(k) for k in ("color_primaries", "color_transfer", "color_space")] == ["bt709"] * 3, video
    data = (folder / "out.mov").read_bytes()
    assert b"colrnclc\0\1\0\1\0\1" in data
    assert b"icpf\0\x94\0\0bmpg" in data
    assert b"icpf\0\x94\0\0apl0" in make(folder, "-i", source, "-c:v", "prores", "-vendor", "apl0").read_bytes()
    ffmpeg(*picture(seconds="0.2"), *H264, source)
    video = streams(make(folder, "-i", source, "-c:v", "prores"))[0]
    assert not {"color_primaries", "color_transfer", "color_space"} & set(video), video


def sound(folder):
    source = folder / "a.mp4"
    ffmpeg(*picture(), *TONE, *H264, "-c:a", "aac", "-ac", "2", source)
    want = ffmpeg("-i", source, "-map", "0:a", "-f", "s16le", "-")
    for codec, tag, wide in (("pcm_s16le", "sowt", "s16le"), ("pcm_s24le", "in24", "s24le")):
        out = make(folder, "-i", source, "-c:v", "prores_ks", "-c:a", codec)
        audio = streams(out)[1]
        assert (audio["codec_name"], audio["codec_tag_string"], audio["channels"], audio["sample_rate"]) == (codec, tag, 2, "48000"), audio
        got = ffmpeg("-i", out, "-map", "0:a", "-f", "s16le", "-")
        assert abs(len(got) - len(want)) <= 4096, (codec, len(got), len(want))
        a, b = memoryview(got).cast("h"), memoryview(want).cast("h")
        assert max(abs(x - y) for x, y in zip(a, b)) <= 2, codec
        assert abs(float(streams(out)[0]["duration"]) - 1.2) < 0.001
    for codec in ([], ["-c:a", "aac", "-b:a", "96k"], ["-c:a", "copy"]):
        out = make(folder, "-i", source, "-c:v", "prores", *codec)
        assert [s["codec_name"] for s in streams(out)] == ["prores", "aac"], codec
    out = make(folder, "-i", source, "-c:v", "prores", "-an")
    assert len(streams(out)) == 1
    tone = folder / "tone.wav"
    ffmpeg("-f", "lavfi", "-i", "sine=duration=0.6:sample_rate=48000", "-c:a", "pcm_s16le", tone)
    out = make(folder, "-i", source, "-i", tone, "-map", "0:v", "-map", "1:a", "-shortest", "-c:v", "prores", "-c:a", "pcm_s16le")
    assert ffmpeg("-i", out, "-map", "0:a", "-f", "s16le", "-") == ffmpeg("-i", tone, "-f", "s16le", "-")
    assert len(times(out)) == 15, len(times(out))


def edits(folder):
    source = folder / "a.mp4"
    ffmpeg(*picture("320x180"), *TONE, *H264, "-c:a", "aac", source)
    out = make(folder, "-ss", "0.4", "-i", source, "-t", "0.4", "-vf", "scale=160:90,hflip", "-c:v", "prores", "-c:a", "pcm_s16le")
    assert len(times(out)) == 10 and streams(out)[0]["width"] == 160
    out = make(folder, "-i", source, "-frames:v", "3", "-c:v", "prores", "-c:a", "pcm_s16le")
    assert len(times(out)) == 3 and abs(float(streams(out)[1]["duration"]) - 0.12) < 0.001
    out = make(folder, "-i", source, "-r", "30", "-c:v", "prores", "-metadata", "title=Leaf")
    assert streams(out)[0]["avg_frame_rate"] == "30/1"
    assert b"Leaf" in out.read_bytes()


def refusals(folder):
    source, out = folder / "a.mp4", folder / "out.mov"
    ffmpeg(*picture(seconds="0.2"), *H264, source)
    base = ["-i", source, "-c:v", "prores"]
    for more, text in (
            (["-profile:v", "4"], "4:2:2 profiles"), (["-profile:v", "4444"], "4:2:2 profiles"),
            (["-profile:v", "high"], "does not take the options of H.264"), (["-crf", "20"], "does not take the options of H.264"),
            (["-b:v", "5M"], "takes only -profile:v"), (["-g", "12"], "takes only -profile:v"), (["-bf", "2"], "takes only -profile:v"),
            (["-pix_fmt", "yuv420p"], "yuv422p10le"), (["-c:a", "mp3"], "takes -c:a"), (["-vendor", "abc"], "four letters"),
            (["-movflags", "frag_keyframe+empty_moov"], "-movflags"), (["-c:a", "pcm_s16le", "-an"], "video-only"),
            (["-profile:v", "2", "-profile:v", "3"], "repeated"), (["-c:v", "prores_ks"], "-c:v")):
        bmpeg(*base, *more, out, reject=text)
        assert not out.exists()
    for name in ("out.mp4", "out.mkv", "out.avi", "out.ts"):
        bmpeg(*base, folder / name, reject="ProRes video goes to MOV output")
    bmpeg("-i", source, "-c:v", "libx264", "-profile:v", "hq", out, reject="needs -c:v prores")
    broken = folder / "broken.mp4"
    broken.write_bytes(source.read_bytes()[:900])
    bmpeg("-i", broken, "-c:v", "prores", out, reject="")
    assert not out.exists()


if __name__ == "__main__":
    main([profiles, default_profiles, quality, deep_sources, interlaced, colours, sound, edits, refusals], __doc__)
