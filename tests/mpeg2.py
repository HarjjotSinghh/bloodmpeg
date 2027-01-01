"""Check the MPEG-1 and MPEG-2 video decoder and the program stream reader against FFmpeg.

Usage: python3 tests/mpeg2.py /absolute/path/to/bmpeg [CHECK]

The pictures have to be identical to those of FFmpeg's default decoder. Streams by FFmpeg's encoder
cover I, P and B pictures, both scans, all DC precisions, interlaced frame pictures and both kinds
of quantizer. `mpeg2_maker.py` adds random streams with field pictures, 16x8 and dual prime
vectors, concealment vectors and stuffing. For those FFmpeg runs with `-cpuflags 0`: noise makes the
transform overflow, where FFmpeg's C code wraps around and its SSE code saturates, and this decoder
does what the C code does. Layer II sound may differ by 2 of 65536 steps, since FFmpeg decodes it
with floating point numbers.
"""
import subprocess
import sys
from pathlib import Path

from old_tools import (TONE, bmpeg, damage, difference, ffmpeg, ffmpeg_samples, frames, header, main, picture,
                       planes, same_frames, same_samples, samples, streams, survives)

MAKER = Path(__file__).resolve().parent / "mpeg2_maker.py"

STREAMS = {
    "one_i.m2v": ["-c:v", "mpeg2video", "-q:v", "3", "-g", "1"],
    "one_p.m2v": ["-c:v", "mpeg2video", "-q:v", "5", "-g", "12"],
    "one_b.m2v": ["-c:v", "mpeg2video", "-q:v", "2", "-bf", "2", "-dc", "10"],
    "low_rate.m2v": ["-c:v", "mpeg2video", "-b:v", "150k", "-bf", "2", "-intra_vlc", "1"],
    "interlaced.m2v": ["-c:v", "mpeg2video", "-q:v", "3", "-bf", "2", "-flags", "+ildct+ilme", "-alternate_scan", "1"],
    "quantizer.m2v": ["-c:v", "mpeg2video", "-q:v", "4", "-bf", "2", "-non_linear_quant", "1", "-qmax", "28"],
    "first.m1v": ["-c:v", "mpeg1video", "-q:v", "3", "-bf", "2", "-f", "mpeg1video"],
}


def decoded(folder, source, *flags, name=None, times=True, video="null", exact=False):
    """bmpeg decodes `source` into a lossless MP4, which has to hold FFmpeg's pictures and times."""
    out = folder / "out.mp4"
    out.unlink(missing_ok=True)
    bmpeg("-i", source, "-an", "-qp", "0", out)
    same_frames(frames(out, exact=exact), frames(source, *flags, video=video, exact=exact), name or source.name, times)


def elementary_streams(folder):
    for name, options in STREAMS.items():
        size = "162x98" if name in ("one_p.m2v", "first.m1v") else "160x96"
        ffmpeg(*picture(size), *options, folder / name)
        decoded(folder, folder / name)


def frame_rates(folder):
    for rate in ("30000/1001", "24", "50"):
        ffmpeg(*picture(rate=rate, seconds="0.8"), "-c:v", "mpeg2video", "-q:v", "4", "-bf", "2", folder / "r.m2v")
        decoded(folder, folder / "r.m2v", name=rate)


def random_streams(folder):
    path = folder / "random.m2v"
    for seed in range(1, 9):
        for kind, fields in (("1", "0"), ("2", "0"), ("2", "0.5"), ("2", "1")):
            subprocess.run([sys.executable, MAKER, str(seed), kind, fields, path], check=True, timeout=120)
            decoded(folder, path, "-cpuflags", "0", "-idct", "simple", name=(seed, kind, fields), times=False)


def wide_chroma(folder):
    """4:2:2 pictures stay 4:2:2 in Y4M, with every scan, matrix and way to predict."""
    source, out = folder / "wide.m2v", folder / "wide.y4m"

    def same(name, *flags):
        out.unlink(missing_ok=True)
        bmpeg("-i", source, out)
        assert "C422" in header(out), (name, header(out))
        got, want = planes(out, "yuv422p"), planes(source, "yuv422p", *flags)
        assert want and len(got) == len(want), (name, len(got), len(want))
        assert got == want, (name, "samples differ")

    for name in ("one_i.m2v", "one_b.m2v", "low_rate.m2v", "interlaced.m2v", "quantizer.m2v"):
        ffmpeg(*picture("162x98"), *STREAMS[name], "-pix_fmt", "yuv422p", source)
        same(name)
    for seed in range(1, 9):
        for fields in ("0", "0.5", "1"):
            subprocess.run([sys.executable, MAKER, str(seed), "422", fields, source], check=True, timeout=120)
            same((seed, fields), "-cpuflags", "0", "-idct", "simple")


