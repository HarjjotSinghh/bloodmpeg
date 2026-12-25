"""Compares with FFmpeg the tags, chapters, languages and track names that an encoded file takes from its source.

Usage: python3 tests/made_tags.py [path/to/bmpeg]
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

binary = str(Path(sys.argv[1] if len(sys.argv) > 1 else "out/bmpeg").resolve())
work = tempfile.TemporaryDirectory(prefix="bmpeg-made-tags-")
os.chdir(work.name)
passed = 0
failed = []
OWN = ("encoder", "major_brand", "minor_version", "compatible_brands", "duration", "vendor_id")
PICTURES = ("-c:v", "libx264", "-preset", "ultrafast")
H264 = (*PICTURES, "-c:a", "aac")


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *map(str, args)], check=True, timeout=300)


def bmpeg(*args):
    return subprocess.run([binary, *map(str, args)], env={**os.environ, "PATH": "/nonexistent"},
                          capture_output=True, timeout=300)


def tags(entry):
    return {k.lower(): v for k, v in entry.get("tags", {}).items() if k.lower() not in OWN}


def look(path):
    """The tags of the file, those of its pictures and sound, and its chapters."""
    said = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-show_chapters",
                                               "-of", "json", path], timeout=300))
    streams = [(s["codec_type"], s.get("disposition", {}).get("default"), tags(s)) for s in said["streams"]
               if s["codec_type"] in ("video", "audio")]
    chapters = [(round(float(c["start_time"]), 2), round(float(c["end_time"]), 2), tags(c).get("title")) for c in said["chapters"]]
    return {"file": tags(said["format"]), "streams": streams, "chapters": chapters}


def same(name, *args, output, extra=None):
    """Runs both programs; `extra` holds what ours keeps and FFmpeg does not."""
    global passed
    theirs = "ff-" + output
    ffmpeg(*args, theirs)
    Path(output).unlink(missing_ok=True)
    run = bmpeg(*args, output)
    if run.returncode:
        failed.append(name)
        print(f"FAIL {name}: {run.stderr.decode()[-300:]}")
        return
    ours, want = look(output), look(theirs)
    if output.endswith(".mov"):
        # FFmpeg knows only the languages that QuickTime numbers, and drops the others. Ours keeps them.
        for mine, other in zip(ours["streams"], want["streams"]):
            if mine[2].get("language") == "fre" and "language" not in other[2]:
                del mine[2]["language"]
    if ours["chapters"] and want["chapters"] and not output.endswith(".mkv"):
        # Ours gives an MP4 file only the starts of the chapters, so the last one ends with the file.
        mine, other = ours["chapters"][-1], want["chapters"][-1]
        if mine[1] != other[1] and abs(mine[1] - other[1]) < 0.06:
            ours["chapters"][-1] = (mine[0], other[1], mine[2])
    want.update(extra or {})
    wrong = [k for k in want if ours[k] != want[k]]
    if wrong:
        failed.append(name)
        for k in wrong:
            print(f"FAIL {name}: {k}\n  bmpeg  {ours[k]}\n  FFmpeg {want[k]}")
        return
    passed += 1
    print(f"ok   {name}")


Path("meta.txt").write_text(""";FFMETADATA1
title=Größe & <mehr>
artist=Someone
comment=A comment
date=2021
genre=Test
[CHAPTER]
TIMEBASE=1/1000
START=0
END=1000
title=First
[CHAPTER]
TIMEBASE=1/1000
START=1000
END=2000
title=Second
""")
SOURCE = ("-f", "lavfi", "-i", "testsrc2=s=64x48:r=25:d=2", "-f", "lavfi", "-i", "sine=r=44100:d=2", "-i", "meta.txt",
          "-map", "0:v", "-map", "1:a", "-map_metadata", "2", "-map_chapters", "2",
          "-metadata:s:v", "language=ger", "-metadata:s:a", "language=fre", *H264)
ffmpeg(*SOURCE, "in.mp4")
ffmpeg(*SOURCE, "in.mov")
ffmpeg(*SOURCE, "-metadata:s:a", "title=Sound", "in.mkv")
ffmpeg("-f", "lavfi", "-i", "testsrc2=s=64x48:r=25:d=2", "-f", "lavfi", "-i", "sine=r=44100:d=2", *H264, "plain.mp4")
ffmpeg("-f", "lavfi", "-i", "sine=r=44100:d=2", "-metadata", "title=Song", "-metadata", "artist=Singer", "-metadata", "album=Record",
       "-metadata", "track=3", "song.flac")
ffmpeg("-i", "song.flac", "song.mp3")

for source in ("in.mp4", "in.mkv", "in.mov"):
    for kind in ("mp4", "mkv", "mov"):
        same(f"{source} to {kind}", "-i", source, *H264, output=f"o.{kind}")
        same(f"{source} to {kind}, sound copied", "-i", source, *PICTURES, "-c:a", "copy", output=f"o.{kind}")
        same(f"{source} to {kind}, copied", "-i", source, "-c", "copy", output=f"o.{kind}")
    same(f"{source} to m4a", "-i", source, "-vn", "-c:a", "aac", output="o.m4a")
    same(f"{source} to m4a, copied", "-i", source, "-vn", "-c:a", "copy", output="o.m4a")
    same(f"{source} cut", "-ss", "0.5", "-i", source, "-t", "1", *H264, output="o.mp4")
    same(f"{source} cut to mkv", "-ss", "0.5", "-i", source, "-t", "1", *H264, output="o.mkv")

same("filtered", "-i", "in.mp4", "-vf", "scale=32:24", *H264, output="o.mp4")
same("own tags win", "-i", "in.mp4", "-metadata", "title=Mine", "-metadata", "genre=", *H264, output="o.mp4")
same("own tags in Matroska", "-i", "in.mp4", "-metadata", "title=Mine", *H264, output="o.mkv")
same("no tags", "-i", "in.mp4", "-map_metadata", "-1", *H264, output="o.mp4")
same("no chapters", "-i", "in.mkv", "-map_chapters", "-1", *H264, output="o.mp4")
same("HEVC", "-i", "in.mp4", "-c:v", "libx265", "-preset", "ultrafast", "-x265-params", "log-level=error", "-c:a", "aac", output="o.mp4")
same("sound of another file", "-i", "plain.mp4", "-i", "in.mp4", "-map", "0:v", "-map", "1:a", *H264, output="o.mp4")
same("graph", "-i", "in.mp4", "-i", "plain.mp4", "-filter_complex", "[0:v][1:v]overlay[v]", "-map", "[v]", "-map", "0:a", *H264, output="o.mp4")
same("graph to Matroska", "-i", "in.mp4", "-i", "plain.mp4", "-filter_complex", "[0:v][1:v]overlay[v]", "-map", "[v]", "-map", "0:a", *H264,
     output="o.mkv")
for source in ("song.flac", "song.mp3"):
    same(f"{source} to m4a", "-i", source, "-c:a", "aac", output="o.m4a")

print(f"{passed} passed, {len(failed)} failed")
sys.exit(bool(failed))
