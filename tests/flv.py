"""Check FLV files, read and written, against FFmpeg.

Usage: python3 tests/flv.py /absolute/path/to/bmpeg [CHECK]

Stream copies into and out of FLV are done by both tools, and the packets have to be the same: their
bytes, key frame flags and times. Conversions are compared by pictures and sound. Damaged and cut files
must end with an answer and not with a crash.
"""
import json
import resource
import subprocess

import old_tools
from old_tools import (TONE, bmpeg, command, damage, ffmpeg, ffmpeg_samples, frames, main, picture, same_frames,
                       same_samples, samples, survives)

X264 = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", "-threads", "1"]
X265 = ["-c:v", "libx265", "-preset", "ultrafast", "-crf", "22", "-pix_fmt", "yuv420p", "-x265-params", "log-level=none:pools=1"]
AAC = ["-c:a", "aac", "-b:a", "96k"]
MP3 = ["-c:a", "libmp3lame", "-b:a", "128k"]


def packets(path, stream="v:0"):
    """(dts, pts, key, size, hash) of every packet, with the times in milliseconds. FFmpeg does not know the
    first decode times of an MKV file with B pictures; they are None."""
    text = command("ffprobe", "-v", "error", "-select_streams", stream, "-show_packets", "-show_data_hash", "md5", "-of", "json", path)
    ms = lambda p, name: float(p[name]) * 1000 if name in p else None
    return [(ms(p, "dts_time"), ms(p, "pts_time"), "K" in p["flags"], int(p["size"]), p["data_hash"])
            for p in json.loads(text)["packets"]]


def same_packets(got, want, name, tolerance=0.01, data=True):
    assert len(got) == len(want), (name, "packets", len(got), len(want))
    for i, (a, b) in enumerate(zip(got, want)):
        for x, y in zip(a[:2], b[:2]):
            assert (x is None) == (y is None) and (x is None or abs(x - y) <= tolerance), (name, i, a[:3], b[:3])
        assert a[2] == b[2] and (not data or a[3:] == b[3:]), (name, i, a, b)


def tags(path):
    """The fields of `onMetaData` that FFmpeg reads, and the streams."""
    text = command("ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", path)
    whole = json.loads(text)
    keys = ("codec_name", "width", "height", "avg_frame_rate", "sample_rate", "channels", "extradata_size")
    return whole["format"], [{k: s.get(k) for k in keys} for s in whole["streams"]]


def meta(path):
    """The numbers of `onMetaData`, read here so that a wrong one cannot hide behind FFmpeg."""
    import struct
    data = path.read_bytes()
    found = {}
    for name in ("duration", "width", "height", "framerate", "videocodecid", "audiosamplerate", "audiocodecid", "filesize"):
        word = name.encode()
        at = data.find(len(word).to_bytes(2, "big") + word)
        if at >= 0:
            found[name] = struct.unpack(">d", data[at + 3 + len(word):at + 11 + len(word)])[0]
    return found


def from_first(shown):
    """The pictures with times from the first one: B pictures move all times of an FLV file."""
    return [(ms - shown[0][0], *rest) for ms, *rest in shown]


def compare(source, folder, name, *options, sound=True, out="flv", tolerance=1.01, data=True, exact=True):
    """Copies `source` with both tools and compares the packets."""
    ours, theirs = folder / f"{name}.o.{out}", folder / f"{name}.f.{out}"
    bmpeg(*options, "-i", source, "-c", "copy", ours)
    ffmpeg(*options, "-i", source, "-c", "copy", theirs)
    same_packets(packets(ours), packets(theirs), f"{name} video", 0.01 if out == "flv" and exact else tolerance, data)
    if sound:
        same_packets(packets(ours, "a:0"), packets(theirs, "a:0"), f"{name} sound", tolerance, data)
    return ours, theirs


def sources(folder):
    """MP4 files with the codecs of FLV, with and without B pictures."""
    made = {}
    for name, video, sound in (("plain", [*X264, "-bf", "0"], AAC), ("b", [*X264, "-bf", "3", "-g", "10"], AAC),
                               ("mp3", [*X264, "-bf", "2"], MP3), ("hevc", [*X265, "-tag:v", "hvc1"], AAC)):
        made[name] = folder / f"{name}.mp4"
        ffmpeg(*picture(rate="30000/1001"), *TONE, "-map", "0:v", "-map", "1:a", *video, *sound, "-ar", "44100", made[name])
    return made


