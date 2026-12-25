"""Check edit lists, late tracks and turned pictures of MP4 and MOV files against FFmpeg.

Usage: python3 tests/mp4_edits.py /absolute/path/to/bmpeg

FFmpeg makes files whose edit list hides the first pictures, hides the end, or starts a track late,
for H.264 and HEVC with B-frames, and files with every display matrix that FFmpeg turns by itself.
bmpeg also makes its own cuts. It runs with an empty PATH. A decode must give the same pictures at the
same times as FFmpeg, and the same number of samples. A copy must hold the same packets at the same
times. Damaged edit lists must be refused or read, and never crash.
"""
import os
import struct
import sys
import tempfile
import traceback
from pathlib import Path

import mov
from mov import bmpeg, ffmpeg, payloads, probe, wav_samples

SIZE = ["-f", "lavfi", "-i", "testsrc2=size=160x96:rate=25"]
SOUND = ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000"]
AVC = ["-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-bf", "2", "-pix_fmt", "yuv420p"]
HEVC = ["-c:v", "libx265", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-tag:v", "hvc1",
        "-x265-params", "keyint=25:min-keyint=25:bframes=2:log-level=error"]


def source(work, name, codec=AVC, seconds="4"):
    path = work / name
    ffmpeg(*SIZE, *SOUND, "-t", seconds, *codec, "-c:a", "aac", "-ac", "2", str(path))
    return path


def shown(path, *flags):
    """The time and the hash of every picture that plays, in milliseconds."""
    out = ffmpeg(*flags, "-i", str(path), "-map", "0:v:0", "-fps_mode", "passthrough", "-pix_fmt", "yuv420p",
                 "-enc_time_base", "1:1000", "-f", "framemd5", "-").decode()
    rows = [line.split(",") for line in out.splitlines() if line and not line.startswith("#")]
    return [(int(r[2]), r[5].strip()) for r in rows]


def near(got, want, slack=1):
    """The same pictures, at the same times up to the rounding of Matroska."""
    assert len(got) == len(want), ("pictures", len(got), len(want))
    for i, (a, b) in enumerate(zip(got, want)):
        assert a[1] == b[1], ("picture", i)
        assert abs(a[0] - b[0]) <= slack, ("time of picture", i, a[0], b[0])


def check_pictures(work, src, label, *flags):
    """Decoded to FFV1, the pictures and the times are those of FFmpeg."""
    out, ref = work / f"{label}.mkv", work / f"{label}.ref.mkv"
    bmpeg(*flags, "-i", str(src), "-c:v", "ffv1", "-an", str(out))
    ffmpeg(*flags, "-i", str(src), "-c:v", "ffv1", "-an", str(ref))
    near(shown(out), shown(ref))


def check_sound(work, src, label, *flags, padding=0):
    """Decoded to WAV, the sound has the samples of FFmpeg, up to the rounding of the AAC decoder.

    FFmpeg plays the end that the edit list hides when the track starts late. bmpeg leaves out these
    `padding` samples, which the encoder added to fill its last packet.
    """
    out, ref = work / f"{label}.wav", work / f"{label}.ref.wav"
    bmpeg(*flags, "-i", str(src), str(out))
    ffmpeg(*flags, "-i", str(src), "-vn", "-c:a", "pcm_s16le", str(ref))
    got, want = wav_samples(out), wav_samples(ref)
    assert got[0] == want[0], (got[0], want[0])
    assert len(got[1]) + padding * 4 == len(want[1]), ("length", len(got[1]), len(want[1]))
    a, b = memoryview(got[1]).cast("h"), memoryview(want[1]).cast("h")
    # The first packet after a cut has nothing to overlap with in either decoder.
    worst = max((abs(x - y) for x, y in zip(a[4096:], b[4096:])), default=0)
    assert worst <= 2, ("largest difference", worst)


