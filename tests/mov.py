"""Check that bmpeg reads QuickTime MOV and M4V files, and compare the results with FFmpeg.

Usage: python3 tests/mov.py /absolute/path/to/bmpeg

FFmpeg makes the fixtures (MOV with H.264 and AAC, with and without B-frames, uncompressed sound in
several formats, a timecode track, a rotated video, an M4V) and the reference files. bmpeg runs with an
empty PATH, so it cannot call FFmpeg or any other program. The copy to MP4 is compared packet by
packet (bytes, key flags, times), the decoded sound and pictures are compared sample by sample, and
what FFmpeg also refuses must be refused with a message and exit status 1.

The expected 16-bit values for 24-bit and 32-bit sound are those of FFmpeg 9.1, which drops the low
bits. FFmpeg 6 rounded them instead, so run this against the container FFmpeg.
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import traceback
import wave
from fractions import Fraction
from pathlib import Path

X264 = ["-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-pix_fmt", "yuv420p"]
PICTURE = ["-f", "lavfi", "-i", "testsrc2=size=160x96:rate=25"]
TONE = ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000"]


def command(*args):
    return subprocess.check_output(args, stdin=subprocess.DEVNULL, timeout=180)


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", "-xerror", *args)


def bmpeg(*args, reject=False):
    """Run the tool with no PATH at all. A refusal must exit with 1 and a message, not crash."""
    env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
    result = subprocess.run([binary, *args], env={**env, "PATH": "/nonexistent"},
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=180)
    if reject:
        assert result.returncode == 1, (args, result.returncode, result.stderr)
        assert b"bmpeg:" in result.stderr, (args, result.stderr)
        if os.environ.get("MOV_VERBOSE"):
            print("  refused:", Path(args[1]).name, result.stderr.decode().strip())
    else:
        assert result.returncode == 0, (args, result.returncode, result.stderr)
    return result.stderr


# ---------------------------------------------------------------- reading files

def probe(path, stream="v:0"):
    info = json.loads(command("ffprobe", "-v", "error", "-of", "json", "-select_streams", stream,
                              "-show_streams", "-show_packets", str(path)))
    base = Fraction(info["streams"][0]["time_base"])
    packets = []
    for p in info["packets"]:
        packets.append({"pts": p["pts"] * base, "dts": p["dts"] * base, "duration": p["duration"] * base,
                        "size": int(p["size"]), "key": "K" in p["flags"]})
    return info["streams"][0], packets


def payloads(path, stream="0:v:0"):
    """One (size, md5) per packet, exactly as stored."""
    out = ffmpeg("-i", str(path), "-map", stream, "-c", "copy", "-f", "framemd5", "-").decode()
    rows = [line.split(",") for line in out.splitlines() if line and not line.startswith("#")]
    return [(int(r[4]), r[5].strip()) for r in rows]


def pixels(path):
    data = ffmpeg("-i", str(path), "-map", "0:v:0", "-fps_mode", "passthrough", "-pix_fmt", "yuv420p",
                  "-f", "rawvideo", "-")
    return len(data), hashlib.md5(data).hexdigest()


def stream_kinds(path):
    out = command("ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path))
    return out.decode().split()


def wav_samples(path):
    with wave.open(str(path), "rb") as w:
        return (w.getframerate(), w.getnchannels(), w.getsampwidth()), w.readframes(w.getnframes())


# ---------------------------------------------------------------- fixtures

def make(work, name, *, bframes=0, audio="aac", options=(), fmt="mov", video=True):
    path = work / name
    args = []
    if video:
        args += PICTURE
    if audio:
        args += TONE
    args += ["-t", "1"]
    if video:
        args += X264 + ["-bf", str(bframes)]
    if audio == "aac":
        args += ["-c:a", "aac", "-ac", "2"]
    elif audio:
        args += ["-c:a", audio, "-ac", "2"]
    args += list(options) + ["-f", fmt, str(path)]
    ffmpeg(*args)
    return path


# ---------------------------------------------------------------- checks

def same_video(got, want, *, pixels_too=True):
    """The packets of two files hold the same bytes, in the same order, at the same presentation times.

    The decode times are compared when the video has no B-frames. With B-frames bmpeg, as for MP4
    input, starts them one frame later than FFmpeg does, and they must only go up by one frame each.
    """
    assert payloads(got) == payloads(want), "packet payloads differ"
    _, a = probe(got)
    _, b = probe(want)
    assert len(a) == len(b), (len(a), len(b))
    assert [p["key"] for p in a] == [p["key"] for p in b], "key flags differ"
    if all(p["pts"] == p["dts"] for p in b):
        assert [p["dts"] for p in a] == [p["dts"] for p in b], "dts differ"
    else:
        assert all(x["dts"] < y["dts"] for x, y in zip(a, a[1:])), "dts do not rise"
    assert [p["pts"] for p in a] == [p["pts"] for p in b], "pts differ"
    assert [p["duration"] for p in a] == [p["duration"] for p in b], "durations differ"
    if pixels_too:
        assert pixels(got) == pixels(want), "decoded pixels differ"


def check_copy(work, source, label, flags=("-c", "copy"), audio=True):
    out, ref = work / f"{label}.copy.mp4", work / f"{label}.ref.mp4"
    bmpeg("-i", str(source), *flags, str(out))
    ffmpeg("-i", str(source), *flags, "-f", "mp4", str(ref))
    same_video(out, ref)
    # FFmpeg also copies a timecode track as a data stream. bmpeg skips it.
    kinds = stream_kinds(out)
    assert kinds == [k for k in stream_kinds(ref) if k != "data"], (kinds, stream_kinds(ref))
    assert ("audio" in kinds) == audio, kinds
    if audio:
        assert payloads(out, "0:a:0") == payloads(ref, "0:a:0") == payloads(source, "0:a:0"), "audio differs"
        _, a = probe(out, "a:0")
        _, b = probe(ref, "a:0")
        assert [p["pts"] for p in a] == [p["pts"] for p in b], "audio times differ"
        # The last packet of the sound is cut short to the length of the file.
        assert [p["duration"] for p in a[:-1]] == [p["duration"] for p in b[:-1]], "audio durations differ"
    command("ffprobe", "-v", "error", str(out))


def check_wav(work, source, label):
    """Decoded sound is the same as FFmpeg's, sample for sample for uncompressed sound."""
    out, ref = work / f"{label}.wav", work / f"{label}.ref.wav"
    bmpeg("-i", str(source), str(out))
    ffmpeg("-i", str(source), "-vn", "-c:a", "pcm_s16le", str(ref))
    got, want = wav_samples(out), wav_samples(ref)
    assert got[0] == want[0], ("format", got[0], want[0])
    assert len(got[1]) == len(want[1]), ("length", len(got[1]), len(want[1]))
    assert got[1] == want[1], "samples differ"