def halved_chroma(folder):
    """For the encoders two lines of chroma become one, where FFmpeg uses a bicubic filter."""
    source, out = folder / "wide.mpg", folder / "out.mp4"
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x96:rate=25:duration=0.4", "-c:v", "mpeg2video", "-q:v", "3",
           "-pix_fmt", "yuv422p", source)
    bmpeg("-i", source, "-qp", "0", out)
    got, want = planes(out, "yuv420p"), planes(source, "yuv420p")
    whole, luma = 160 * 96 * 3 // 2, 160 * 96
    assert len(got) == len(want) == whole * 10, (len(got), len(want))
    for at in range(0, len(got), whole):
        assert got[at:at + luma] == want[at:at + luma], "luma"
        _, square = difference(got[at + luma:at + whole], want[at + luma:at + whole])
        assert square < 60, ("chroma", square)


def program_streams(folder):
    for name, options in (("a.mpg", ["-c:v", "mpeg1video", "-bf", "2"]), ("b.mpg", ["-c:v", "mpeg2video", "-bf", "2", "-f", "vob"]),
                          ("c.vob", ["-c:v", "mpeg2video", "-flags", "+ildct+ilme"])):
        path = folder / name
        ffmpeg(*picture(), *TONE, "-map", "0:v", "-map", "1:a", *options, "-q:v", "3", "-c:a", "mp2", "-b:a", "192k", path)
        decoded(folder, path)
        out = folder / f"{name}.wav"
        bmpeg("-i", path, "-vn", out)
        same_samples(samples(out), ffmpeg_samples(path, folder), 2, name)


def other_containers(folder):
    """MPEG-TS, M2TS and Matroska files with each kind of sound that FFmpeg puts into them."""
    mpeg1 = ["-c:v", "mpeg1video", "-bf", "2"]
    mpeg2 = ["-c:v", "mpeg2video", "-bf", "2"]
    for name, video, sound, tolerance in (
            ("a.ts", mpeg2, ["-c:a", "mp2"], 2), ("b.ts", mpeg2, ["-c:a", "ac3"], 2), ("c.ts", mpeg1, ["-c:a", "aac"], 2),
            ("d.m2ts", mpeg2, ["-c:a", "ac3"], 2), ("e.mkv", mpeg2, ["-c:a", "mp2"], 2), ("f.mkv", mpeg1, ["-c:a", "ac3"], 2),
            ("g.mkv", [*mpeg2, "-flags", "+ildct+ilme"], ["-c:a", "libmp3lame"], 2)):
        path, out = folder / name, folder / f"{name}.mp4"
        ffmpeg(*picture(), *TONE, "-map", "0:v", "-map", "1:a", *video, "-q:v", "3", *sound, path)
        decoded(folder, path, exact=True)
        bmpeg("-i", path, "-crf", "30", out)
        kinds = [s["codec_name"] for s in streams(out)]
        assert kinds == ["h264", "aac"], (name, kinds)
        got, want = len(ffmpeg_samples(out, folder)), len(ffmpeg_samples(path, folder))
        assert abs(got - want) <= 8192, (name, got, want)
        bmpeg("-i", path, "-crf", "30", folder / f"{name}.avi")
        kinds = [s["codec_name"] for s in streams(folder / f"{name}.avi")]
        assert kinds == ["h264", "pcm_s16le"], (name, kinds)


def matroska_codecs(folder):
    """The other codecs of this decoder family, as FFmpeg stores them in Matroska."""
    for name, options in (("j.mkv", ["-c:v", "mjpeg", "-q:v", "3", "-pix_fmt", "yuvj420p"]),
                          ("m.mkv", ["-c:v", "mpeg4", "-q:v", "3", "-bf", "2"])):
        ffmpeg(*picture(), *options, folder / name)
        decoded(folder, folder / name, "-cpuflags", "0", "-threads", "1", video="scale=in_range=full:out_range=limited" if name == "j.mkv" else "null")
    path, out = folder / "p.mkv", folder / "p.y4m"
    ffmpeg(*picture(), "-c:v", "prores_ks", "-pix_fmt", "yuv422p10le", path)
    bmpeg("-i", path, "-pix_fmt", "yuv422p10le", out)
    samples = [ffmpeg("-cpuflags", "0", "-i", p, "-fps_mode", "passthrough", "-pix_fmt", "yuv422p10le", "-f", "rawvideo", "-")
               for p in (out, path)]
    assert samples[1] and samples[0] == samples[1], "ProRes in Matroska"
    for name, codec in (("h.mkv", "libx264"), ("v.mkv", "ffv1"), ("m.mkv", None)):
        if codec:
            ffmpeg(*picture(), "-c:v", codec, "-pix_fmt", "yuv420p", folder / name)
        bmpeg("-i", folder / name, "-pix_fmt", "yuv422p10le", folder / "x.y4m", reject="needs ProRes")