def check_copy(work, src, label, *flags, sound=True, ext="mp4", like=None):
    """A copy has the packets of FFmpeg's copy at the same times, and shows the same pictures, or
    those of the file `like`."""
    out, ref = work / f"{label}.{ext}", work / f"{label}.ref.{ext}"
    bmpeg(*flags, "-i", str(src), "-c", "copy", str(out))
    ffmpeg(*flags, "-i", str(src), "-c", "copy", str(ref))
    for stream in ("v:0", "a:0") if sound else ("v:0",):
        assert payloads(out, "0:" + stream) == payloads(ref, "0:" + stream), f"{stream} packets differ"
        a, b = probe(out, stream)[1], probe(ref, stream)[1]
        assert [p["pts"] for p in a] == [p["pts"] for p in b], f"{stream} times differ"
        assert [p["key"] for p in a] == [p["key"] for p in b], f"{stream} key flags differ"
    near(shown(out), shown(like or ref))
    return out


def check_own_cut(work, src, label):
    """bmpeg reads back its own cut between keyframes, and copies it once more."""
    own = work / f"{label}.own.mp4"
    bmpeg("-ss", "1.3", "-i", str(src), "-c", "copy", str(own))
    check_pictures(work, own, f"{label}_read")
    check_sound(work, own, f"{label}_read")
    check_copy(work, own, f"{label}_again")
    check_pictures(work, own, f"{label}_seek", "-ss", "0.5", "-t", "0.6")


def edit(path, out, track, media_time=None, duration=None):
    """Writes a copy of a file with other numbers in the edit list of a track, counted from zero."""
    data = bytearray(path.read_bytes())
    at = -1
    for _ in range(track + 1):
        at = data.index(b"elst", at + 1)
    assert data[at + 4] == 0 and struct.unpack_from(">I", data, at + 8)[0] == 1, "one short entry expected"
    if duration is not None:
        struct.pack_into(">I", data, at + 12, duration)
    if media_time is not None:
        struct.pack_into(">i", data, at + 16, media_time)
    out.write_bytes(data)
    return out


def check_starts(work, src):
    """An edit that starts on a picture, inside one, and before the first."""
    first = min(p["pts"] for p in probe(src)[1])
    assert first == 0
    for media in (0, 512, 1024, 1124, 1536, 1724, 7268):
        cut = edit(src, work / f"start{media}.mp4", 0, media)
        check_pictures(work, cut, f"start{media}")
        # The edit from 0 ends before the last two pictures. FFmpeg's copy of it shows one of them again,
        # and ours shows what FFmpeg shows of the file itself.
        check_copy(work, cut, f"start{media}_copy", sound=False, like=cut)


def check_end(work, src):
    """An edit that ends before the pictures do."""
    cut = edit(src, work / "end.mp4", 0, None, 1500)
    check_pictures(work, cut, "end")


def late(work, src, name, video, sound):
    """A file where the tracks start at these seconds."""
    path = work / name
    ffmpeg("-itsoffset", video, "-i", str(src), "-itsoffset", sound, "-i", str(src),
           "-map", "0:v", "-map", "1:a", "-c", "copy", str(path))
    return path


def check_late(work, src):
    """Tracks that start late keep their distance, in a copy, decoded, and in new H.264 with sound."""
    for label, video, sound in (("late_sound", "0", "0.7"), ("late_video", "0.6", "0")):
        path = late(work, src, f"{label}.src.mp4", video, sound)
        check_pictures(work, path, label)
        check_copy(work, path, f"{label}_copy")
        check_sound(work, path, label, padding=512 if sound != "0" else 0)
        for extra in ([], ["-c:a", "aac"], ["-ss", "1"]):
            out, ref = work / f"{label}{len(extra)}{''.join(extra)[:3]}.enc.mp4", work / "ref.enc.mp4"
            cut = extra if extra[:1] == ["-ss"] else []
            codec = extra if extra[:1] == ["-c:a"] else []
            bmpeg(*cut, "-i", str(path), *codec, str(out))
            ffmpeg("-y", *cut, "-i", str(path), *codec, str(ref))
            for stream in ("v:0", "a:0"):
                a, b = begin(out, stream), begin(ref, stream)
                assert abs(a - b) < 0.05, (label, extra, stream, float(a), float(b))


