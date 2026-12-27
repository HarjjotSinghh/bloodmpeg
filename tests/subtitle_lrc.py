#!/usr/bin/env python3
"""Compare plain caption output with FFmpeg. Run with python3 tests/subtitle_lrc.py /path/to/bmpeg."""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path


SRT = """1
00:00:00,004 --> 00:00:01,000
Marker zero

2
00:00:01,005 --> 00:00:02,500
  Marker one
Second row

3
00:00:03,506 --> 00:00:06,000
Marker two

4
00:00:59,995 --> 00:01:00,999
Boundary

5
02:03:04,015 --> 02:03:05,000
End: café 日本"""

VTT = """WEBVTT

NOTE test data

cue-A
00:01.004 --> 00:03.000 align:start
  A &amp; B
  Row two

00:59.999 --> 01:00.100
Point

01:30:18.994 --> 01:30:21.000
End"""

TAGS = ("-metadata", "title=Measurements", "-metadata", "artist=Sample",
        "-metadata", "album=Data", "-metadata", "author=Test")


def reference(source, target, args):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", source, *args, target],
                   check=True, timeout=15)
    # Lavf writes its component version. bmpeg identifies itself without claiming a Lavf version.
    data, count = re.subn(rb"(?m)^\[re:Lavf(\d+\.\d+\.\d+)\]\n\[ve:\1\]\n\n",
                          b"[re:bmpeg]\n\n", target.read_bytes())
    assert count == 1, data
    return data


def run(binary, *args):
    return subprocess.run([binary, *args], env={**os.environ, "PATH": "/nonexistent"},
                          capture_output=True, timeout=15)


def check(binary, work):
    srt, vtt = work / "in.srt", work / "in.vtt"
    srt.write_bytes(SRT.replace("\n", "\r\n").encode())
    vtt.write_bytes(VTT.encode("utf-8-sig"))
    cases = [
        (srt, ()),
        (vtt, TAGS),
        (srt, ("-ss", "2", "-t", "4", "-f", "lrc")),
        (vtt, ("-ss", "1.004", "-t", "58.995")),
        (srt, ("-t", "0.004")),
    ]
    for i, (source, args) in enumerate(cases):
        suffix = "txt" if "-f" in args else "lrc"
        target = work / f"result{i}.{suffix}"
        expected = reference(source, work / f"ref{i}.{suffix}", args)
        result = run(binary, "-i", source, *args, target)
        assert result.returncode == 0, (source, args, result.stderr)
        actual = target.read_bytes()
        assert actual == expected, (source, args, actual, expected)

    existing = work / "existing.lrc"
    existing.write_bytes(b"keep")
    for flags in ((), ("-n",)):
        result = run(binary, *flags, "-i", srt, existing)
        assert result.returncode > 0 and existing.read_bytes() == b"keep", flags

    bad = work / "bad.srt"
    bad.write_bytes(b"1\n00:00:01,000 --> 00:00:03,000\nFirst\n\n2\n00:61:00,000 --> 00:62:00,000\nBad\n")
    markup = work / "styled.vtt"
    markup.write_text("WEBVTT\n\n00:01.000 --> 00:02.000\n<b>Test</b>\n", encoding="utf-8")
    rejected = [(bad, ()), (markup, ()), (srt, ("-metadata", "title=A]\n[ar:B")),
                (vtt, ("-metadata", "unknown=C")), (srt, ("-c", "copy"))]
    for source, args in rejected:
        result = run(binary, "-y", "-i", source, *args, existing)
        assert result.returncode > 0 and existing.read_bytes() == b"keep", (source, args, result.stderr)
    missing = work / "missing.lrc"
    assert run(binary, "-i", bad, missing).returncode > 0 and not missing.exists()
    print(f"PASS {len(cases)} LRC comparisons with FFmpeg plus malformed input and overwrite checks")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="bmpeg-lrc-") as directory:
        check(Path(sys.argv[1]).resolve(), Path(directory))
