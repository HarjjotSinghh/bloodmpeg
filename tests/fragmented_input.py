"""Check that bmpeg reads fragmented MP4 files, and compare the results with FFmpeg.

Usage: python3 tests/fragmented_input.py /absolute/path/to/bmpeg

FFmpeg makes the fixtures: files with `-movflags frag_keyframe+empty_moov` (with and without
B-frames, with `default_base_moof`, with a global `sidx`), an M4V name, and DASH segments that are
joined with their init segment. bmpeg runs with an empty PATH, so it cannot call FFmpeg. The copy to
MP4 is compared packet by packet with the fragmented file (bytes, key flags, presentation times
counted from the first picture), the decoded sound and pictures are compared with FFmpeg's, and
damaged files must be refused with a message and exit status 1.

It shares its helpers with tests/mov.py.
"""
import os
import sys
import tempfile
import traceback
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mov  # noqa: E402

ffmpeg, bmpeg, command, probe, payloads, pixels = mov.ffmpeg, mov.bmpeg, mov.command, mov.probe, mov.payloads, mov.pixels


def fragment(work, name, *, bframes=0, flags="frag_keyframe+empty_moov", audio=True, extra=()):
    """A fragmented MP4 of 50 pictures (2.048 s, so the last AAC packet is whole)."""
    path = work / name
    args = mov.PICTURE
    args = args + (mov.TONE if audio else [])
    args += ["-t", "2.048", "-frames:v", "50"] + mov.X264 + ["-g", "10", "-bf", str(bframes)]
    if audio:
        args += ["-c:a", "aac", "-ac", "2"]
    ffmpeg(*args, *extra, "-movflags", flags, "-f", "mp4", str(path))
    return path


def times(path, stream="v:0"):
    """Presentation times in milliseconds counted from the first picture, so the start of the file does
    not matter. bmpeg keeps times in milliseconds, so they are rounded the same way here."""
    _, packets = probe(path, stream)
    first = min(p["pts"] for p in packets)
    return [round((p["pts"] - first) * 1000) for p in packets]


def close(got, want, what):
    """The same times to within a millisecond."""
    assert len(got) == len(want), (what, len(got), len(want))
    worst = max(abs(a - b) for a, b in zip(got, want))
    assert worst <= 1, (what, "largest difference in ms", worst, got[:6], want[:6])


def check_copy(work, source, label, audio=True):
    out = work / f"{label}.copy.mp4"
    mov.bmpeg("-i", str(source), "-c", "copy", str(out))
    assert payloads(out) == payloads(source), "video packets differ"
    _, a = probe(out)
    _, b = probe(source)
    assert [p["key"] for p in a] == [p["key"] for p in b], "key flags differ"
    close(times(out), times(source), "picture times")
    close([round(p["duration"] * 1000) for p in a], [round(p["duration"] * 1000) for p in b], "picture durations")
    kinds = mov.stream_kinds(out)
    assert kinds == mov.stream_kinds(source), (kinds, mov.stream_kinds(source))
    assert ("audio" in kinds) == audio, kinds
    if audio:
        assert payloads(out, "0:a:0") == payloads(source, "0:a:0"), "audio packets differ"
        close(times(out, "a:0"), times(source, "a:0"), "audio times")
        # FFmpeg shows pictures with negative offsets later by the largest of them, one frame here, when no
        # edit list says otherwise. The file itself says that they start with the sound.
        extra = Fraction(1, 25) if "negative_cts" in label else 0
        apart = [probe(f, "a:0")[1][0]["pts"] - min(p["pts"] for p in probe(f)[1]) for f in (out, source)]
        assert abs(apart[0] - apart[1] - extra) <= 0.002, ("the sound moved against the pictures", *map(float, apart))
    command("ffprobe", "-v", "error", str(out))
    # What FFmpeg makes of the same input has the same packets.
    ref = work / f"{label}.ref.mp4"
    ffmpeg("-i", str(source), "-c", "copy", "-f", "mp4", str(ref))
    assert payloads(out) == payloads(ref)


