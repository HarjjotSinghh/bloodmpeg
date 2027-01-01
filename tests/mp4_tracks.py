"""Check the tracks, tags and colours that bmpeg copies into and out of MP4 and MOV against FFmpeg.

Usage: python3 tests/mp4_tracks.py /absolute/path/to/bmpeg

FFmpeg makes the fixtures and the reference files: sound of every kind that goes into MP4 and MOV, files
with several tracks, tags, a cover, chapters, colour information, and files whose media lies behind a hole
of 300 MiB. bmpeg runs with an empty PATH. A copy must hold the same packets at the same times as FFmpeg's
and decode to the same samples. What FFmpeg refuses must be refused with a message and leave no file, and
damaged files must end with exit status 0 or 1, never with a crash.
"""
import json
import os
import random
import struct
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

import mov
from mov import bmpeg, command, ffmpeg, payloads, pixels, probe

PICTURE = ["-f", "lavfi", "-i", "testsrc2=size=160x96:rate=25"]
TONE = ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000"]
NOISE = ["-f", "lavfi", "-i", "anoisesrc=r=48000:a=0.3:seed=7"]
AVC = ["-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-bf", "2", "-pix_fmt", "yuv420p"]
HEVC = ["-c:v", "libx265", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-tag:v", "hvc1",
        "-x265-params", "keyint=25:min-keyint=25:bframes=2:log-level=error"]
MIB = 1 << 20
HOLE = 300 * MIB
# Half of the size that is read into memory at once. The fixtures with a hole are longer than twice this.
MEMORY_CEILING = 128 * MIB
SOUND_KEYS = ("codec_name", "codec_tag_string", "profile", "sample_rate", "channels", "channel_layout",
              "bits_per_sample", "start_pts", "extradata_size")


# ---------------------------------------------------------------- reading files

def info(path):
    """Everything ffprobe says about the streams, the file and the chapters."""
    return json.loads(command("ffprobe", "-v", "error", "-of", "json", "-show_streams", "-show_format",
                              "-show_chapters", str(path)))


def samples(path, *flags, stream="0:a:0"):
    return ffmpeg("-i", str(path), "-map", stream, *flags, "-f", "s16le", "-")


def sound_info(path, stream="a:0"):
    s = probe(path, stream)[0]
    return {k: s.get(k) for k in SOUND_KEYS}


def sound_channels(path, n):
    return probe(path, f"a:{n}")[0]["channels"]


def times(path, stream="a:0"):
    """The time, the size and the length of every packet. The length of the last one is left out,
    because the writers differ in where they say that the sound ends."""
    rows = [(p["pts"], p["size"], p["duration"]) for p in probe(path, stream)[1]]
    return rows[:-1] + [rows[-1][:2]]


def same_sound(out, ref, stream="0"):
    """Same description and same packets at the same times."""
    got, want = sound_info(out, "a:" + stream), sound_info(ref, "a:" + stream)
    if want["channel_layout"] is None and want["channels"] == 1:
        # FFmpeg leaves the place of a single uncompressed channel out of MP4. bmpeg says that it is mono.
        want["channel_layout"] = "mono"
    assert got == want, (got, want)
    assert payloads(out, "0:a:" + stream) == payloads(ref, "0:a:" + stream), "sound packets differ"
    assert times(out, "a:" + stream) == times(ref, "a:" + stream), "sound times differ"


def refused(out, *args):
    bmpeg(*args, str(out), reject=True)
    assert not out.exists(), "a refused job left a file"


# ---------------------------------------------------------------- sound alone

RAW = {"mp3": ["-c:a", "libmp3lame"], "opus": ["-c:a", "libopus"], "flac": ["-c:a", "flac"],
       "ac3": ["-c:a", "ac3"], "wav": ["-c:a", "pcm_s16le"]}


def raw(work, kind):
    path = work / f"raw.{kind}"
    if not path.exists():
        ffmpeg(*NOISE, "-t", "1.3", "-ac", "2", *RAW[kind], str(path))
    return path


def check_into(work, kind, ext):
    """A file of sound copied into MP4 or MOV, and out again."""
    src = raw(work, kind)
    out, ref = work / f"{kind}.{ext}", work / f"{kind}.ref.{ext}"
    bmpeg("-i", str(src), "-c", "copy", str(out))
    ffmpeg("-i", str(src), "-c", "copy", str(ref))
    same_sound(out, ref)
    assert samples(out) == samples(src), ("samples", len(samples(out)), len(samples(src)))
    back, back_ref = work / f"{kind}_{ext}.back.{kind}", work / f"{kind}_{ext}.back.ref.{kind}"
    bmpeg("-i", str(ref), "-vn", "-c:a", "copy", str(back))
    ffmpeg("-i", str(ref), "-vn", "-c:a", "copy", str(back_ref))
    assert payloads(back, "0:a:0") == payloads(back_ref, "0:a:0"), "packets of the way back differ"
    assert samples(back) == samples(back_ref), "samples of the way back differ"


