"""Compare segment outputs against FFmpeg using local, synthetic sources."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

binary = str(Path(sys.argv[1]).resolve())
work = tempfile.TemporaryDirectory(prefix="bmpeg-segments-")
os.chdir(work.name)


def ff(*args):
    return subprocess.check_output(["ffmpeg", "-v", "error", "-y", *args], timeout=120)


def run(*args, error=None):
    result = subprocess.run([binary, *args], env={**os.environ, "PATH": "/nonexistent"},
                            capture_output=True, timeout=120)
    assert (result.returncode == 0) == (error is None), (args, result.stderr)
    if error:
        assert error in result.stderr.decode(), result.stderr
    assert not list(Path(".").rglob("*.tmp.*"))


def probe(path):
    data = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-show_entries",
        "packet=stream_index,size,flags,data_hash:stream=start_time,codec_type",
        "-show_data_hash", "md5", "-of", "json", path]))
    return [(s["codec_type"], float(s.get("start_time", 0)),
             [(p["size"], p["flags"], p["data_hash"]) for p in data["packets"]
              if p["stream_index"] == i]) for i, s in enumerate(data["streams"])]


def compare(a, b):
    ours, ref = probe(a), probe(b)
    assert len(ours) == len(ref), (a, len(ours), len(ref))
    for i, ((kind, start, packets), (_, want, expected)) in enumerate(zip(ours, ref)):
        assert packets == expected, (a, i, len(packets), len(expected), packets[:1], expected[:1])
        assert abs(start - want) <= .0011, (a, i, start, want)
        fmt = "rawvideo" if kind == "video" else "s16le"
        def decode(path):
            return ff("-i", path, "-map", f"0:{i}", *(["-fps_mode", "passthrough"] if kind == "video" else []), "-f", fmt, "-")
        assert decode(a) == decode(b), (a, i, "decoded content")


def case(label, source, ext, *options, style=None, encode=False):
    ours, ref = Path(label, "ours"), Path(label, "ref")
    for d in (ours, ref):
        d.mkdir(parents=True)
    codec = ["-c:v", "libx264", "-c:a", "aac"] if encode else ["-c", "copy", "-map", "0"]
    def args(d):
        listing = ["-segment_list", str(d / "list"), "-segment_list_type", style] if style else []
        return ["-f", "segment", *options, *listing, str(d / ("part%03d." + ext))]
    run("-i", source, *codec, *args(ours))
    if encode:
        # Encoder keyframes and compressed bytes belong to bmpeg. FFmpeg
        # segments the identical whole encode to isolate the muxer's behavior.
        run("-i", source, *codec, "whole.mp4")
        source = "whole.mp4"
    ff("-i", source, "-c", "copy", "-map", "0", *args(ref))
    assert sorted(p.name for p in ours.iterdir()) == sorted(p.name for p in ref.iterdir()), label
    for path in sorted(ours.glob("part*")):
        compare(path, ref / path.name)
    if style:
        a, b = (d / "list" for d in (ours, ref))
        assert a.read_bytes() == b.read_bytes(), (a.read_text(), b.read_text())


video = ["-f", "lavfi", "-i", "testsrc2=s=96x64:r=10:d=3.2"]
tone = ["-f", "lavfi", "-i", "sine=r=48000:d=3.2"]
ff(*video, *tone, "-c:v", "libx264", "-g", "10", "-c:a", "aac", "film.mp4")
ff(*video, *tone, "-map", "0", "-map", "1", "-map", "1", "-c:v", "libx264",
   "-bf", "0", "-force_key_frames", "0.7,1.5,2.9", "-c:a", "aac", "two.mp4")
# A low input timescale makes the MP4 muxer choose a different video clock.
ff("-i", "two.mp4", "-map", "0", "-c", "copy", "-video_track_timescale", "1000", "low.mp4")
cases = [
    ("reset", "film.mp4", "mp4", ["-segment_time", "00:00:01", "-reset_timestamps", "1"]),
    ("two", "two.mp4", "mp4", ["-segment_times", "0.6,1.2,2.5"]),
    ("frame-key", "film.mp4", "mp4", ["-segment_frames", "10,20"]),
    ("frame-late", "two.mp4", "mp4", ["-segment_frames", "6,12,28", "-reset_timestamps", "1"]),
    ("frame-low", "low.mp4", "mp4", ["-segment_frames", "6,12,28", "-reset_timestamps", "1"]),
    ("frame-same", "film.mp4", "mp4", ["-segment_frames", "1,1,2,99"]),
    ("long", "film.mp4", "bin", ["-segment_time", "10", "-segment_format", "mp4"]),
]
for ext in ("mkv", "ts"):
    ff("-i", "two.mp4", "-map", "0", "-c", "copy", "film." + ext)
    cases.append((ext, "film." + ext, ext, ["-segment_time", "1", "-reset_timestamps", "1"]))
for ext in ("mp3", "wav", "flac", "m4a"):
    ff(*tone, "tone." + ext)
    cases.append((ext, "tone." + ext, ext, ["-segment_time", "1"]))
for style in ("csv", "flat", "ffconcat", "m3u8"):
    cases.append((style, "film.mp4", "mp4", ["-segment_time", "1", "-segment_start_number", "5"]))
    cases.append(("rolling-" + style, "film.mp4", "mp4", [
        "-segment_time", "1", "-segment_start_number", "5", "-segment_wrap", "3",
        "-segment_list_size", "2", "-segment_list_entry_prefix", "clips/",
    ]))
cases.extend([
    ("wrap", "film.mp4", "mp4", ["-segment_time", "1", "-segment_wrap", "2"]),
    ("one", "tone.wav", "wav", ["-segment_time", "1", "-segment_wrap", "1"]),
    ("disabled", "film.mp4", "mp4", ["-segment_time", "1", "-segment_wrap", "0"]),
])
# Until the first eviction the playlist starts at zero. After that it
# counts from the initial filename across every wrap.
for wrap, size in [(3, 6), (0, 4), (2, 1), (0, 2), (2, 0)]:
    cases.append((f"sequence-{wrap}-{size}", "film.mp4", "mp4", [
        "-segment_time", "1", "-segment_start_number", "5",
        "-segment_wrap", str(wrap), "-segment_list_size", str(size),
    ]))
cases.append(("encode", "film.mp4", "mp4", ["-segment_time", "1"]))
failed = []
for label, source, ext, opts in cases:
    try:
        style = "m3u8" if label.startswith("sequence-") else label.removeprefix("rolling-")
        case(label, source, ext, *opts, style=style if style in ("csv", "flat", "ffconcat", "m3u8") else None,
             encode=label == "encode")
    except (AssertionError, subprocess.CalledProcessError) as e:
        print(label, str(e)[:600], flush=True)
        failed.append(label)

base = ["-i", "film.mp4", "-c", "copy", "-f", "segment"]
Path("out001.mp4").write_bytes(b"keep")
run(*base, "-segment_time", "1", "out%03d.mp4", error="already exists")
assert Path("out000.mp4").exists() and Path("out001.mp4").read_bytes() == b"keep"
run("-y", *base, "-segment_time", "1", "out%03d.mp4")
assert Path("out001.mp4").stat().st_size > 4
run(*base, "bad.mp4", error="pattern")
for value in ("0", "-1"):
    run(*base, "-segment_time", value, "bad%d.mp4", error="")
for value in ("0", "-1", "11,10", "2147483647", "1,bad"):
    run(*base, "-segment_frames", value, "bad%d.mp4", error="-segment_frames")
for option in ("-segment_time", "-segment_times"):
    run(*base, "-segment_frames", "10", option, "1", "bad%d.mp4", error="-segment_frames")
for option in ("-segment_wrap", "-segment_list_size"):
    for value in ("-1", "2147483648"):
        run(*base, option, value, "bad%d.mp4", error=option)
Path("ring1.mp4").write_bytes(b"keep")
run(*base, "-segment_time", "1", "-segment_wrap", "2", "ring%d.mp4", error="already exists")
assert Path("ring1.mp4").read_bytes() == b"keep"
run(*base, "-segment_wrap", "1", "-segment_list", "bad0.mp4", "bad%d.mp4", error="also an output")
Path("broken.mp4").write_bytes(b"broken")
run("-i", "broken.mp4", "-f", "segment", "bad%d.mp4", error="")
assert not list(Path(".").glob("bad*"))
assert not failed, failed
print(f"{len(cases)} segment comparisons and 19 output/refusal checks passed")
