"""Check that bmpeg writes QuickTime MOV files that FFmpeg and ffprobe read like its own.

Usage: python3 tests/mov_output.py /absolute/path/to/bmpeg

FFmpeg makes the fixtures and the reference MOV files. bmpeg runs with an empty PATH, so it cannot call
FFmpeg. Every MOV from bmpeg is compared with the MOV that FFmpeg writes from the same source: the
packets (bytes, key flags, times), the decoded pictures and the decoded sound. The brand and the
container name are checked, and what bmpeg cannot write as MOV must be refused with a message.
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

import mov
from mov import X264, PICTURE, TONE, bmpeg, command, ffmpeg, make, payloads, pixels, probe, same_video, stream_kinds


def format_name(path):
    return command("ffprobe", "-v", "error", "-show_entries", "format=format_name", "-of",
                   "default=nw=1:nk=1", str(path)).decode().strip()


def sound(path):
    """The decoded sound as 16-bit stereo bytes."""
    data = ffmpeg("-i", str(path), "-map", "0:a:0", "-f", "s16le", "-")
    return len(data), hashlib.md5(data).hexdigest()


def brand(path):
    data = Path(path).read_bytes()
    assert data[4:8] == b"ftyp", data[:16]
    return data[8:12], data[16:20]


def check_quicktime(path):
    """The brand and the container name say QuickTime, and ffprobe reads the file without a word."""
    assert brand(path)[0] == b"qt  ", brand(path)
    assert format_name(path) == "mov,mp4,m4a,3gp,3g2,mj2", format_name(path)
    err = subprocess.run(["ffprobe", "-v", "error", str(path)], capture_output=True, stdin=subprocess.DEVNULL).stderr
    assert err == b"", err


def check_copy(work, source, label, flags=("-c", "copy"), audio=True):
    out, ref = work / f"{label}.mov", work / f"{label}.ref.mov"
    bmpeg("-i", str(source), *flags, str(out))
    ffmpeg("-i", str(source), *flags, "-f", "mov", str(ref))
    check_quicktime(out)
    same_video(out, ref)
    kinds = stream_kinds(out)
    assert kinds == [k for k in stream_kinds(ref) if k != "data"], (kinds, stream_kinds(ref))
    assert ("audio" in kinds) == audio, kinds
    if audio:
        assert payloads(out, "0:a:0") == payloads(ref, "0:a:0") == payloads(source, "0:a:0"), "audio differs"
        _, a = probe(out, "a:0")
        _, b = probe(ref, "a:0")
        assert [p["pts"] for p in a] == [p["pts"] for p in b], "audio times differ"
        assert [p["duration"] for p in a[:-1]] == [p["duration"] for p in b[:-1]], "audio durations differ"
        assert sound(out) == sound(ref), "decoded sound differs"
    # The same samples go to MP4 and to MOV.
    twin = work / f"{label}.twin.mp4"
    bmpeg("-i", str(source), *flags, str(twin))
    assert payloads(out) == payloads(twin), "MOV and MP4 differ"


def check_reencode(work, source, label):
    out, twin = work / f"{label}.enc.mov", work / f"{label}.enc.mp4"
    bmpeg("-i", str(source), str(out))
    bmpeg("-i", str(source), str(twin))
    check_quicktime(out)
    info, packets = probe(out)
    assert info["codec_name"] == "h264" and len(packets) == len(probe(source)[1])
    assert stream_kinds(out) == stream_kinds(twin)
    # The encoder is deterministic, so the MOV and the MP4 carry the same pictures and the same sound.
    assert payloads(out) == payloads(twin)
    assert pixels(out) == pixels(twin)
    assert payloads(out, "0:a:0") == payloads(twin, "0:a:0")
    assert sound(out) == sound(twin)


def check_audio_only(work, source, label):
    out, ref = work / f"{label}.audio.mov", work / f"{label}.audio.ref.mov"
    bmpeg("-i", str(source), "-vn", "-c:a", "copy", str(out))
    ffmpeg("-i", str(source), "-vn", "-c:a", "copy", "-f", "mov", str(ref))
    check_quicktime(out)
    assert stream_kinds(out) == ["audio"], stream_kinds(out)
    assert payloads(out, "0:a:0") == payloads(ref, "0:a:0"), "audio differs"
    _, a = probe(out, "a:0")
    _, b = probe(ref, "a:0")
    assert [p["pts"] for p in a] == [p["pts"] for p in b], "audio times differ"
    assert sound(out) == sound(ref), "decoded sound differs"


def check_wav_to_mov(work):
    wav = work / "tone.wav"
    ffmpeg("-f", "lavfi", "-i", "sine=frequency=330:sample_rate=44100", "-t", "2", "-ac", "1", str(wav))
    out, twin = work / "tone.mov", work / "tone.m4a"
    bmpeg("-i", str(wav), "-vn", str(out))
    bmpeg("-i", str(wav), str(twin))
    check_quicktime(out)
    info = command("ffprobe", "-v", "error", "-show_entries", "stream=codec_name,channels,sample_rate",
                   "-of", "csv=p=0", str(out)).decode().strip()
    assert info == "aac,44100,1", info
    assert payloads(out, "0:a:0") == payloads(twin, "0:a:0")
    assert sound(out) == sound(twin)


def check_hevc(work):
    source = work / "hevc.mp4"
    try:
        ffmpeg(*PICTURE, "-t", "1", "-c:v", "libx265", "-pix_fmt", "yuv420p", "-x265-params", "log-level=error",
               "-tag:v", "hvc1", "-f", "mp4", str(source))
    except subprocess.CalledProcessError:
        print("     (libx265 is missing, HEVC check skipped)")
        return
    check_copy(work, source, "hevc", audio=False)


def check_cut(work, source):
    """A copy cut to a time on a keyframe has the same packets in MOV as in MP4."""
    out, ref = work / "cut.mov", work / "cut.ref.mov"
    bmpeg("-ss", "1", "-t", "1", "-i", str(source), "-c", "copy", str(out))
    ffmpeg("-ss", "1", "-t", "1", "-i", str(source), "-c", "copy", "-f", "mov", str(ref))
    check_quicktime(out)
    assert payloads(out) == payloads(ref), "cut packets differ"
    assert pixels(out) == pixels(ref), "cut pictures differ"


def check_input_family(work, label, source):
    """MOV and M4V inputs written as MOV."""
    check_copy(work, source, label)


def check_tags(work, source):
    """Tags given by hand are read back as FFmpeg reads its own."""
    out, ref = work / "tag.mov", work / "tag.ref.mov"
    flags = ["-i", str(source), "-c", "copy", "-metadata", "title=A film", "-metadata", "artist=Someone"]
    bmpeg(*flags, str(out))
    ffmpeg(*flags, str(ref))

    def tags(path):
        info = json.loads(command("ffprobe", "-v", "error", "-of", "json", "-show_format", str(path)))
        return {k: v for k, v in info["format"].get("tags", {}).items() if k != "encoder"}

    assert tags(out) == tags(ref) and tags(out)["title"] == "A film", (tags(out), tags(ref))


def check_fragments(work, source):
    """QuickTime files may be written in fragments."""
    check_copy(work, source, "frag", ("-c", "copy", "-movflags", "+frag_keyframe+empty_moov"))
    assert b"moof" in (work / "frag.mov").read_bytes()


def check_refusals(work, source):
    # No pipe: the QuickTime writer has none.
    bmpeg("-i", str(source), "-c", "copy", "-f", "mov", "-", reject=True)
    # A refused conversion never leaves a half file.
    bmpeg("-i", str(source), "-c", "copy", str(work / "new.mov"))
    bmpeg("-i", str(source), "-c", "copy", str(work / "new.mov"), reject=True)
    # The old suffix still works.
    out = work / "same.mp4"
    bmpeg("-i", str(source), "-c", "copy", str(out))
    assert brand(out)[0] != b"qt  "


def tests(work):
    plain = make(work, "plain.mp4", fmt="mp4")
    ordered = make(work, "ordered.mp4", bframes=2, fmt="mp4")
    quick = make(work, "quick.mov", bframes=2)
    m4v = make(work, "plain.m4v", fmt="mp4", bframes=2)
    silent = make(work, "silent.mp4", audio=None, fmt="mp4")
    long = work / "long.mp4"
    ffmpeg(*PICTURE, *TONE, "-t", "3", *X264, "-bf", "0", "-c:a", "aac", "-ac", "2", "-f", "mp4", str(long))

    yield "MP4 copy to MOV", lambda: check_copy(work, plain, "plain")
    yield "MP4 with B-frames copy to MOV", lambda: check_copy(work, ordered, "ordered")
    yield "MP4 copy to MOV with -c:v copy", lambda: check_copy(work, ordered, "cv", ("-c:v", "copy", "-c:a", "copy"))
    yield "video-only MP4 copy to MOV", lambda: check_copy(work, silent, "silent", audio=False)
    yield "MP4 copy to MOV with -an", lambda: check_copy(work, ordered, "an", ("-c", "copy", "-an"), audio=False)
    yield "MOV copy to MOV", lambda: check_input_family(work, "qt", quick)
    yield "M4V copy to MOV", lambda: check_input_family(work, "m4v", m4v)
    yield "HEVC MP4 copy to MOV", lambda: check_hevc(work)
    yield "H.264 and AAC encoded to MOV", lambda: check_reencode(work, ordered, "ordered")
    yield "sound alone copied to MOV", lambda: check_audio_only(work, plain, "plain")
    yield "WAV encoded to MOV", lambda: check_wav_to_mov(work)
    yield "cut copy to MOV", lambda: check_cut(work, long)
    yield "tags in MOV", lambda: check_tags(work, plain)
    yield "fragments", lambda: check_fragments(work, plain)
    yield "refusals", lambda: check_refusals(work, plain)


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
    print(f"mov_output: {failures} failed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    binary = sys.argv[1]
    assert os.path.isabs(binary), "pass the absolute path of the bmpeg binary"
    mov.binary = binary
    main()
