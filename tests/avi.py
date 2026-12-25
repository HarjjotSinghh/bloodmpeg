"""Check AVI files, read and written, against FFmpeg.

Usage: python3 tests/avi.py /absolute/path/to/bmpeg [CHECK]

FFmpeg has to open every AVI file that bmpeg writes and find the same pictures, times and sound as
in the source. AVI files by FFmpeg are read with H.264, MJPEG and MPEG-4 video and with PCM, MP3, MP2,
AAC and AC-3 sound. AVI keeps no display times, so a file with B pictures has to come out as FFmpeg
shows it. One file is longer than 1 GiB, where AVI needs its second index.
"""
import re
import resource
import subprocess

import old_tools
from old_tools import (TONE, bmpeg, command, damage, ffmpeg, ffmpeg_samples, frames, main, picture, same_frames,
                       same_samples, samples, streams, survives)

X264 = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", "-threads", "1"]


def packets(path, stream="v:0"):
    text = command("ffprobe", "-v", "error", "-select_streams", stream, "-show_entries", "packet=size,flags", "-of", "csv=p=0", path)
    return [line for line in text.decode().split()]


def kinds_of(path):
    return command("ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "frame=pict_type", "-of", "csv=p=0", path).decode()


def units(path):
    """The H.264 units of each picture chunk without their start codes, sorted: FFmpeg puts the parameter
    sets after a message of the encoder, bmpeg puts them first. Empty chunks are left out: FFmpeg
    counts in the finer clock of the MP4 file and fills the periods between pictures with them."""
    data, found = path.read_bytes(), []
    at = data.index(b"movi") + 4
    while data[at:at + 4] in (b"00dc", b"01wb"):
        size = int.from_bytes(data[at + 4:at + 8], "little")
        if data[at:at + 4] == b"00dc" and size:
            found.append(sorted(part for part in re.split(b"\0\0\0?\1", data[at + 8:at + 8 + size]) if part))
        at += 8 + size + size % 2
    assert found, path
    return found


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


def b_pictures(folder):
    """Packets keep the order of decoding, one in each frame period, as FFmpeg stores them with start codes."""
    source, wav = folder / "b.mp4", folder / "b.wav"
    ffmpeg(*picture(), *TONE, "-map", "0:v", "-map", "1:a", *X264, "-bf", "2", "-c:a", "aac", source)
    ffmpeg("-i", source, "-map", "0:v", "-c", "copy", "-bsf:v", "h264_mp4toannexb", "-tag:v", "H264", folder / "theirs.avi")
    bmpeg("-i", source, "-c:v", "copy", "-an", folder / "ours.avi")
    flags = [[line.split(",")[1] for line in packets(folder / name)] for name in ("ours.avi", "theirs.avi")]
    assert flags[0] == flags[1], flags
    ours, theirs = units(folder / "ours.avi"), units(folder / "theirs.avi")
    assert ours == theirs, [([len(u) for u in a], [len(u) for u in b]) for a, b in zip(ours, theirs) if a != b][:3]
    same_frames(frames(folder / "ours.avi"), frames(folder / "theirs.avi"), "copied B pictures")
    for name in ("new.avi", "new.mp4"):
        bmpeg("-i", source, "-qp", "20", "-bf", "2", "-an", folder / name)
    assert "B" in kinds_of(folder / "new.avi"), "no B pictures"
    same_frames(frames(folder / "new.avi"), frames(folder / "new.mp4"), "encoded B pictures", times=False)
    back = folder / "back.mp4"
    bmpeg("-i", folder / "ours.avi", "-c:v", "libx264", "-qp", "0", back)
    same_frames(frames(back), frames(folder / "ours.avi"), "B pictures read back")


def uneven(folder):
    """Pictures at uneven times get shorter frame periods and keep their times."""
    source, out = folder / "odd.mp4", folder / "odd.avi"
    odd = "testsrc2=size=160x96:rate=25:duration=1,settb=1/1000,setpts='(N+0.45*mod(N,2))/25/TB'"
    ffmpeg("-f", "lavfi", "-i", odd, "-fps_mode", "passthrough", "-enc_time_base", "1/1000", *X264, "-bf", "0", source)
    for name, options in (("copied", ["-c:v", "copy"]), ("encoded", ["-qp", "0"])):
        bmpeg("-i", source, *options, "-an", out)
        same_frames(frames(out), frames(source), name)
        out.unlink()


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
                                     ("aac", ["-c:a", "aac", "-b:a", "128k"], 2),
                                     ("ac3", ["-c:a", "ac3", "-b:a", "192k"], 2),
                                     ("mono", ["-c:a", "pcm_s16le", "-ac", "1", "-ar", "22050"], 0)):
        source = folder / f"{name}.avi"
        ffmpeg(*picture(), *TONE, "-map", "0:v", "-map", "1:a", "-c:v", "mjpeg", *options, source)
        out.unlink(missing_ok=True)
        bmpeg("-i", source, "-vn", out)
        same_samples(samples(out), ffmpeg_samples(source, folder), tolerance, name)