def copy_into(folder):
    for name, source in sources(folder).items():
        ours, theirs = compare(source, folder, name)
        a, b = meta(ours), meta(theirs)
        assert a["filesize"] == ours.stat().st_size, (name, a)
        assert abs(a["duration"] - b["duration"]) < 0.002 and abs(a["framerate"] - b["framerate"]) < 0.01, (name, a, b)
        for key in ("width", "height", "videocodecid", "audiosamplerate", "audiocodecid"):
            assert a[key] == b[key], (name, key, a, b)
        assert tags(ours)[1] == tags(theirs)[1], (name, tags(ours), tags(theirs))
        same_frames(frames(ours), frames(theirs), name)


def copy_from_others(folder):
    source = sources(folder)["b"]
    for ext in ("mkv", "ts"):
        middle = folder / f"m.{ext}"
        ffmpeg("-i", source, "-c", "copy", middle)
        # Matroska holds milliseconds and no decode times, so the first one is an estimate in both tools.
        compare(middle, folder, f"from-{ext}", data=ext == "mkv", exact=ext != "mkv")


def copy_out(folder):
    for name, source in sources(folder).items():
        middle = folder / f"{name}.flv"
        ffmpeg("-i", source, "-c", "copy", middle)
        for ext in ("mp4", "mkv"):
            compare(middle, folder, f"{name}-to", out=ext)
        ours, theirs = compare(middle, folder, f"{name}-to", out="ts", data=False)
        same_frames(frames(ours), frames(theirs), f"{name} ts")


def cuts(folder):
    source = folder / "a.mp4"
    ffmpeg(*picture(seconds="4"), *TONE, "-map", "0:v", "-map", "1:a", *X264, "-bf", "2", "-g", "25", *AAC, source)
    flv = folder / "a.flv"
    ffmpeg("-i", source, "-c", "copy", flv)
    out = folder / "cut.flv"
    bmpeg("-ss", "1", "-t", "1.5", "-i", source, "-c", "copy", out)
    got = packets(out)
    assert got[0][2] and got[0][0] == 0 and 36 <= len(got) <= 42, (len(got), got[:2])
    shown = frames(out)
    assert shown[0][1] == frames(source)[25][1], "the cut starts at another picture"
    back = folder / "cut.mp4"
    bmpeg("-ss", "1", "-t", "1.5", "-i", flv, "-qp", "0", back)
    # FFmpeg counts the duration from the first picture and not from the cut, which can give one more.
    got, want = frames(back), frames(flv, "-ss", "1", "-t", "1.5")
    assert len(want) - len(got) in (0, 1), (len(got), len(want))
    same_frames(got, want[:len(got)], "cut conversion", times=False)


def convert_in(folder):
    for name, source in sources(folder).items():
        flv = folder / f"{name}.flv"
        ffmpeg("-i", source, "-c", "copy", flv)
        out = folder / f"{name}.out.mp4"
        bmpeg("-i", flv, "-qp", "0", out)
        same_frames(frames(out), frames(flv), name)
        wav = folder / f"{name}.wav"
        bmpeg("-i", flv, "-vn", wav)
        assert abs(len(samples(wav)) - len(ffmpeg_samples(flv, folder))) <= 2400, name


def convert_into(folder):
    source = folder / "a.mp4"
    ffmpeg(*picture(), *TONE, "-map", "0:v", "-map", "1:a", *X264, *AAC, source)
    for name, options, kinds in (("aac", [], ["h264", "aac"]), ("mp3", ["-c:a", "libmp3lame"], ["h264", "mp3"]), ("none", ["-an"], ["h264"])):
        out = folder / f"{name}.flv"
        bmpeg("-i", source, "-qp", "0", *options, out)
        assert [s["codec_name"] for s in tags(out)[1]] == kinds, name
        same_frames(from_first(frames(out)), frames(source), name)
    small = folder / "small.flv"
    bmpeg("-i", folder / "aac.flv", "-vf", "scale=80:48", small)
    assert (tags(small)[1][0]["width"], tags(small)[1][0]["height"]) == (80, 48)


