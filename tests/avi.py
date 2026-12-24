"""Check AVI files, read and written, against FFmpeg.

Usage: python3 tests/avi.py /absolute/path/to/bmpeg [CHECK]

FFmpeg has to open every AVI file that bmpeg writes and find the same pictures, times and sound as
in the source. AVI files by FFmpeg are read with H.264, MJPEG and MPEG-4 video and with PCM, MP3 and
MP2 sound. AVI keeps no display times, so a file with B pictures has to come out as FFmpeg shows it.
"""
from old_tools import (TONE, bmpeg, command, damage, ffmpeg, ffmpeg_samples, frames, main, picture, same_frames,
                       same_samples, samples, streams, survives)

X264 = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", "-threads", "1"]


def packets(path, stream="v:0"):
    text = command("ffprobe", "-v", "error", "-select_streams", stream, "-show_entries", "packet=size,flags", "-of", "csv=p=0", path)
    return [line for line in text.decode().split()]


def h264_out(folder):
    source = folder / "a.mp4"
    ffmpeg(*picture(), *TONE, "-map", "0:v", "-map", "1:a", *X264, "-bf", "0", "-c:a", "aac", source)
    for sound, codec, tag in ((["-c:a", "pcm_s16le"], "pcm_s16le", "pcm"), (["-c:a", "libmp3lame", "-b:a", "128k"], "mp3", "mp3")):
        out = folder / f"{tag}.avi"
        bmpeg("-i", source, *sound, "-qp", "0", out)
        kinds = [s["codec_name"] for s in streams(out)]
        assert kinds == ["h264", codec], (tag, kinds)
        same_frames(frames(out), frames(source), tag)
    whole = folder / "whole.wav"
    bmpeg("-i", source, "-vn", whole)
    same_samples(ffmpeg_samples(folder / "pcm.avi", folder), samples(whole), 0, "PCM in AVI")


def h264_copy(folder):
    source, out = folder / "a.mp4", folder / "a.avi"
    ffmpeg(*picture(), *X264, "-bf", "0", source)
    bmpeg("-i", source, "-c:v", "copy", "-an", out)
    same_frames(frames(out), frames(source), "copy")
    back = folder / "back.mp4"
    bmpeg("-i", out, "-qp", "0", back)
    same_frames(frames(back), frames(source), "read back")


def gaps(folder):
    """Dropped pictures become empty chunks, so the later ones keep their times."""
    source, out = folder / "a.mp4", folder / "a.avi"
    chosen = "testsrc2=size=160x96:rate=25:duration=1.2,select='not(between(n,5,6)+eq(n,12))'"
    ffmpeg("-f", "lavfi", "-i", chosen, "-fps_mode", "passthrough", *X264, "-bf", "0", source)
    bmpeg("-i", source, "-qp", "0", "-an", out)
    same_frames(frames(out), frames(source), "gaps")


def h264_in(folder):
    for name, options in (("plain", ["-bf", "0"]), ("b", ["-bf", "2"]), ("pyramid", ["-bf", "3", "-refs", "3"])):
        source, out = folder / f"{name}.avi", folder / f"{name}.mp4"
        ffmpeg(*picture(), *X264, *options, source)
        bmpeg("-i", source, "-qp", "0", out)
        same_frames(frames(out), frames(source), name)


def sound_in(folder):
    out = folder / "s.wav"
    for name, options, tolerance in (("pcm", ["-c:a", "pcm_s16le"], 0), ("pcm8", ["-c:a", "pcm_u8"], 1),
                                     ("float", ["-c:a", "pcm_f32le"], 1), ("mp2", ["-c:a", "mp2"], 2),
                                     ("mp3", ["-c:a", "libmp3lame", "-b:a", "128k"], 2),
                                     ("mono", ["-c:a", "pcm_s16le", "-ac", "1", "-ar", "22050"], 0)):
        source = folder / f"{name}.avi"
        ffmpeg(*picture(), *TONE, "-map", "0:v", "-map", "1:a", "-c:v", "mjpeg", *options, source)
        out.unlink(missing_ok=True)
        bmpeg("-i", source, "-vn", out)
        same_samples(samples(out), ffmpeg_samples(source, folder), tolerance, name)


def second_input(folder):
    ffmpeg(*picture(), *X264, "-bf", "0", folder / "v.mp4")
    ffmpeg(*TONE, folder / "s.wav")
    bmpeg("-i", folder / "v.mp4", "-i", folder / "s.wav", folder / "o.avi")
    assert len(streams(folder / "o.avi")) == 2
    ffmpeg("-f", "avi", "-i", folder / "o.avi", "-f", "null", "-")


def refusals(folder):
    ffmpeg(*picture(), *X264, "-bf", "2", folder / "b.mp4")
    bmpeg("-i", folder / "b.mp4", "-c:v", "copy", "-an", folder / "x.avi", reject="B pictures")
    bmpeg("-i", folder / "b.mp4", "-c:a", "copy", folder / "x.avi", reject="bmpeg:")
    odd = "testsrc2=size=160x96:rate=25:duration=1,settb=1/1000,setpts='(N+0.45*mod(N,2))/25/TB'"
    ffmpeg("-f", "lavfi", "-i", odd, "-fps_mode", "passthrough", "-enc_time_base", "1/1000", *X264, "-bf", "0", folder / "odd.mp4")
    bmpeg("-i", folder / "odd.mp4", folder / "x.avi", reject="constant frame rate")
    ffmpeg(*picture(), "-c:v", "huffyuv", folder / "huff.avi")
    bmpeg("-i", folder / "huff.avi", folder / "x.mp4", reject="bmpeg:")
    ffmpeg(*picture(), *TONE, "-map", "0:v", "-map", "1:a", "-c:v", "mjpeg", "-c:a", "ac3", folder / "ac3.avi")
    bmpeg("-i", folder / "ac3.avi", folder / "x.mp4", reject="-an")
    ffmpeg(*TONE, "-c:a", "pcm_s16le", folder / "sound.avi")
    bmpeg("-i", folder / "sound.avi", folder / "x.mp4", reject="bmpeg:")
    (folder / "none.avi").write_bytes(b"RIFF\0\0\0\0AVI ")
    bmpeg("-i", folder / "none.avi", folder / "x.mp4", reject="bmpeg:")


def damaged(folder):
    source, bad, out = folder / "a.avi", folder / "bad.avi", folder / "x.mp4"
    ffmpeg(*picture(seconds="0.2"), *TONE, "-map", "0:v", "-map", "1:a", "-t", "0.2", "-c:v", "mjpeg", "-c:a", "pcm_s16le", source)
    codes = [survives(bad, out, "-qp", "30") for _ in damage(source, bad, 100, 1, last=700)]
    size = source.stat().st_size
    codes += [survives(bad, out, "-qp", "30") for _ in damage(source, bad, 60, 2, first=size - 400)]
    codes += [survives(bad, out, "-qp", "30") for _ in damage(source, bad, 40, 3)]
    for part in range(1, 20):
        bad.write_bytes(source.read_bytes()[:size * part // 20])
        codes.append(survives(bad, out, "-qp", "30"))
    assert 0 < sum(codes), "no damaged file was refused"


if __name__ == "__main__":
    main([h264_out, h264_copy, gaps, h264_in, sound_in, second_input, refusals, damaged], __doc__)