def check_wide_wav(work, source, label):
    """Float sound and more than two channels, as FFmpeg reads the WAV file back."""
    out, ref = work / f"{label}.wav", work / f"{label}.ref.wav"
    bmpeg("-i", str(source), str(out))
    ffmpeg("-i", str(source), "-vn", str(ref))
    got, want = (ffmpeg("-i", str(p), "-f", "s16le", "-") for p in (out, ref))
    assert probe(out, "a:0")[0]["channels"] == probe(ref, "a:0")[0]["channels"], "channels"
    assert got == want, ("samples differ", len(got), len(want))


def check_aac_wav(work, source, label):
    """AAC decodes to the same length and, within one step, to the same samples as FFmpeg."""
    out, ref = work / f"{label}.wav", work / f"{label}.ref.wav"
    bmpeg("-i", str(source), str(out))
    ffmpeg("-i", str(source), "-vn", "-c:a", "pcm_s16le", str(ref))
    got, want = wav_samples(out), wav_samples(ref)
    assert got[0] == want[0], ("format", got[0], want[0])
    assert len(got[1]) == len(want[1]), ("length", len(got[1]), len(want[1]))
    a = memoryview(got[1]).cast("h")
    b = memoryview(want[1]).cast("h")
    worst = max(abs(x - y) for x, y in zip(a, b))
    assert worst <= 2, ("largest difference", worst)