def begin(path, stream):
    """When the first packet of a stream that plays starts, in seconds."""
    return min(p["pts"] for p in probe(path, stream)[1] if p["pts"] >= 0)


def check_turns(work, src):
    """The pictures of a turned track are turned, and a copy keeps the matrix."""
    for name, flags in (("90", ["-display_rotation", "90"]), ("180", ["-display_rotation", "180"]),
                        ("270", ["-display_rotation", "270"]), ("h", ["-display_hflip"]), ("v", ["-display_vflip"]),
                        ("90h", ["-display_rotation", "90", "-display_hflip"])):
        path = work / f"turn{name}.mp4"
        ffmpeg(*flags, "-i", str(src), "-c", "copy", str(path))
        check_pictures(work, path, f"turn{name}")
        out = check_copy(work, path, f"turn{name}_copy")
        assert matrix(out) == matrix(path), "the matrix changed"
        turned = work / f"turn{name}.small.mkv"
        bmpeg("-i", str(path), "-vf", "scale=80:48", "-c:v", "ffv1", "-an", str(turned))
        info = probe(turned)[0]
        assert (info["width"], info["height"]) == (80, 48), info
    odd = work / "turn30.mp4"
    ffmpeg("-display_rotation", "30", "-i", str(src), "-c", "copy", str(odd))
    bmpeg("-i", str(odd), "-an", str(work / "turn30.mkv"), reject=True)


def matrix(path):
    data = path.read_bytes()
    at = data.index(b"tkhd")
    return data[at + 44:at + 80]


def check_twice(work, src):
    """Of two pictures that FFmpeg shows at the same time only the last one plays, and all others keep
    their times. FFmpeg writes such files now and then with `-movflags frag_every_frame` and B-frames.
    Its own encoder plays both and everything after them a frame late. A copy keeps both."""
    data = src.read_bytes()
    at = data.index(b"ctts")
    entries = [struct.unpack_from(">II", data, at + 12 + 8 * i) for i in range(struct.unpack_from(">I", data, at + 8)[0])]
    for name, n in (("early", 0), ("middle", 7), ("late", len(entries) - 9)):
        n = next(i for i in range(n, len(entries)) if entries[i][0] == 1)
        twice = bytearray(data)
        struct.pack_into(">I", twice, at + 16 + 8 * n, entries[n][1] + 512)
        path = work / f"twice_{name}.mp4"
        path.write_bytes(twice)
        pictures = shown(path)
        want = list(dict(pictures).items())
        assert len(want) == len(pictures) - 1, "the fixture has no two pictures at the same time"
        out, copy = work / f"twice_{name}.mkv", work / f"twice_{name}_copy.mp4"
        bmpeg("-i", str(path), "-c:v", "ffv1", "-an", str(out))
        near(shown(out), want)
        bmpeg("-i", str(path), "-c", "copy", str(copy))
        assert shown(copy) == pictures, "a copy lost a picture"


def check_damaged(work, src):
    """Edit lists with impossible numbers end in a message or a file, and never in a crash."""
    end = 1 << 31
    for i, (media, duration) in enumerate(((-2, None), (-end, None), (end - 1, None), (None, 0), (None, 2 * end - 1), (end - 1, 1))):
        for ext, flags in (("mkv", ["-an"]), ("mp4", ["-c", "copy"]), ("wav", [])):
            path = edit(src, work / "bad.mp4", 1 if ext == "wav" else 0, media, duration)
            out = work / f"bad{i}.{ext}"
            result = mov.subprocess.run([mov.binary, "-i", str(path), *flags, str(out)], env={"PATH": "/nonexistent"},
                                        stdin=mov.subprocess.DEVNULL, capture_output=True, timeout=60)
            assert result.returncode in (0, 1), (media, duration, ext, result.returncode, result.stderr)
            assert result.returncode == 0 or b"bmpeg:" in result.stderr and not out.exists(), result.stderr
    bmpeg("-i", str(edit(src, work / "past.mp4", 0, end - 1)), "-an", str(work / "past.mkv"), reject=True)


