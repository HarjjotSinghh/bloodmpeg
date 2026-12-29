"""A full disk leaves no partial output file behind.

Usage: python3 tests/partial_files.py /absolute/path/to/bmpeg

FFmpeg makes the fixtures. A limit on the size of files stands in for the full disk: the write that
crosses it fails in the same way. bmpeg must say so, exit with 1 and remove what it wrote.
"""
import resource
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

SRT = "1\n00:00:00,500 --> 00:00:01,700\nFirst\n\n2\n00:00:02,000 --> 00:00:02,500\nSecond\n"
LIMIT = 20000


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *map(str, args)], check=True, timeout=120)


def full():
    """Runs in the child: no file may grow over LIMIT bytes, and going over it is an error, not a signal."""
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (LIMIT, LIMIT))


def check(binary, work, flags, name):
    out = work / "out"
    out.mkdir()
    run = [binary, *map(str, flags), str(out / name)]
    result = subprocess.run(run, env={"PATH": "/nonexistent"}, stdin=subprocess.DEVNULL, capture_output=True, timeout=120, preexec_fn=full)
    left = sorted(p.name for p in out.iterdir())
    for p in out.iterdir():
        p.unlink()
    assert result.returncode == 1 and b"bmpeg:" in result.stderr, (result.returncode, result.stderr[-300:])
    assert not left, ("left behind", left)
    # Without the limit the same command works, so the limit was what stopped it.
    result = subprocess.run(run, env={"PATH": "/nonexistent"}, stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
    assert result.returncode == 0, result.stderr[-300:]
    assert (out / name).stat().st_size > LIMIT, "the output is too small to test with"
    (out / name).unlink()
    out.rmdir()


def main():
    binary = sys.argv[1]
    failures = 0
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / "a.srt").write_text(SRT)
        av = ["-f", "lavfi", "-i", "testsrc2=size=160x120:rate=25:duration=3", "-f", "lavfi", "-i", "sine=440:duration=3"]
        ffmpeg(*av, "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", work / "a.mp4")
        ffmpeg("-i", work / "a.mp4", "-c", "copy", work / "a.mkv")
        a, m, s = work / "a.mp4", work / "a.mkv", work / "a.srt"
        cases = [
            ("MP4 to MP4", ["-i", a, "-c", "copy"], "o.mp4"),
            ("MP4 to MOV", ["-i", a, "-c", "copy"], "o.mov"),
            ("MP4 to Matroska", ["-i", a, "-c", "copy"], "o.mkv"),
            ("Matroska to Matroska", ["-i", m, "-c", "copy"], "o.mkv"),
            ("Matroska to MP4", ["-i", m, "-c", "copy"], "o.mp4"),
            ("encoded to Matroska", ["-i", a, "-c:v", "libx264", "-an"], "o.mkv"),
            ("FFV1", ["-i", a, "-c:v", "ffv1", "-an"], "o.mkv"),
            ("subtitles into MP4", ["-i", a, "-i", s, "-c", "copy", "-c:s", "mov_text"], "o.mp4"),
            ("subtitles into Matroska", ["-i", a, "-i", s, "-c", "copy", "-c:s", "srt"], "o.mkv"),
        ]
        for label, flags, name in cases:
            try:
                check(binary, work, flags, name)
                print(f"ok   {label}")
            except Exception as error:
                failures += 1
                print(f"FAIL {label}: {error}")
                for p in sorted((work / "out").glob("*")) if (work / "out").exists() else []:
                    p.unlink()
                if (work / "out").exists():
                    (work / "out").rmdir()
    print(f"partial files: {failures} failed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