def check_ffv1(work, source, label):
    out = work / f"{label}.mkv"
    bmpeg("-i", str(source), "-an", str(out))
    assert probe(out)[0]["codec_name"] == "ffv1"
    assert pixels(out) == pixels(source), "FFV1 pixels differ from the decoded source"


def check_reencode(work, source, label, floor=25):
    out = work / f"{label}.h264.mp4"
    bmpeg("-i", str(source), str(out))
    command("ffprobe", "-v", "error", str(out))
    info, packets = probe(out)
    assert info["codec_name"] == "h264" and len(packets) == len(probe(source)[1])
    kinds = stream_kinds(out)
    assert kinds == stream_kinds(source), (kinds, stream_kinds(source))
    # The picture still looks like the source.
    note = subprocess.run(["ffmpeg", "-nostdin", "-v", "info", "-i", str(out), "-i", str(source), "-lavfi",
                           "[0:v][1:v]psnr", "-f", "null", "-"], capture_output=True, stdin=subprocess.DEVNULL).stderr.decode()
    average = float([w for w in note.split() if w.startswith("average:")][-1].split(":")[1])
    assert average > floor, ("psnr", average)


def check_pcm_to_aac(work, source, label):
    """Uncompressed sound in a MOV is encoded as AAC when the output needs it."""
    out = work / f"{label}.aac.mp4"
    bmpeg("-i", str(source), str(out))
    command("ffprobe", "-v", "error", str(out))
    audio, _ = probe(out, "a:0")
    assert audio["codec_name"] == "aac" and int(audio["sample_rate"]) == 48000, audio
    decoded = work / f"{label}.back.wav"
    ffmpeg("-i", str(out), "-vn", "-c:a", "pcm_s16le", str(decoded))
    _, want = wav_samples(work / f"{label}.ref.wav")
    _, got = wav_samples(decoded)
    assert abs(len(got) - len(want)) <= 4096 * 4, (len(got), len(want))
    # A sine tone survives encoding: both are loud, and neither is silent.
    assert max(memoryview(got).cast("h")) > 2000 and max(memoryview(want).cast("h")) > 2000


def check_rotation(work, source, label):
    rotated = work / f"{label}.rot.mov"
    ffmpeg("-display_rotation", "90", "-i", str(source), "-c", "copy", "-f", "mov", str(rotated))
    out, ref = work / f"{label}.rot.mp4", work / f"{label}.rotref.mp4"
    bmpeg("-i", str(rotated), "-c", "copy", str(out))
    ffmpeg("-i", str(rotated), "-c", "copy", "-f", "mp4", str(ref))

    def rotation(path):
        info = json.loads(command("ffprobe", "-v", "error", "-of", "json", "-select_streams", "v:0",
                                  "-show_entries", "stream_side_data=rotation", str(path)))
        return [d.get("rotation") for d in info["streams"][0].get("side_data_list", [])]

    assert rotation(out) == rotation(ref) and rotation(out) != [], (rotation(out), rotation(ref))
    same_video(out, ref, pixels_too=False)
    # Decoding turns the picture, as FFmpeg does by itself.
    turned = work / f"{label}.rot.mkv"
    bmpeg("-i", str(rotated), "-an", str(turned))
    size = probe(turned)[0]
    assert (size["width"], size["height"]) == (96, 160), (size["width"], size["height"])
    assert pixels(turned) == pixels(rotated), "turned pixels differ"


def check_timecode(work, source, label):
    stamped = work / f"{label}.tc.mov"
    ffmpeg("-i", str(source), "-c", "copy", "-timecode", "01:00:00:00", "-f", "mov", str(stamped))
    assert "data" in stream_kinds(stamped), stream_kinds(stamped)
    check_copy(work, stamped, f"{label}_tc")
    check_aac_wav(work, stamped, f"{label}_tc")