def packed_sounds(folder):
    """AAC and AC-3, encoded or copied. FFmpeg decodes the same samples as from the source."""
    source, wav = folder / "s.mp4", folder / "all.wav"
    for codec, options in (("aac", ["-c:a", "aac", "-b:a", "128k"]), ("ac3", ["-c:a", "ac3", "-b:a", "192k"]),
                           ("mp3", ["-c:a", "libmp3lame", "-b:a", "128k"])):
        avi, out, sound = folder / f"{codec}_in.avi", folder / f"{codec}.avi", folder / f"s.{codec}"
        ffmpeg(*picture(), *TONE, "-map", "0:v", "-map", "1:a", *X264, "-bf", "0", *options, avi)
        ffmpeg("-i", avi, "-map", "0:a", "-c", "copy", sound)
        bmpeg("-i", avi, "-c:v", "libx264", "-c:a", "copy", out)
        theirs, ours = streams(avi)[1], streams(out)[1]
        for key in ("codec_name", "codec_tag", "sample_rate", "channels", "time_base"):
            assert theirs[key] == ours[key], (codec, key, theirs[key], ours[key])
        assert packets(out, "a:0") == packets(avi, "a:0"), codec
        same_samples(ffmpeg_samples(out, folder), ffmpeg_samples(avi, folder), 0, codec)
        bmpeg("-i", folder / f"{codec}_in.avi", "-i", sound, "-c:a", "copy", folder / "second.avi")
        assert packets(folder / "second.avi", "a:0") == packets(avi, "a:0"), (codec, "second input")
        (folder / "second.avi").unlink()
        for kind in ("mp4", "mkv"):
            other = folder / f"{codec}_in.{kind}"
            ffmpeg("-i", avi, "-map", "0", "-c", "copy", *(["-bsf:a", "aac_adtstoasc"] if codec == "aac" else []), other)
            bmpeg("-i", other, "-c", "copy", folder / "third.avi")
            assert packets(folder / "third.avi", "a:0") == packets(avi, "a:0"), (codec, kind)
            (folder / "third.avi").unlink()
            if codec == "ac3":
                bmpeg("-i", other, folder / "third.avi")
                same_samples(ffmpeg_samples(folder / "third.avi", folder), ffmpeg_samples(other, folder), 2, (codec, kind))
                (folder / "third.avi").unlink()
    ffmpeg(*picture(), *TONE, "-map", "0:v", "-map", "1:a", *X264, "-bf", "0", "-c:a", "pcm_s16le", folder / "pcm.avi")
    bmpeg("-i", folder / "pcm.avi", "-c:a", "aac", folder / "new.avi")
    assert streams(folder / "new.avi")[1]["codec_name"] == "aac"
    rate, channels, got = ffmpeg_samples(folder / "new.avi", folder)
    want = ffmpeg_samples(folder / "pcm.avi", folder)
    assert (rate, channels) == want[:2] and 0 <= len(got) - len(want[2]) <= 3 * 1024 * channels, (len(got), len(want[2]))


