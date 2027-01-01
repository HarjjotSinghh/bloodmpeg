"""Check MPEG-2 and MPEG-1 video output against FFmpeg.

Usage: python3 tests/mpeg2_encode.py /absolute/path/to/bmpeg [CHECK]

The streams go to bare files, transport streams, program streams and Matroska. FFmpeg has to read
every file without a word, and to decode the same pictures as bmpeg's own decoder within the freedom
that the standard gives to the inverse transform.
"""
from mpeg4_encode import H264, compare, kinds, make, packets, psnr, raw, same_pictures
from old_tools import TONE, bmpeg, ffmpeg, main, picture, streams

CODECS = {"mpeg2video": "m2v", "mpeg1video": "m1v"}
RATES = {"24": 2, "30000/1001": 4, "30": 5, "60": 8}


def containers(folder):
    source = folder / "a.mp4"
    ffmpeg(*picture("176x120"), *TONE, *H264, "-c:a", "aac", "-shortest", source)
    for codec, bare in CODECS.items():
        for name, sound in ((f"a.{bare}", None), ("a.ts", "aac"), ("a.mpg", "mp3"), ("a.mkv", "aac")):
            for bframes in ("0", "2"):
                out = make(folder, name, "-i", source, "-c:v", codec, "-q:v", "3", "-bf", bframes, "-g", "12")
                found = streams(out)
                video = next(s for s in found if s["codec_type"] == "video")
                assert (video["codec_name"], video["width"], video["height"], video["pix_fmt"]) == (codec, 176, 120, "yuv420p"), video
                # FFmpeg's guess for MPEG-1 depends on the container, so its own file is the measure.
                own = folder / f"own_{name}"
                ffmpeg("-i", source, "-c:v", codec, "-bf", bframes, "-g", "12", "-an", own)
                assert video["r_frame_rate"] == streams(own)[0]["r_frame_rate"], (name, bframes, video)
                assert [s["codec_name"] for s in found if s["codec_type"] == "audio"] == ([sound] if sound else []), found
                assert len(raw(out)) == 30 * 176 * 120 * 3 // 2, name
                assert psnr(out, source) > 36, (name, psnr(out, source))
                types = kinds(out)
                assert ("B" in types) == (bframes == "2") and types[0] == "I", types
                if name != "a.mpg":
                    same_pictures(folder, out)
                if sound:
                    times = sorted(p[1] for p in packets(out))
                    assert all(abs(t - times[0] - i * 0.04) < 0.0011 for i, t in enumerate(times)), (name, times)
    out = make(folder, "a.ts", "-i", source, "-c:v", "mpeg2video", "-q:v", "3", "-c:a", "mp3")
    assert [s["codec_name"] for s in streams(out)] == ["mpeg2video", "mp3"]


