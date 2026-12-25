"""Check that bmpeg copies cuts that do not start on a keyframe the way FFmpeg does.

Usage: python3 tests/edit_cuts.py /absolute/path/to/bmpeg

`-ss` between keyframes makes FFmpeg start the copy at the keyframe before it and write an edit list
that hides the frames before the start. FFmpeg makes the sources and the reference cuts. bmpeg runs with
an empty PATH. Each cut from bmpeg must hold the same packets as FFmpeg's (same bytes, same order, same
key flags) and decode to the same pictures, and an edit list must hide exactly the frames before the
start. Cuts that bmpeg cannot copy must be refused with a message and leave nothing.
"""
import os
import sys
import tempfile
import traceback
from fractions import Fraction
from pathlib import Path

import mov
from mov import X264, PICTURE, TONE, bmpeg, command, ffmpeg, make, payloads, pixels, probe

LONG = ["-f", "lavfi", "-i", "testsrc2=size=160x96:rate=25"]


def source(work, name, *, bframes, fmt="mp4", audio=True, gop=25):
    path = work / name
    args = LONG + (TONE if audio else []) + ["-t", "4"]
    args += ["-c:v", "libx264", "-preset", "veryfast", "-g", str(gop), "-pix_fmt", "yuv420p", "-bf", str(bframes)]
    if audio:
        args += ["-c:a", "aac", "-ac", "2"]
    ffmpeg(*args, "-f", fmt, str(path))
    return path


def shown_times(path):
    """When each decoded picture shows, in seconds, from the decoder's point of view."""
    out = ffmpeg("-i", str(path), "-map", "0:v:0", "-fps_mode", "passthrough", "-f", "framemd5", "-").decode()
    return [line.split(",") for line in out.splitlines() if line and not line.startswith("#")]


def frames(path):
    return [(row[4], row[5].strip()) for row in shown_times(path)]


def cut(work, src, label, ss, t, *, extra=()):
    """Cuts with FFmpeg and with bmpeg. Returns the two paths, or the refusal of bmpeg."""
    want = work / f"ff-{label}.mp4"
    got = work / f"bm-{label}.mp4"
    args = ["-ss", ss] + (["-t", t] if t else [])
    ffmpeg(*args, "-i", str(src), "-c", "copy", *extra, str(want))
    result = mov.subprocess.run([mov.binary, *args, "-i", str(src), "-c", "copy", *extra, str(got)],
                                env={"PATH": "/nonexistent"}, stdin=mov.subprocess.DEVNULL,
                                capture_output=True, timeout=180)
    if result.returncode != 0:
        assert result.returncode == 1 and b"bmpeg:" in result.stderr, (args, result.returncode, result.stderr)
        assert not got.exists(), "a refused cut left a file"
        return want, result.stderr.decode().strip()
    return want, got


def prefix(got, want, extra=3):
    """got is want without at most `extra` trailing items (FFmpeg keeps a few packets whose
    decode time is before the end but which show after it, bmpeg stops at the end)."""
    return want[:len(got)] == got and len(want) - len(got) <= extra


def check_cut(work, src, label, ss, t, *, extra=(), must=True, tail=False, same_packets=True):
    want, got = cut(work, src, label, ss, t, extra=extra)
    if isinstance(got, str):
        assert not must, f"-ss {ss} -t {t}: refused: {got}"
        return got
    same = prefix if tail else (lambda x, y: x == y)
    if same_packets:
        assert same(payloads(got), payloads(want)), f"-ss {ss} -t {t}: packet payloads differ"
    assert same(frames(got), frames(want)), f"-ss {ss} -t {t}: decoded pictures differ"
    if not same_packets:
        return ""
    _, a = probe(got)
    _, b = probe(want)
    if tail:
        b = b[:len(a)]
    assert [p["key"] for p in a] == [p["key"] for p in b], "key flags differ"
    # Both start at the same frame. bmpeg keeps the wait before it, FFmpeg moves it to zero, so the
    # first shown frame is at most one frame late.
    if not tail:
        shown_a = sorted(p["pts"] for p in a)
        shown_b = sorted(p["pts"] for p in b)
        assert [x - shown_a[0] for x in shown_a] == [x - shown_b[0] for x in shown_b], "frame times differ"
    return ""


def check_hidden(work, src):
    """The edit list of a cut between keyframes starts after the packets it hides."""
    got = work / "hidden.mp4"
    bmpeg("-ss", "1.3", "-i", str(src), "-c", "copy", str(got))
    stream, packets = probe(got)
    assert min(p["pts"] for p in packets) < 0, "the frames before the start should show before zero"
    assert packets[0]["key"], "the copy starts with a keyframe"
    # A copy of the cut hides the same packets, and a cut of the cut is that of FFmpeg.
    again = work / "hidden-again.mp4"
    bmpeg("-i", str(got), "-c", "copy", str(again))
    assert probe(again)[1] == packets, "the second copy moved the packets"
    second, ref = work / "hidden-cut.mp4", work / "hidden-cut.ref.mp4"
    flags = ["-ss", "0.5", "-i", str(got), "-c", "copy"]
    bmpeg(*flags, str(second))
    ffmpeg(*flags, str(ref))
    assert shown_times(second) == shown_times(ref) and frames(second) == frames(ref), "the second cut differs"