def check_decode(work, source, label):
    wav, ref = work / f"{label}.wav", work / f"{label}.ref.wav"
    bmpeg("-i", str(source), str(wav))
    ffmpeg("-i", str(source), "-vn", "-c:a", "pcm_s16le", str(ref))
    got, want = mov.wav_samples(wav), mov.wav_samples(ref)
    assert got[0] == want[0] and len(got[1]) == len(want[1]), (got[0], want[0], len(got[1]), len(want[1]))
    a, b = memoryview(got[1]).cast("h"), memoryview(want[1]).cast("h")
    assert max(abs(x - y) for x, y in zip(a, b)) <= 2, "samples differ"
    mov.check_ffv1(work, source, label)
    mov.check_reencode(work, source, label, floor=22)


def check_refusals(work, source):
    data = source.read_bytes()
    cases = {"empty": b"", "head": data[:20], "half": data[: len(data) // 2], "tail": data[:-100],
             "garbage": bytes(range(256)) * 40}
    for name, blob in cases.items():
        broken = work / f"{name}.broken.mp4"
        broken.write_bytes(blob)
        bmpeg("-i", str(broken), "-c", "copy", str(work / f"{name}.out.mp4"), reject=True)
    # Fragments without their init segment have no tracks to put them in.
    pos = data.find(b"moof") - 4
    headless = work / "headless.mp4"
    headless.write_bytes(data[pos:])
    bmpeg("-i", str(headless), "-c", "copy", str(work / "headless.out.mp4"), reject=True)


def dash(work):
    folder = work / "dash"
    folder.mkdir()
    ffmpeg(*mov.PICTURE, *mov.TONE, "-t", "2.048", "-frames:v", "50", *mov.X264, "-bf", "2", "-c:a", "aac",
           "-f", "dash", "-use_template", "0", "-use_timeline", "0", "-seg_duration", "1", "-adaptation_sets",
           "id=0,streams=v id=1,streams=a", str(folder / "m.mpd"))
    return folder


def check_dash(work):
    folder = dash(work)
    names = sorted(p.name for p in folder.iterdir())
    video = [n for n in names if n.startswith("init-stream0")] + [n for n in names if n.startswith("chunk-stream0")]
    assert len(video) >= 2, names
    joined = work / "joined.mp4"
    joined.write_bytes(b"".join((folder / n).read_bytes() for n in video))
    out = work / "dash.copy.mp4"
    bmpeg("-i", str(joined), "-c", "copy", "-an", str(out))
    assert payloads(out) == payloads(joined)
    close(times(out), times(joined), "picture times")
    command("ffprobe", "-v", "error", str(out))
    mov.check_ffv1(work, joined, "dash")


def tests(work):
    plain = fragment(work, "plain.mp4")
    ordered = fragment(work, "bframes.mp4", bframes=2)
    base = fragment(work, "base.mp4", bframes=2, flags="frag_keyframe+empty_moov+default_base_moof")
    sidx = fragment(work, "sidx.mp4", bframes=2, flags="frag_keyframe+empty_moov+default_base_moof+global_sidx")
    negative = fragment(work, "negative.mp4", bframes=2, flags="frag_keyframe+empty_moov+negative_cts_offsets")
    silent = fragment(work, "silent.mp4", bframes=2, audio=False)
    mono = fragment(work, "mono.mp4", bframes=2, extra=["-ac", "1"])
    m4v = work / "ordered.m4v"
    m4v.write_bytes(ordered.read_bytes())

    for name, path, audio in (("without B-frames", plain, True), ("with B-frames", ordered, True),
                              ("default_base_moof", base, True), ("global_sidx", sidx, True),
                              ("negative_cts_offsets", negative, True), ("without sound", silent, False),
                              ("mono sound", mono, True), ("M4V name", m4v, True)):
        yield f"fragmented copy, {name}", (lambda p=path, a=audio, n=name: check_copy(work, p, n.replace(" ", "_"), a))
    yield "fragmented decode, without B-frames", lambda: check_decode(work, plain, "plain")
    yield "fragmented decode, with B-frames", lambda: check_decode(work, ordered, "ordered")
    yield "DASH segments with their init segment", lambda: check_dash(work)
    yield "damaged fragments are refused", lambda: check_refusals(work, ordered)


def main():
    failures = 0
    with tempfile.TemporaryDirectory() as tmp:
        for name, run in tests(Path(tmp)):
            try:
                run()
                print(f"ok   {name}")
            except Exception:
                failures += 1
                print(f"FAIL {name}")
                traceback.print_exc()
    print(f"fragmented_input: {failures} failed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    binary = sys.argv[1]
    assert os.path.isabs(binary), "pass the absolute path of the bmpeg binary"
    mov.binary = binary
    main()