def together(folder):
    """The sound of a stream is in step with its pictures: a click falls on the picture that turns white."""
    source = folder / "a.mp4"
    ffmpeg("-f", "lavfi", "-i", "color=black:size=160x96:rate=25:duration=2,geq=lum='if(eq(N,25),235,16)':cb=128:cr=128",
           "-f", "lavfi", "-i", "aevalsrc='if(between(t,1,1.02),0.8*sin(2*PI*1000*t),0)':s=48000:d=2", *H264, "-c:a", "aac", source)
    for name in ("a.ts", "a.mpg", "a.mkv"):
        out = make(folder, name, "-i", source, "-c:v", "mpeg2video", "-q:v", "3", "-bf", "2")
        clip = folder / "clip.nut"
        ffmpeg("-i", out, "-c:v", "rawvideo", "-c:a", "pcm_s16le", "-af", "aresample=async=1:first_pts=0", "-copyts", "-start_at_zero", clip)
        size = 160 * 96 * 3 // 2
        shown = raw(clip)
        white = max(range(len(shown) // size), key=lambda i: shown[i * size + 5000])
        sound = memoryview(ffmpeg("-i", clip, "-f", "s16le", "-ac", "1", "-")).cast("h")
        first = next(i for i, x in enumerate(sound) if abs(x) > 8000) / 48000
        times = sorted(p[1] for p in packets(clip))
        print(f"     {name}: picture {times[white]:.3f}, sound {first:.3f}")
        assert abs(times[white] - first) < 0.03, (name, times[white], first)


def shapes(folder):
    source = folder / "a.mp4"
    for size, rate in (("162x90", "30"), ("66x50", "30000/1001"), ("16x16", "24"), ("720x406", "60")):
        ffmpeg(*picture(size, rate, "0.3"), *H264, source)
        for codec, bare in CODECS.items():
            out = make(folder, f"out.{bare}", "-i", source, "-c:v", codec, "-q:v", "2", "-bf", "1")
            video = streams(out)[0]
            assert f'{video["width"]}x{video["height"]}' == size, video
            # FFmpeg guesses the rate of short MPEG-1 streams, so the code in the sequence header counts.
            assert out.read_bytes()[7] & 15 == RATES[rate], (codec, rate)
            same_pictures(folder, out)
            for q in ("1", "31"):
                same_pictures(folder, make(folder, f"out.{bare}", "-i", source, "-c:v", codec, "-q:v", q, "-bf", "2"))


def buffer(folder):
    """A decoder with the buffer that was asked for never runs empty at the peak rate."""
    source = folder / "a.mp4"
    ffmpeg(*picture("640x360", seconds="4"), *H264, source)
    for codec, bare in CODECS.items():
        for want, most, size in ((1500000, 2000000, 1000000), (4000000, 4000000, 1835008)):
            out = make(folder, f"out.{bare}", "-i", source, "-c:v", codec, "-b:v", str(want), "-maxrate", str(most),
                       "-bufsize", str(size), "-bf", "2")
            sizes = [p[2] * 8 for p in packets(out)]
            got = sum(sizes) / (len(sizes) / 25)
            print(f"     {codec} asked {want}, got {got:.0f}")
            assert 0.85 * want < got < 1.1 * want, (codec, want, got)
            level = size
            for n, bits in enumerate(sizes):
                assert bits <= level, (codec, "buffer runs empty at", n, bits, level)
                level = min(size, level - bits + most / 25)


def quality(folder):
    for codec, bare in CODECS.items():
        compare(folder, codec, f"x.{bare}", 0.10, "-g", "12", "-bf", "0")
        compare(folder, codec, f"x.{bare}", 0.10, "-g", "12", "-bf", "2")


def refusals(folder):
    source, out = folder / "a.mp4", folder / "out.ts"
    ffmpeg(*picture(seconds="0.2"), *TONE, *H264, "-c:a", "aac", source)
    base = ["-i", source, "-c:v", "mpeg2video"]
    for more, text in (
            (["-crf", "20"], "does not take the options of H.264"), (["-q:v", "3", "-b:v", "1M"], "either -q:v or -b:v"),
            (["-q:v", "32"], ""), (["-g", "601"], "-g"), (["-maxrate", "1M", "-b:v", "1M"], "-bufsize"),
            (["-maxrate", "1M", "-bufsize", "1M", "-b:v", "2M"], "below -b:v"), (["-c:a", "pcm_s16le"], "takes -c:a"),
            (["-metadata", "title=Leaf"], "metadata")):
        bmpeg(*base, *more, out, reject=text)
        assert not out.exists()
    for name in ("out.mp4", "out.avi", "out.m1v"):
        bmpeg(*base, folder / name, reject="MPEG-2 video goes to")
    bmpeg("-i", source, folder / "out.mpg", reject="needs -c:v mpeg2video")
    bmpeg("-i", source, "-r", "7", "-c:v", "mpeg1video", folder / "out.m1v", reject="frame rate")


if __name__ == "__main__":
    main([containers, together, shapes, buffer, quality, refusals], __doc__)