def tests(work):
    src = source(work, "avc.mp4")
    hevc = source(work, "hevc.mp4", HEVC)
    yield "edits that start anywhere", lambda: check_starts(work, src)
    yield "an edit that ends early", lambda: check_end(work, src)
    yield "own cut read back", lambda: check_own_cut(work, src, "avc")
    yield "own HEVC cut read back", lambda: check_own_cut(work, hevc, "hevc")
    yield "FFmpeg cut read back", lambda: check_foreign(work, src, "avc")
    yield "FFmpeg HEVC cut read back", lambda: check_foreign(work, hevc, "hevc")
    yield "tracks that start late", lambda: check_late(work, src)
    yield "turned pictures", lambda: check_turns(work, src)
    yield "two pictures at the same time", lambda: check_twice(work, src)
    yield "lossless H.264", lambda: check_lossless(work)
    yield "fragments with an empty edit", lambda: check_fragments(work)
    yield "damaged edit lists", lambda: check_damaged(work, src)


def check_lossless(work):
    """x264 names lossless 4:2:0 video profile 244. Copies keep it, also into Matroska and after a cut."""
    src = source(work, "lossless.mp4", ["-c:v", "libx264", "-qp", "0", "-preset", "ultrafast", "-g", "25", "-pix_fmt", "yuv420p"], "2")
    data = src.read_bytes()
    assert data[data.index(b"avcC") + 5] == 244, "the fixture is not profile 244"
    for ext, flags in (("mp4", []), ("mkv", []), ("mp4", ["-ss", "1"])):
        out, ref = work / f"lossless_out.{ext}", work / f"lossless_ref.{ext}"
        bmpeg("-i", str(src), *flags, "-c", "copy", str(out))
        ffmpeg("-i", str(src), *flags, "-c", "copy", str(ref))
        assert payloads(out) == payloads(ref), (ext, flags, "packets")
        out.unlink()
        ref.unlink()


def check_fragments(work):
    """A fragmented file that starts a track late with an empty edit in its moov box."""
    src = work / "fragments.mp4"
    ffmpeg(*SIZE, "-itsoffset", "0.5", *SOUND, "-t", "3", *AVC, "-bf", "0", "-c:a", "aac", "-ac", "2",
           "-movflags", "+frag_keyframe+delay_moov", str(src))
    data = src.read_bytes()
    assert b"elst" in data and b"moof" in data, "the fixture has no edit list or no fragments"
    out = work / "fragments_out.mp4"
    bmpeg("-i", str(src), "-c", "copy", str(out))
    assert payloads(out) == payloads(src), "pictures"
    assert payloads(out, "0:a:0") == payloads(src, "0:a:0"), "sound"
    times = [float(ffmpeg_start(path)) for path in (src, out)]
    assert abs(times[0] - times[1]) < 0.002, ("start of the sound", times)


def ffmpeg_start(path):
    return probe(path, "a:0")[0]["start_time"]


def check_foreign(work, src, label):
    """FFmpeg's own cuts between keyframes, in MP4 and MOV."""
    for ext in ("mp4", "mov"):
        path = work / f"{label}.foreign.{ext}"
        ffmpeg("-ss", "1.3", "-i", str(src), "-c", "copy", *(["-tag:v", "hvc1"] if label == "hevc" else []), str(path))
        check_pictures(work, path, f"{label}_{ext}")
        check_sound(work, path, f"{label}_{ext}")
        check_copy(work, path, f"{label}_{ext}_copy")


def main():
    failures = 0
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        for name, run in tests(work):
            try:
                run()
                print(f"ok   {name}")
            except Exception:
                failures += 1
                print(f"FAIL {name}")
                traceback.print_exc(file=sys.stdout)
    print(f"mp4_edits: {failures} failed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    mov.binary = sys.argv[1]
    assert os.path.isabs(mov.binary), "pass the absolute path of the bmpeg binary"
    main()