def layer2_sound(folder):
    tones = ["-f", "lavfi", "-i", "aevalsrc='0.5*sin(440*2*PI*t)+0.3*random(0)|0.6*sin(3000*2*PI*t*t)':s={0}:d=1.5"]
    for rate, channels, bits in ((48000, 2, "384k"), (48000, 2, "128k"), (44100, 2, "64k"), (44100, 1, "192k"),
                                 (32000, 1, "48k"), (24000, 2, "96k"), (22050, 1, "32k"), (16000, 1, "160k")):
        path, out = folder / "s.mpg", folder / "s.wav"
        out.unlink(missing_ok=True)
        source = [t.format(rate) for t in tones]
        ffmpeg(*picture(seconds="0.4"), *source, "-map", "0:v", "-map", "1:a", "-c:v", "mpeg2video", "-c:a", "mp2",
               "-ac", channels, "-b:a", bits, path)
        bmpeg("-i", path, "-vn", out)
        same_samples(samples(out), ffmpeg_samples(path, folder), 2, (rate, channels, bits))


def converted_with_filters(folder):
    """The normal way of use: a filter, H.264 and AAC in MP4."""
    source, out = folder / "a.mpg", folder / "a.mp4"
    ffmpeg(*picture("320x192"), *TONE, "-map", "0:v", "-map", "1:a", "-c:v", "mpeg2video", "-q:v", "2", "-bf", "2",
           "-c:a", "mp2", source)
    bmpeg("-i", source, "-vf", "scale=160:96", "-crf", "20", out)
    kinds = [(s["codec_name"], s.get("width")) for s in streams(out)]
    assert kinds == [("h264", 160), ("aac", None)], kinds
    got, want = frames(out), frames(source)
    assert len(got) == len(want)
    assert all(abs(a[0] - b[0]) <= 1.01 for a, b in zip(got, want)), (got[:3], want[:3])


def refusals(folder):
    ffmpeg(*picture(), "-c:v", "mpeg2video", "-q:v", "3", folder / "good.m2v")
    bmpeg("-i", folder / "good.m2v", "-c:v", "copy", folder / "x.mp4", reject="bmpeg:")
    bmpeg("-i", folder / "good.m2v", "-pix_fmt", "yuv422p10le", folder / "x.y4m", reject="needs ProRes")
    data = (folder / "good.m2v").read_bytes()
    (folder / "none.m2v").write_bytes(data[:8])
    bmpeg("-i", folder / "none.m2v", folder / "x.mp4", reject="bmpeg:")
    (folder / "empty.mpg").write_bytes(b"")
    bmpeg("-i", folder / "empty.mpg", folder / "x.mp4", reject="bmpeg:")
    ffmpeg(*picture("176x112"), "-c:v", "mpeg2video", "-q:v", "3", folder / "other.m2v")
    (folder / "two.m2v").write_bytes(data + (folder / "other.m2v").read_bytes())
    bmpeg("-i", folder / "two.m2v", folder / "x.mp4", reject="the picture size changes")
    ffmpeg(*picture(), *TONE, "-map", "0:v", "-map", "1:a", "-c:v", "mpeg2video", "-c:a", "ac3", "-f", "vob", folder / "ac3.vob")
    bmpeg("-i", folder / "ac3.vob", folder / "x.mp4", reject="use -an to leave the sound out")
    bmpeg("-i", folder / "ac3.vob", "-an", folder / "x.mp4")


def damaged(folder):
    ffmpeg(*picture(seconds="0.3"), *TONE, "-map", "0:v", "-map", "1:a", "-c:v", "mpeg2video", "-bf", "2", "-c:a", "mp2",
           "-t", "0.3", folder / "a.mpg")
    codes = [survives(folder / "bad.mpg", folder / "x.mp4", "-qp", "30") for _ in damage(folder / "a.mpg", folder / "bad.mpg", 60, 1)]
    codes += [survives(folder / "bad.mpg", folder / "x.mp4", "-qp", "30") for _ in damage(folder / "a.mpg", folder / "bad.mpg", 40, 2, last=400)]
    assert 0 < sum(codes), "no damaged file was refused"


if __name__ == "__main__":
    main([elementary_streams, frame_rates, random_streams, wide_chroma, halved_chroma, program_streams, other_containers,
          matroska_codecs, layer2_sound, converted_with_filters, refusals, damaged], __doc__)