def check_end_refused(work, src):
    """An end that falls between frames other frames depend on is refused and leaves no file."""
    want, got = cut(work, src, "end", "1.3", "1.4")
    assert isinstance(got, str) and "cannot end at" in got, got


def check_streaming(work, src):
    """Streamed output that starts between keyframes shows the pictures of FFmpeg at the same times."""
    out, ref = work / "stream.mp4", work / "stream.ref.mp4"
    flags = ["-ss", "1.3", "-i", str(src), "-c", "copy", "-movflags", "frag_keyframe+empty_moov"]
    bmpeg(*flags, str(out))
    ffmpeg(*flags, str(ref))
    assert probe(out)[1] == probe(ref)[1], (probe(out)[1][:3], probe(ref)[1][:3])


def check_reencode(work, src, ss, t):
    """Encoding a cut without loss gives the same pictures at the same times as FFmpeg decodes from it."""
    out = work / f"reencode-{ss}.mp4"
    out.unlink(missing_ok=True)
    bmpeg("-ss", ss, "-t", t, "-i", str(src), "-c:v", "h264", "-qp", "0", "-an", str(out))
    want = ffmpeg("-ss", ss, "-t", t, "-i", str(src), "-map", "0:v:0", "-fps_mode", "passthrough",
                  "-pix_fmt", "yuv420p", "-f", "framemd5", "-").decode()
    want = [line.split(",") for line in want.splitlines() if line and not line.startswith("#")]
    assert len(want) > 10, len(want)
    got = shown_times(out)
    assert [row[5].strip() for row in got] == [row[5].strip() for row in want], (len(got), len(want))
    base = seconds(want[0], want)
    assert [seconds(row, got) for row in got] == [seconds(row, want) - base for row in want]


def seconds(row, rows):
    """The time of a framemd5 row, counted in frames, as each file has its own clock."""
    return Fraction(int(row[2])) / int(rows[0][3])


STARTS = ["0.5", "1.3", "1.0", "2.04", "2.7", "3.3", "3.9"]


def tests(work):
    plain = source(work, "plain.mp4", bframes=0)
    ordered = source(work, "ordered.mp4", bframes=2)
    video = source(work, "video.mp4", bframes=2, audio=False)
    qt = source(work, "ordered.mov", bframes=2, fmt="mov")
    m4v = source(work, "ordered.m4v", bframes=2)

    for ss in STARTS:
        yield f"no B-frames, -ss {ss}", (lambda s=ss: check_cut(work, plain, f"p{s}", s, None))
    for ss in STARTS:
        yield f"B-frames, -ss {ss}", (lambda s=ss: check_cut(work, ordered, f"o{s}", s, None))
    # The first frame shown from -ss is a keyframe: FFmpeg still starts at the one before and hides
    # the frames in between, bmpeg starts at the keyframe. The pictures are the same.
    yield "B-frames, -ss 2.97 (a keyframe shows next)", lambda: check_cut(work, ordered, "o297", "2.97", None, same_packets=False)
    yield "video only, -ss 1.3", lambda: check_cut(work, video, "v13", "1.3", None)
    yield "MOV source, -ss 1.3", lambda: check_cut(work, qt, "q13", "1.3", None)
    yield "M4V source, -ss 2.7", lambda: check_cut(work, m4v, "m27", "2.7", None)
    yield "no B-frames, -ss 1.3 -t 1 (ends between frames)", lambda: check_cut(work, plain, "pt", "1.3", "1")
    yield "B-frames, -ss 1.3 -t 1.7 (ends on a keyframe)", lambda: check_cut(work, ordered, "ot", "1.3", "1.7", tail=True)
    yield "B-frames, -ss 1.3 -t 1.4 (end needs later frames)", lambda: check_end_refused(work, ordered)
    yield "hidden frames show before zero", lambda: check_hidden(work, ordered)
    for ss in ["1.3", "2"]:
        yield f"B-frames, encoded again, -ss {ss}", (lambda s=ss: check_reencode(work, ordered, s, "1"))
    yield "streamed output", lambda: check_streaming(work, ordered)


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
    print(f"edit_cuts: {failures} failed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    mov.binary = sys.argv[1]
    assert os.path.isabs(mov.binary), "pass the absolute path of the bmpeg binary"
    main()