def second_input(folder):
    ffmpeg(*picture(), *X264, "-bf", "0", folder / "v.mp4")
    ffmpeg(*TONE, folder / "s.wav")
    bmpeg("-i", folder / "v.mp4", "-i", folder / "s.wav", folder / "o.avi")
    assert len(streams(folder / "o.avi")) == 2
    ffmpeg("-f", "avi", "-i", folder / "o.avi", "-f", "null", "-")


def refusals(folder):
    ffmpeg(*picture(), *TONE, "-map", "0:v", "-map", "1:a", *X264, "-c:a", "flac", "-strict", "-2", folder / "flac.mp4")
    bmpeg("-i", folder / "flac.mp4", "-c:a", "copy", folder / "x.avi", reject="bmpeg:")
    bmpeg("-i", folder / "flac.mp4", "-c:a", "libopus", folder / "x.avi", reject="AVI output takes -c:a")
    ffmpeg(*picture(), "-c:v", "huffyuv", folder / "huff.avi")
    bmpeg("-i", folder / "huff.avi", folder / "x.mp4", reject="bmpeg:")
    ffmpeg(*picture(), *TONE, "-map", "0:v", "-map", "1:a", "-c:v", "mjpeg", "-c:a", "wmav2", folder / "wma.avi")
    bmpeg("-i", folder / "wma.avi", folder / "x.mp4", reject="-an")
    ffmpeg(*TONE, "-c:a", "pcm_s16le", folder / "sound.avi")
    bmpeg("-i", folder / "sound.avi", folder / "x.mp4", reject="bmpeg:")
    (folder / "none.avi").write_bytes(b"RIFF\0\0\0\0AVI ")
    bmpeg("-i", folder / "none.avi", folder / "x.mp4", reject="bmpeg:")


def long_file(folder):
    """More than 1 GiB in and out: both files need the segments of OpenDML. The memory that bmpeg may
    write to is far smaller than the file."""
    part, big, short, out = folder / "part.avi", folder / "big.avi", folder / "short.avi", folder / "out.avi"
    noise = "testsrc2=size=1920x1080:rate=25:duration=1,noise=alls=60:allf=t:all_seed=7"
    ffmpeg("-f", "lavfi", "-i", noise, *TONE, "-t", "1", "-c:v", "mjpeg", "-q:v", "2", "-c:a", "pcm_s16le", part)
    loops = (1100 << 20) // part.stat().st_size
    ffmpeg("-stream_loop", loops, "-i", part, "-c", "copy", big)
    assert big.stat().st_size > 1 << 30, big.stat().st_size
    bmpeg("-i", part, "-c:v", "mjpeg", "-q:v", "2", "-c:a", "copy", short)

    def small():
        resource.setrlimit(resource.RLIMIT_DATA, (700 << 20, 700 << 20))
    subprocess.run([old_tools.binary, "-i", big, "-c:v", "mjpeg", "-q:v", "2", "-c:a", "copy", out], preexec_fn=small,
                   check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, timeout=600)
    big.unlink()
    assert out.stat().st_size > 1 << 30, out.stat().st_size
    sums = [[line.split(",")[-1].strip() for line in
             ffmpeg("-i", path, "-map", "0:v", "-c", "copy", "-f", "framemd5", "-").decode().splitlines() if line[0] != "#"]
            for path in (short, out)]
    assert len(sums[0]) == 25 and sums[1] == sums[0] * (loops + 1), (len(sums[1]), loops)
    # The last pictures are found through the index of the last segment.
    late = ffmpeg("-ss", loops, "-i", out, "-map", "0:v", "-c", "copy", "-f", "framemd5", "-").decode().splitlines()
    assert [line.split(",")[-1].strip() for line in late if line[0] != "#"] == sums[0], "seeking"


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
    main([h264_out, h264_copy, gaps, b_pictures, uneven, h264_in, sound_in, packed_sounds, second_input, long_file,
          refusals, damaged], __doc__)