def songs(folder):
    for name, codec in (("aac", AAC), ("mp3", MP3)):
        flv, out = folder / f"{name}.flv", folder / f"{name}.wav"
        ffmpeg(*TONE, *codec, "-ar", "44100", flv)
        bmpeg("-i", flv, out)
        assert abs(len(samples(out)) - len(ffmpeg_samples(flv, folder))) <= 4800, name


def pipes(folder):
    source = sources(folder)["b"]
    out = folder / "whole.flv"
    bmpeg("-i", source, "-c", "copy", out)
    piped = subprocess.run([old_tools.binary, "-i", source, "-c", "copy", "-f", "flv", "-"], capture_output=True, check=True, stdin=subprocess.DEVNULL)
    assert piped.stdout == out.read_bytes(), "the pipe differs from the file"
    back = folder / "back.mkv"
    subprocess.run([old_tools.binary, "-f", "flv", "-i", "-", "-c", "copy", back], input=piped.stdout, check=True, capture_output=True)
    theirs = folder / "theirs.mkv"
    ffmpeg("-i", out, "-c", "copy", theirs)
    same_packets(packets(back), packets(theirs), "standard input", 1.01)
    assert not list(folder.glob("*.tmp.*")), "temporary files are left"


def unsupported(folder):
    old = folder / "old.flv"
    ffmpeg(*picture(), "-c:v", "flv1", old)
    bmpeg("-i", old, "-c", "copy", folder / "x.mp4", reject="not supported")
    bmpeg("-i", old, folder / "y.mp4", reject="not supported")
    mpeg4 = folder / "m.mp4"
    ffmpeg(*picture(), "-c:v", "mpeg4", mpeg4)
    bmpeg("-i", mpeg4, "-c", "copy", folder / "z.flv", reject="cannot be copied")
    bad = folder / "bad.flv"
    bad.write_bytes(b"FLV\x01\x05\x00\x00\x00\x09\x00\x00\x00\x00")
    bmpeg("-i", bad, "-c", "copy", folder / "w.mp4", reject="no packets")
    bad.write_bytes(b"not a video at all")
    bmpeg("-i", bad, "-c", "copy", folder / "w.mp4", reject="not an FLV file")
    whole = folder / "whole.flv"
    whole.write_bytes(b"")
    bmpeg("-i", mpeg4, "-c", "copy", whole, reject="exists")


def damaged(folder):
    source = folder / "good.flv"
    ffmpeg(*picture(seconds="0.6"), *TONE, "-map", "0:v", "-map", "1:a", *X264, *AAC, "-t", "0.6", source)
    whole = source.read_bytes()
    cut = folder / "cut.flv"
    for size in (0, 3, 9, 13, 20, 300, 700, len(whole) // 2, len(whole) - 3):
        cut.write_bytes(whole[:size])
        survives(cut, folder / "cut.mkv", "-c", "copy")
    cut.write_bytes(whole[:len(whole) // 2])
    out = folder / "half.mkv"
    bmpeg("-i", cut, "-c", "copy", out)
    assert 2 < len(packets(out)) < len(packets(source))
    for path in damage(source, folder / "bad.flv", 40, 7):
        survives(path, folder / "bad.mkv", "-c", "copy")
        survives(path, folder / "bad.mp4")
    for path in damage(source, folder / "head.flv", 40, 8, last=700):
        survives(path, folder / "head.mp4", "-c", "copy")


def large(folder):
    """A file of 300 MB goes in and out with little memory."""
    source = folder / "a.mp4"
    ffmpeg("-f", "lavfi", "-i", "color=gray:size=1280x720:rate=25:duration=16,noise=alls=100:allf=t", *X264[:4], "-b:v", "160M", "-bufsize", "160M",
           "-maxrate", "160M", "-pix_fmt", "yuv420p", source)
    assert source.stat().st_size > 256 << 20, source.stat().st_size
    flv, back = folder / "a.flv", folder / "b.mp4"
    for args in (["-i", source, "-c", "copy", flv], ["-i", flv, "-c", "copy", back]):
        subprocess.run([old_tools.binary, *args], check=True, capture_output=True, stdin=subprocess.DEVNULL,
                       preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_DATA, (200 << 20, 200 << 20)))
    same_packets(packets(back), packets(source), "large", 1.01)


if __name__ == "__main__":
    main([copy_into, copy_from_others, copy_out, cuts, convert_in, convert_into, songs, pipes, unsupported, damaged, large], __doc__)