def check_not_into_mov(work, kind):
    src, out = raw(work, kind), work / f"{kind}.refused.mov"
    assert subprocess.run(["ffmpeg", "-nostdin", "-v", "quiet", "-i", str(src), "-c", "copy",
                           str(work / f"{kind}.refused.ref.mov")]).returncode != 0, "FFmpeg writes this now"
    refused(out, "-i", str(src), "-c", "copy")


# How far a sample may be off when decoding starts in the middle. MP3 and Opus round differently once their
# filters have settled, and AC-3 fills quiet bands with noise that depends on what was decoded before. Noise
# that is out of place by one sample is off by thousands.
SETTLED = {"flac": 0, "wav": 0, "mp3": 2, "opus": 2, "ac3": 400}


def check_aac_stays(work, ext):
    """A copy never decodes, so AAC goes into no file of another kind of sound."""
    film, song = work / f"stays.{ext}", work / f"stays.song.{ext}"
    ffmpeg(*PICTURE, *TONE, "-t", "1", *AVC, "-c:a", "aac", str(film))
    ffmpeg("-i", str(film), "-vn", "-c", "copy", str(song))
    for path in (film, song):
        for target in ("wav", "flac", "mp3", "opus", "ogg", "ac3"):
            for flag in ("-c", "-c:a"):
                refused(work / f"stays.refused.{target}", "-i", str(path), flag, "copy")
        out = work / f"{path.stem}.{ext}.m4a"
        bmpeg("-i", str(path), "-vn", "-c:a", "copy", str(out))
        assert payloads(out, "0:a:0") == payloads(film, "0:a:0"), "packets of the copy differ"


def check_only_sound(work, codec, ext, target):
    """A film without a picture gives a file of sound, with and without `-vn`."""
    src = work / f"only.{codec}.to.{target}.{ext}"
    ffmpeg(*TONE, "-t", "1", "-c:a", codec, str(src))
    for i, flags in enumerate((["-c", "copy"], ["-c:a", "copy"], [])):
        out, ref = work / f"only.{codec}.{ext}.{i}.{target}", work / f"only.{codec}.{ext}.{i}.ref.{target}"
        bmpeg("-i", str(src), *flags, str(out))
        # Without `-c` bmpeg copies sound that fits and FFmpeg encodes it again.
        ffmpeg("-i", str(src), "-c", "copy", str(ref))
        same_sound(out, ref)
        assert len(info(out)["streams"]) == 1, "more than the sound"
    out = work / f"only.{codec}.{ext}.new.{target}"
    bmpeg("-i", str(src), "-b:a", "96k", str(out))
    assert sound_info(out)["codec_name"] == "aac"
    assert abs(len(samples(out)) - len(samples(src))) <= 2 * 1024, "the length changed"
    refused(work / f"only.{codec}.{ext}.none.{target}", "-i", str(src), "-an")


def check_song(work, name, target):
    """A song goes into a film file as it is with `-c copy`, and as AAC without."""
    src = work / f"song.{target}.{name}"
    ffmpeg(*TONE, "-t", "1", str(src))
    out, ref = work / f"song.{name}.{target}", work / f"song.{name}.ref.{target}"
    bmpeg("-i", str(src), "-c", "copy", str(out))
    ffmpeg("-i", str(src), "-c", "copy", str(ref))
    assert payloads(out, "0:a:0") == payloads(ref, "0:a:0"), "sound packets differ"
    out = work / f"song.{name}.new.{target}"
    bmpeg("-i", str(src), str(out))
    assert sound_info(out)["codec_name"] == "aac"