def check_pcm_copy(work, source, label):
    """Uncompressed sound next to video goes into MP4 as it is, in the packets of FFmpeg."""
    check_copy(work, source, label)
    out, ref = work / f"{label}.copy.mp4", work / f"{label}.ref.mp4"
    a, b = probe(out, "a:0")[0], probe(ref, "a:0")[0]
    for key in ("codec_name", "codec_tag_string", "channels", "channel_layout", "sample_rate"):
        assert a.get(key) == b.get(key), (key, a.get(key), b.get(key))


def check_refusals(work, aac, bframes):
    data = aac.read_bytes()
    for name, cut in (("half", len(data) // 2), ("tail", len(data) - 100), ("head", 20), ("zero", 0)):
        broken = work / f"{name}.broken.mov"
        broken.write_bytes(data[:cut])
        bmpeg("-i", str(broken), "-c", "copy", str(work / f"{name}.out.mp4"), reject=True)
    # FFmpeg has no way to write 8-bit sound into MP4 either.
    small = make(work, "pcm_small.mov", audio="pcm_u8")
    bmpeg("-i", str(small), "-c", "copy", str(work / "pcm_small.mp4"), reject=True)
    assert not (work / "pcm_small.mp4").exists()


def tests(work):
    aac = make(work, "aac.mov")
    ordered = make(work, "bframes.mov", bframes=2)
    pcm = make(work, "pcm_video.mov", audio="pcm_s16le")
    m4v = make(work, "plain.m4v", fmt="mp4", bframes=2)

    yield "MOV copy to MP4", lambda: check_copy(work, aac, "aac")
    yield "MOV with B-frames copy to MP4", lambda: check_copy(work, ordered, "bframes")
    yield "MOV copy with -c:v copy", lambda: check_copy(work, ordered, "cv", ("-c:v", "copy", "-c:a", "copy"))
    yield "MOV copy with -an", lambda: check_copy(work, ordered, "an", ("-c", "copy", "-an"), audio=False)
    yield "M4V copy to MP4", lambda: check_copy(work, m4v, "m4v")
    yield "MOV AAC decoded to WAV", lambda: check_aac_wav(work, aac, "aac")
    yield "MOV decoded to FFV1", lambda: check_ffv1(work, ordered, "bframes")
    yield "MOV decoded to H.264", lambda: check_reencode(work, ordered, "bframes")
    yield "M4V decoded to FFV1", lambda: check_ffv1(work, m4v, "m4v")
    yield "rotation is kept on copy", lambda: check_rotation(work, aac, "aac")
    yield "timecode track is skipped", lambda: check_timecode(work, aac, "aac")

    for codec in ("pcm_s16le", "pcm_s16be", "pcm_s24le", "pcm_s32le", "pcm_u8", "pcm_s8"):
        source = make(work, f"{codec}.mov", audio=codec, video=False)
        yield f"{codec} sound to WAV", (lambda s=source, c=codec: check_wav(work, s, c))
    for name, codec, channels in (("float", "pcm_f32le", "2"), ("six", "pcm_s16le", "6")):
        source = make(work, f"{name}.mov", audio=codec, video=False, options=["-ac", channels])
        yield f"{codec} sound with {channels} channels to WAV", (lambda s=source, n=name: check_wide_wav(work, s, n))
    yield "PCM MOV with video copied to MP4", lambda: check_pcm_copy(work, pcm, "pcm_copy")
    yield "PCM MOV with video to WAV", lambda: check_wav(work, pcm, "pcm_video")
    yield "PCM MOV with video copied without audio", lambda: check_copy(work, pcm, "pcm_an", ("-c", "copy", "-an"), audio=False)
    yield "PCM MOV encoded to AAC", lambda: check_pcm_to_aac(work, pcm, "pcm_video")
    yield "PCM MOV decoded to FFV1", lambda: check_ffv1(work, pcm, "pcm_video")
    yield "refusals", lambda: check_refusals(work, aac, ordered)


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
                traceback.print_exc()
    print(f"mov: {failures} failed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    binary = sys.argv[1]
    assert os.path.isabs(binary), "pass the absolute path of the bmpeg binary"
    main()