def check_raw_cut(work, kind, ext):
    """A cut plays exactly the samples of that part of the source, to the sample."""
    src, out = raw(work, kind), work / f"{kind}.cut.{ext}"
    bmpeg("-ss", "0.3", "-t", "0.5", "-i", str(src), "-c", "copy", str(out))
    got, whole = samples(out), samples(src)
    want = whole[14400 * 4:(14400 + 24000) * 4]
    assert len(got) == len(want), ("length", len(got) // 4, len(want) // 4)
    a, b = memoryview(got).cast("h"), memoryview(want).cast("h")
    worst = max(abs(x - y) for x, y in zip(a, b))
    assert worst <= SETTLED[kind], ("largest difference", worst)


def check_decode(work, kind):
    """Sound of this kind in an MP4 decodes to the samples of FFmpeg."""
    src, out, ref = work / f"{kind}.dec.mp4", work / f"{kind}.dec.wav", work / f"{kind}.dec.ref.wav"
    ffmpeg("-i", str(raw(work, kind)), "-c", "copy", str(src))
    bmpeg("-i", str(src), str(out))
    ffmpeg("-i", str(src), "-c:a", "pcm_s16le", str(ref))
    got, want = samples(out), samples(ref)
    if kind == "opus":
        # FFmpeg does not take the padding off the end here, though it does for the Ogg file.
        assert len(got) == len(samples(raw(work, kind))) < len(want), ("length", len(got) // 4, len(want) // 4)
        want = want[:len(got)]
    assert len(got) == len(want), ("length", len(got) // 4, len(want) // 4)
    a, b = memoryview(got).cast("h"), memoryview(want).cast("h")
    worst = max(abs(x - y) for x, y in zip(a, b))
    if kind == "opus":
        # How close the Opus decoder is to FFmpeg's is tested elsewhere. Here the way out of the MP4 file counts, so
        # the sound must be what the same decoder makes of the Ogg file, to the bit.
        direct = work / "opus.direct.wav"
        bmpeg("-i", str(raw(work, kind)), str(direct))
        assert got == samples(direct), "the Ogg file decodes to something else"
    assert worst <= {"flac": 0, "wav": 0, "mp3": 3, "opus": 64}[kind], ("largest difference", worst)


def check_second_input(work, movie, kind):
    """The sound of a second file goes next to copied video."""
    out, ref = work / f"second_{kind}.mp4", work / f"second_{kind}.ref.mp4"
    flags = ["-i", str(movie), "-i", str(raw(work, kind)), "-map", "0:v:0", "-map", "1:a:0", "-c", "copy"]
    bmpeg(*flags, str(out))
    ffmpeg(*flags, str(ref))
    assert mov.stream_kinds(out) == mov.stream_kinds(ref) == ["video", "audio"]
    same_sound(out, ref)
    assert payloads(out) == payloads(ref) and pixels(out) == pixels(ref), "video differs"


# ---------------------------------------------------------------- uncompressed sound

def check_pcm(work, codec, channels, ext, target):
    """Uncompressed sound keeps its format on copy, and its samples when decoded."""
    name = f"{codec}_{channels}_{ext}"
    src = work / f"{name}.{ext}"
    ffmpeg(*NOISE, "-t", "0.7", "-ac", str(channels), "-c:a", codec, str(src))
    out, ref = work / f"{name}.to.{target}", work / f"{name}.to.ref.{target}"
    bmpeg("-i", str(src), "-c", "copy", str(out))
    ffmpeg("-i", str(src), "-c", "copy", str(ref))
    same_sound(out, ref)
    assert ffmpeg("-i", str(out), "-f", "f64le", "-") == ffmpeg("-i", str(src), "-f", "f64le", "-"), "samples differ"
    wav, wav_ref = work / f"{name}.wav", work / f"{name}.ref.wav"
    bmpeg("-i", str(src), str(wav))
    double = codec.startswith("pcm_f64")
    small = double or codec.startswith("pcm_s") and channels < 3
    ffmpeg("-i", str(src), "-c:a", "pcm_s16le" if small else codec.replace("be", "le"), str(wav_ref))
    assert probe(wav, "a:0")[0]["channels"] == channels
    got, want = samples(wav), samples(wav_ref)
    if double:
        # bmpeg makes 32-bit floats of them first, so the last bit may be rounded the other way.
        assert len(got) == len(want) and max(
            abs(a - b) for a, b in zip(memoryview(got).cast("h"), memoryview(want).cast("h"))) <= 1, "decoded samples differ"
    else:
        assert got == want, "decoded samples differ"


# ---------------------------------------------------------------- several tracks

def many(work):
    """One video track and three kinds of sound, each with its own language and title."""
    path = work / "many.mp4"
    ffmpeg(*PICTURE, *TONE, *NOISE, "-t", "2", "-map", "0:v", "-map", "1:a", "-map", "2:a", "-map", "1:a", *AVC,
           "-c:a:0", "aac", "-c:a:1", "ac3", "-ac:a:1", "6", "-c:a:2", "libmp3lame",
           "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=deu", "-metadata:s:a:2", "language=fra",
           "-metadata:s:a:1", "handler_name=Surround", str(path))
    return path


def tracks(path):
    keep = ("codec_type", "codec_name", "codec_tag_string", "channels", "width", "height", "disposition")
    return [{**{k: s.get(k) for k in keep}, "language": s.get("tags", {}).get("language"),
             "name": s.get("tags", {}).get("handler_name")} for s in info(path)["streams"]]


def check_many(work, src, label, *maps, ext="mp4"):
    out, ref = work / f"many_{label}.{ext}", work / f"many_{label}.ref.{ext}"
    bmpeg("-i", str(src), *maps, "-c", "copy", str(out))
    ffmpeg("-i", str(src), *maps, "-c", "copy", str(ref))
    got, want = tracks(out), tracks(ref)
    if ext == "mov":
        # FFmpeg only writes the languages that old Mac files have a number for, and drops this one.
        assert [t["language"] for t in want] == [None, "eng", None, "fra"], want
        want[2]["language"] = "deu"
    assert got == want, (got, want)
    kinds = mov.stream_kinds(ref)
    if "video" in kinds:
        assert payloads(out) == payloads(ref) and pixels(out) == pixels(ref), "video differs"
        assert [p["pts"] for p in probe(out)[1]] == [p["pts"] for p in probe(ref)[1]], "video times differ"
    for n in range(kinds.count("audio")):
        same_sound(out, ref, str(n))
        # FFmpeg's copy of the AC-3 track plays 512 samples past the end of the source, so the source counts.
        got, want = (samples(p, stream=f"0:a:{n}") for p in (out, ref))
        assert len(got) > 90000 and want[:len(got)] == got, ("samples of track", n, len(got), len(want))
        assert len(want) - len(got) in (0, 512 * 2 * sound_channels(ref, n)), ("samples of track", n, len(got), len(want))


def check_many_wav(work, src):
    """A mapped track is the one that is decoded."""
    out, ref = work / "third.wav", work / "third.ref.wav"
    bmpeg("-i", str(src), "-map", "0:a:2", str(out))
    ffmpeg("-i", str(src), "-map", "0:a:2", "-c:a", "pcm_s16le", str(ref))
    got, want = memoryview(samples(out)).cast("h"), memoryview(samples(ref)).cast("h")
    assert len(got) == len(want), (len(got), len(want))
    assert max(abs(x - y) for x, y in zip(got, want)) <= 3, "samples differ"


def check_missing(work, src):
    refused(work / "missing.mp4", "-i", str(src), "-map", "0:v:0", "-map", "0:a:3", "-c", "copy")
    refused(work / "missing.wav", "-i", str(src), "-map", "0:a:3")


# ---------------------------------------------------------------- tags, covers, chapters, colours

def tags(path):
    found = {k: v for k, v in info(path)["format"].get("tags", {}).items() if k != "encoder"}
    return {k: v for k, v in found.items() if k not in ("major_brand", "minor_version", "compatible_brands")}


def tagged(work, ext):
    path = work / f"tagged.{ext}"
    if path.exists():
        return path
    ffmpeg(*PICTURE, *TONE, "-t", "1", *AVC, "-c:a", "aac", "-metadata", "title=Ein Käfer", "-metadata", "artist=Someone",
           "-metadata", "comment=made here", "-metadata", "date=2024", "-metadata", "genre=Film",
           "-metadata", "album=Set", "-metadata", "track=3/9", str(path))
    return path


def check_tags(work, ext, target):
    src = tagged(work, ext)
    for label, flags in (("kept", []), ("given", ["-metadata", "title=Other", "-metadata", "copyright=None"])):
        out, ref = work / f"{ext}_{label}.{target}", work / f"{ext}_{label}.ref.{target}"
        bmpeg("-i", str(src), "-c", "copy", *flags, str(out))
        ffmpeg("-i", str(src), "-c", "copy", *flags, str(ref))
        assert tags(out) == tags(ref) and tags(out)["artist"] == "Someone", (label, tags(out), tags(ref))


def covered(work):
    picture, path = work / "cover.png", work / "covered.mp4"
    ffmpeg("-f", "lavfi", "-i", "testsrc=size=64x64", "-frames:v", "1", str(picture))
    ffmpeg(*PICTURE, *TONE, "-i", str(picture), "-t", "1", "-map", "0", "-map", "1", "-map", "2", *AVC, "-c:v:1", "copy",
           "-c:a", "aac", "-disposition:v:1", "attached_pic", str(path))
    return path


def check_cover(work):
    """The cover goes along with -map 0 and with sound alone, and is left out otherwise, as FFmpeg does."""
    src = covered(work)
    song = work / "song.m4a"
    ffmpeg("-i", str(src), "-map", "0:a", "-map", "0:v:1", "-c", "copy", "-disposition:v:0", "attached_pic", str(song))
    for label, source, flags, ext in (("all", src, ["-map", "0"], "mp4"), ("default", src, [], "mp4"),
                                      ("none", src, ["-vn"], "m4a"), ("song", song, [], "m4a")):
        out, ref = work / f"cover_{label}.{ext}", work / f"cover_{label}.ref.{ext}"
        bmpeg("-i", str(source), *flags, "-c", "copy", str(out))
        ffmpeg("-i", str(source), *flags, "-c", "copy", str(ref))
        a, b = info(out)["streams"], info(ref)["streams"]
        rows = [[(s["codec_name"], s["disposition"]["attached_pic"]) for s in streams] for streams in (a, b)]
        assert sorted(rows[0]) == sorted(rows[1]), (label, rows)
        for s in a:
            if s["disposition"]["attached_pic"]:
                data = ffmpeg("-i", str(out), "-map", f"0:{s['index']}", "-c", "copy", "-f", "image2pipe", "-")
                assert data == (work / "cover.png").read_bytes(), (label, "cover bytes differ")


def check_chapters(work):
    text, src = work / "chapters.txt", work / "chapters.mp4"
    text.write_text(";FFMETADATA1\n" + "".join(
        f"[CHAPTER]\nTIMEBASE=1/1000\nSTART={a}\nEND={b}\ntitle={name}\n"
        for a, b, name in ((0, 1000, "Start"), (1000, 2500, "Middle"), (2500, 4000, "Ende ü"))))
    ffmpeg(*PICTURE, *TONE, "-i", str(text), "-t", "4", "-map", "0", "-map", "1", "-map_chapters", "2", *AVC,
           "-c:a", "aac", str(src))

    def chapters(path):
        return [(round(float(c["start_time"]), 2), c.get("tags", {}).get("title")) for c in info(path)["chapters"]]

    for label, flags in (("whole", []), ("cut", ["-ss", "1.6", "-t", "1.4"])):
        out, ref = work / f"chapters_{label}.mp4", work / f"chapters_{label}.ref.mp4"
        bmpeg(*flags, "-i", str(src), "-c", "copy", str(out))
        ffmpeg(*flags, "-i", str(src), "-c", "copy", str(ref))
        assert chapters(out) == chapters(ref) and chapters(out), (label, chapters(out), chapters(ref))


COLOURS = ("color_range", "color_space", "color_transfer", "color_primaries", "sample_aspect_ratio",
           "display_aspect_ratio", "pix_fmt", "profile", "level", "width", "height", "field_order")


def check_colours(work, codec, label, ext, target):
    """The colr and pasp boxes and the parameter sets go along."""
    src = work / f"colour_{label}.{ext}"
    if not src.exists():
        look = "setsar=4/3,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv"
        ffmpeg(*PICTURE, "-t", "1", "-vf", look, *codec, str(src))
    out, ref = work / f"colour_{label}_{ext}.to.{target}", work / f"colour_{label}_{ext}.ref.{target}"
    bmpeg("-i", str(src), "-c", "copy", str(out))
    ffmpeg("-i", str(src), "-c", "copy", str(ref))
    got, want = ({k: probe(p)[0].get(k) for k in COLOURS} for p in (out, ref))
    assert got == want and got["color_primaries"] == "bt709" and got["sample_aspect_ratio"] == "4:3", (got, want)
    # ffprobe may take these from the parameter sets, so the boxes are compared too.
    for box in (b"colr", b"pasp"):
        assert payload(out, box) == payload(ref, box), (box, payload(out, box), payload(ref, box))


def check_raw_look(work, label, shape, x265):
    """The shape of the pixels and the colours of raw HEVC are in its parameter set and go into the MP4 file."""
    src, out, ref = (work / f"look_{label}.{end}" for end in ("hevc", "mp4", "ref.mp4"))
    ffmpeg(*PICTURE, "-frames:v", "10", "-vf", f"setsar={shape}", "-c:v", "libx265", "-pix_fmt", "yuv420p", "-x265-params",
           ":".join(["log-level=error", *x265]), str(src))
    bmpeg("-i", str(src), "-c", "copy", str(out))
    ffmpeg("-i", str(src), "-c", "copy", str(ref))
    for box in (b"colr", b"pasp"):
        assert payload(out, box) == payload(ref, box), (box, payload(out, box), payload(ref, box))
    got, want = ({k: probe(p)[0].get(k) for k in COLOURS if k != "field_order"} for p in (out, ref))
    assert got == want, (got, want)


def payload(path, kind):
    """What the first box of this name holds, or None."""
    data = path.read_bytes()
    at = data.index(b"moov")
    at = data.find(kind, at)
    if at < 0:
        return None
    return data[at + 4:at - 4 + struct.unpack_from(">I", data, at - 4)[0]]


# ---------------------------------------------------------------- fragments

def check_fragments(work, codec, label, flags):
    """A fragmented file is copied with the times and the key frames that FFmpeg finds in it."""
    whole, src = work / f"whole_{label}.mp4", work / f"{label}_{flags}.mp4"
    if not whole.exists():
        ffmpeg(*PICTURE, *TONE, "-t", "2", *codec, "-c:a", "aac", str(whole))
    ffmpeg("-i", str(whole), "-c", "copy", "-movflags", flags, str(src))
    out, ref = work / f"{label}_{flags}.out.mp4", work / f"{label}_{flags}.ref.mp4"
    bmpeg("-i", str(src), "-c", "copy", str(out))
    # Without -xerror, because the sound of frag_every_frame has two packets at one time, which FFmpeg corrects
    # with a warning.
    command("ffmpeg", "-nostdin", "-v", "quiet", "-i", str(src), "-c", "copy", str(ref))
    assert payloads(out) == payloads(ref) and pixels(out) == pixels(ref), "video differs"
    assert payloads(out, "0:a:0") == payloads(ref, "0:a:0"), "sound packets differ"
    keys = [[p["key"] for p in probe(p)[1]] for p in (out, ref)]
    assert keys[0] == keys[1] and sum(keys[0]) == 2, ("key frames", keys)
    # Seconds between the first picture and the first sound, and from picture to picture.
    apart, steps = [], []
    for path in (out, ref):
        shown = sorted(p["pts"] for p in probe(path)[1])
        apart.append(probe(path, "a:0")[1][0]["pts"] - shown[0])
        steps.append([b - a for a, b in zip(shown, shown[1:])])
    assert abs(apart[0] - apart[1]) < 0.002, ("sound against picture", apart)
    assert all(abs(a - b) < 0.002 for a, b in zip(*steps)), ("picture times", steps)


# ---------------------------------------------------------------- large files

def boxes(data, at=0, end=None):
    end = len(data) if end is None else end
    while at < end:
        size, kind = struct.unpack_from(">I4s", data, at)
        assert size >= 8, "a box with a 64-bit size in a small fixture"
        yield kind, at, at + size
        at += size


def moved(data, at, end, room):
    """The boxes from `at` to `end` with every chunk offset moved by `room`."""
    out = bytearray(data[at:end])
    for kind, a, b in boxes(data, at, end):
        if kind in (b"moov", b"trak", b"mdia", b"minf", b"stbl"):
            out[a + 8 - at:b - at] = moved(data, a + 8, b, room)
        elif kind == b"stco":
            count = struct.unpack_from(">I", data, a + 12)[0]
            offsets = struct.unpack_from(f">{count}I", data, a + 16)
            struct.pack_into(f">{count}I", out, a + 16 - at, *(o + room for o in offsets))
    return bytes(out)


def widen(src, out):
    """A copy with a hole in front of the media, or between the fragments. The hole takes no disk space."""
    data = src.read_bytes()
    layout = list(boxes(data))
    if any(kind == b"moof" for kind, _, _ in layout):
        # The offsets count from each moof box, so the later ones may move.
        at = [a for kind, a, _ in layout if kind == b"moof"][1]
        rest = data[at:]
    else:
        at = next(a for kind, a, _ in layout if kind == b"mdat")
        index = next((a, b) for kind, a, b in layout if kind == b"moov")
        assert index[0] > at, "the index comes last"
        rest = data[at:index[0]] + moved(data, *index, HOLE)
    with open(out, "wb") as f:
        f.write(data[:at] + struct.pack(">I4s", HOLE, b"free"))
        f.seek(at + HOLE)
        f.write(rest)
    assert os.stat(out).st_blocks * 512 < 32 * MIB, "this file system did not keep the hole"
    return out


def measured(*args):
    """Runs bmpeg and returns its peak memory in bytes."""
    with tempfile.TemporaryFile() as errors:
        child = subprocess.Popen([mov.binary, *map(str, args)], env={"PATH": "/nonexistent"}, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=errors)
        _, status, usage = os.wait4(child.pid, 0)
        child.returncode = os.waitstatus_to_exitcode(status)
        errors.seek(0)
        assert child.returncode == 0, (args, child.returncode, errors.read())
    # macOS counts bytes, Linux counts kibibytes.
    return usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024)


def check_large(work, codec, label, ext, *form):
    """The large file gives the bytes of the small one, for copies, cuts and decoding, in little memory."""
    small, large = work / f"small_{label}.{ext}", work / f"large_{label}.{ext}"
    ffmpeg(*PICTURE, *TONE, "-t", "3", *codec, "-c:a", "aac", *form, str(small))
    widen(small, large)
    assert pixels(large) == pixels(small), "the fixture is broken"
    jobs = [("copy", ["-c", "copy"], "mp4"), ("mov", ["-c", "copy"], "mov"), ("cut", ["-c", "copy"], "mp4"),
            ("sound", ["-vn"], "wav")]
    if codec is AVC:
        jobs.append(("pictures", ["-c:v", "ffv1", "-an"], "mkv"))
    for job, flags, target in jobs:
        cut = ["-ss", "1.3"] if job == "cut" else []
        a, b = (work / f"{label}_{job}_{size}.{target}" for size in ("small", "large"))
        bmpeg(*cut, "-i", str(small), *flags, str(a))
        peak = measured(*cut, "-i", large, *flags, b)
        assert a.read_bytes() == b.read_bytes(), (job, "the large file gives other bytes")
        assert peak <= MEMORY_CEILING, (job, f"{peak / MIB:.0f} MiB of memory")
        if target != "wav":
            ref = work / f"{label}_{job}.ref.{target}"
            ffmpeg(*cut, "-i", str(large), *flags, str(ref))
            assert pixels(b) == pixels(ref), (job, "pictures differ from FFmpeg's")
    large.unlink()


# ---------------------------------------------------------------- damage

def survives(*args):
    result = subprocess.run([mov.binary, *map(str, args)], env={"PATH": "/nonexistent"}, stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=60)
    assert result.returncode in (0, 1), (args, result.returncode, result.stderr[-300:])
    assert result.returncode == 0 or b"bmpeg:" in result.stderr, (args, result.stderr[-300:])
    return result.returncode


def check_damage(work, src, label):
    """Bytes of the index changed at random: the file is read or refused, and a refusal leaves nothing."""
    data = src.read_bytes()
    index = next((a, b) for kind, a, b in boxes(data) if kind == b"moov")
    pick = random.Random(label)
    codes = []
    for i in range(60):
        broken = bytearray(data)
        for _ in range(pick.randint(1, 4)):
            broken[pick.randrange(*index)] = pick.choice((0, 1, 0x7F, 0x80, 0xFF, pick.randrange(256)))
        path = work / f"{label}.broken.mp4"
        path.write_bytes(broken)
        for name, flags in (("copy.mp4", ["-map", "0", "-c", "copy"]), ("out.wav", ["-vn"])):
            out = work / f"{label}.broken.{name}"
            code = survives("-i", path, *flags, out)
            assert out.exists() == (code == 0), (i, name, "exit status and file do not agree")
            out.unlink(missing_ok=True)
            codes.append(code)
    assert 0 in codes and 1 in codes, "the damage does nothing, or everything"


def check_cut_short(work, src, label):
    """The index comes last, so a file without its end has none."""
    data = src.read_bytes()
    for size in (0, 7, 40, len(data) // 2, len(data) - 1):
        path = work / f"{label}.short.mp4"
        path.write_bytes(data[:size])
        refused(work / f"{label}.short.out.mp4", "-i", str(path), "-map", "0", "-c", "copy")


# ---------------------------------------------------------------- the list

def tests(work):
    src = many(work)
    for kind in RAW:
        yield f"{kind} into MP4 and back", lambda k=kind: check_into(work, k, "mp4")
        yield f"{kind} cut into MP4", lambda k=kind: check_raw_cut(work, k, "mp4")
    for kind in ("mp3", "ac3", "wav"):
        yield f"{kind} into MOV and back", lambda k=kind: check_into(work, k, "mov")
    for kind in ("opus", "flac"):
        yield f"{kind} into MOV is refused", lambda k=kind: check_not_into_mov(work, k)
    for ext in ("mp4", "mov"):
        yield f"AAC of a {ext} goes into no other kind of sound", lambda e=ext: check_aac_stays(work, e)
    for codec, ext, target in (("aac", "mp4", "mp4"), ("aac", "mov", "mp4"), ("aac", "mp4", "mov"), ("ac3", "mp4", "mp4")):
        yield f"{codec} alone, {ext} to {target}", lambda a=(codec, ext, target): check_only_sound(work, *a)
    for name in ("m4a", "aac", "wav"):
        for target in ("mp4", "mov"):
            yield f"a {name} song into {target}", lambda a=(name, target): check_song(work, *a)
    for kind in ("mp3", "opus", "flac", "wav"):
        yield f"{kind} in MP4 decoded", lambda k=kind: check_decode(work, k)
    for kind in ("mp3", "opus", "flac", "ac3"):
        yield f"{kind} next to copied video", lambda k=kind: check_second_input(work, src, k)
    for codec, channels, ext, target in (
            ("pcm_f32le", 2, "mov", "mp4"), ("pcm_f32le", 2, "mp4", "mov"), ("pcm_s16le", 6, "mov", "mp4"),
            ("pcm_s24le", 6, "mp4", "mov"), ("pcm_s24be", 2, "mov", "mov"), ("pcm_f64le", 2, "mov", "mp4"),
            ("pcm_s32le", 4, "mov", "mov"), ("pcm_s16le", 1, "mp4", "mp4")):
        yield f"{codec}, {channels} channels, {ext} to {target}", \
            lambda a=(codec, channels, ext, target): check_pcm(work, *a)
    yield "every track", lambda: check_many(work, src, "all", "-map", "0")
    yield "every track into MOV", lambda: check_many(work, src, "all_mov", "-map", "0", ext="mov")
    yield "the default tracks", lambda: check_many(work, src, "default")
    yield "one mapped track of sound", lambda: check_many(work, src, "third", "-map", "0:v:0", "-map", "0:a:2")
    yield "two mapped tracks of sound", lambda: check_many(work, src, "two", "-map", "0:v:0", "-map", "0:a:1", "-map", "0:a:0")
    yield "a mapped track decoded", lambda: check_many_wav(work, src)
    yield "a track that is not there", lambda: check_missing(work, src)
    for ext, target in (("mp4", "mp4"), ("mov", "mov"), ("mp4", "mov"), ("mov", "mp4")):
        yield f"tags, {ext} to {target}", lambda a=(ext, target): check_tags(work, *a)
    yield "covers", lambda: check_cover(work)
    yield "chapters", lambda: check_chapters(work)
    for codec, label in ((AVC, "avc"), (HEVC, "hevc")):
        for ext, target in (("mp4", "mp4"), ("mp4", "mov"), ("mov", "mp4")):
            yield f"{label} colours, {ext} to {target}", lambda a=(codec, label, ext, target): check_colours(work, *a)
    for label, shape, x265 in (
            ("plain", "1", []), ("shape", "4/3", []), ("odd_shape", "7/5", []),
            ("hdr", "1", ["colorprim=bt2020", "transfer=smpte2084", "colormatrix=bt2020nc", "range=full"]),
            ("partial", "1", ["transfer=bt709"]), ("range", "1", ["range=full"]),
            ("both", "16/11", ["colorprim=bt709", "transfer=bt709", "colormatrix=bt709"])):
        yield f"look of raw HEVC, {label}", lambda a=(label, shape, x265): check_raw_look(work, *a)
    for codec, label in ((AVC, "avc"), (HEVC, "hevc")):
        for flags in ("frag_keyframe+empty_moov", "frag_keyframe", "frag_every_frame", "frag_every_frame+empty_moov",
                      "frag_keyframe+delay_moov", "dash+frag_keyframe"):
            yield f"{label} fragments, {flags}", lambda a=(codec, label, flags): check_fragments(work, *a)
    yield "MOV above 256 MiB", lambda: check_large(work, AVC, "mov", "mov")
    yield "HEVC MP4 above 256 MiB", lambda: check_large(work, HEVC, "hevc", "mp4")
    yield "fragmented MP4 above 256 MiB", lambda: check_large(
        work, AVC, "fragments", "mp4", "-movflags", "frag_keyframe+empty_moov+default_base_moof")
    yield "damaged index", lambda: check_damage(work, src, "many")
    yield "file without its end", lambda: check_cut_short(work, src, "many")


def main():
    failures = 0
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        for name, run in tests(work):
            try:
                run()
                print(f"ok   {name}", flush=True)
            except Exception:
                failures += 1
                print(f"FAIL {name}", flush=True)
                traceback.print_exc()
    print(f"mp4_tracks: {failures} failed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    mov.binary = sys.argv[1]
    assert os.path.isabs(mov.binary), "pass the absolute path of the bmpeg binary"
    main()
