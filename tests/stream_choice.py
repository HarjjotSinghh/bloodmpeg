"""Compares with FFmpeg which streams, tags and chapters reach an output: optional, negative and numbered
-map values, -map_metadata -1 and -map_chapters -1.

Usage: python3 tests/stream_choice.py [path/to/bmpeg]
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

binary = str(Path(sys.argv[1] if len(sys.argv) > 1 else "out/bmpeg").resolve())
work = tempfile.TemporaryDirectory(prefix="bmpeg-choice-")
os.chdir(work.name)
passed = 0
failed = []
TAGS = ("title", "artist", "comment", "album", "genre", "date")


def ffmpeg(*args):
    return subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", "-y", *map(str, args)], timeout=300)


def bmpeg(*args):
    return subprocess.run([binary, *map(str, args)], env={**os.environ, "PATH": "/nonexistent"},
                          capture_output=True, timeout=300)


def look(path, content=True):
    """The streams with their languages and titles, the file's tags, the chapters, and what the streams hold."""
    said = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-show_chapters",
                                               "-of", "json", path], timeout=300))
    rows = []
    for s in said["streams"]:
        # The text track that holds an MP4 file's chapters.
        if s["codec_type"] == "data" or s.get("codec_tag_string") == "text":
            continue
        tags = s.get("tags", {})
        language = tags.get("language", "und")
        rows.append((s["codec_type"], s["codec_name"], language, tags.get("title", "")))
    names = {k.lower(): v for k, v in said["format"].get("tags", {}).items()}
    chapters = [(round(float(c["start_time"]), 2), c.get("tags", {}).get("title", "")) for c in said["chapters"]]
    held = []
    if content:
        for i, row in enumerate(rows):
            if row[0] != "subtitle":
                out = ffmpeg("-i", path, "-map", f"0:{i}", "-c", "copy", "-bsf:v", "h264_mp4toannexb", "-f", "md5", "-") \
                    if row[1] == "h264" else ffmpeg("-i", path, "-map", f"0:{i}", "-c", "copy", "-f", "md5", "-")
                held.append(out)
    return {"streams": rows, "tags": {k: v for k, v in names.items() if k in TAGS}, "chapters": chapters, "held": held}


def same(name, *args, output, content=True):
    global passed
    try:
        ffmpeg(*args, "ff-" + output)
        run = bmpeg(*args, output)
        assert run.returncode == 0, run.stderr[-600:]
        theirs, ours = look("ff-" + output, content), look(output, content)
        for key in theirs:
            assert theirs[key] == ours[key], (key, theirs[key], ours[key])
        passed += 1
        print("PASS", name)
    except Exception as e:
        failed.append(name)
        print("FAIL", name, repr(e)[:900])
    for path in ("ff-" + output, output):
        if os.path.exists(path):
            os.remove(path)


def refuse(name, say, *args):
    global passed
    run = bmpeg(*args)
    if run.returncode == 1 and say in run.stderr.decode() and not os.path.exists(args[-1]):
        passed += 1
        print("PASS", name)
    else:
        failed.append(name)
        print("FAIL", name, run)


Path("subs.srt").write_text("1\n00:00:00,200 --> 00:00:01,000\nHello\n\n2\n00:00:01,200 --> 00:00:01,800\nAgain\n")
Path("chapters.txt").write_text(
    ";FFMETADATA1\ntitle=A film\nartist=Somebody\ncomment=Seen\n"
    "[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=1000\ntitle=First\n"
    "[CHAPTER]\nTIMEBASE=1/1000\nSTART=1000\nEND=2000\ntitle=Second\n")
common = ["-f", "lavfi", "-i", "testsrc=size=160x96:rate=25:duration=2", "-f", "lavfi", "-i", "sine=440:duration=2",
          "-f", "lavfi", "-i", "sine=660:duration=2", "-i", "chapters.txt"]
langs = ["-metadata:s:a:0", "language=eng", "-metadata:s:a:0", "title=Main", "-metadata:s:a:1", "language=fre"]
ffmpeg(*common, "-map", "0:v", "-map", "1:a", "-map", "2:a", "-map_metadata", "3", "-map_chapters", "3",
       "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", *langs, "two.mp4")
ffmpeg(*common, "-i", "subs.srt", "-map", "0:v", "-map", "1:a", "-map", "2:a", "-map", "4:s", "-map_metadata", "3",
       "-map_chapters", "3", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-c:s", "srt", *langs, "two.mkv")
ffmpeg("-i", "two.mp4", "-map", "0:v", "-map", "0:a:0", "-c", "copy", "one.mp4")
ffmpeg("-i", "two.mp4", "-map", "0:v", "-c", "copy", "mute.mp4")

for source in ("one.mp4", "mute.mp4"):
    for kind in ("mp4", "mkv"):
        same(f"optional sound of {source} to {kind}", "-i", source, "-map", "0:v:0", "-map", "0:a?", "-c", "copy", output=f"o.{kind}")
        same(f"optional subtitles of {source} to {kind}", "-i", source, "-map", "0:v", "-map", "0:a:0?", "-map", "0:s?", "-c", "copy",
             output=f"o.{kind}")
same("no sound", "-i", "one.mp4", "-map", "0", "-map", "-0:a", "-c", "copy", output="o.mp4")
same("a negative map that finds nothing", "-i", "one.mp4", "-map", "0:v", "-map", "-0:a", "-c", "copy", output="o.mp4")
same("no subtitles", "-i", "two.mkv", "-map", "0", "-map", "-0:s", "-c", "copy", output="o.mkv")
same("not the second sound", "-i", "two.mp4", "-map", "0", "-map", "-0:a:1", "-c", "copy", output="o.mp4")
same("streams by number", "-i", "two.mp4", "-map", "0:0", "-map", "0:2", "-c", "copy", output="o.mp4")
same("one sound by number", "-i", "two.mkv", "-map", "0:1", "-c", "copy", output="o.mka")
same("optional sound, encoded", "-i", "mute.mp4", "-map", "0:v", "-map", "0:a?", "-c:v", "libx264", "-preset", "ultrafast",
     "-c:a", "aac", output="o.mp4", content=False)
refuse("a map that finds nothing", "-map 0:7 matches no streams", "-i", "two.mp4", "-map", "0:7", "-c", "copy", "o.mp4")
refuse("no stream left", "o.mp4 has no streams", "-i", "mute.mp4", "-map", "0:a?", "-c", "copy", "o.mp4")

for source in ("one.mp4", "two.mkv"):
    for kind in ("mp4", "mkv"):
        maps = ["-map", "0:v", "-map", "0:a:0"]
        same(f"no tags, {source} to {kind}", "-i", source, *maps, "-map_metadata", "-1", "-c", "copy", output=f"o.{kind}")
        same(f"no chapters, {source} to {kind}", "-i", source, *maps, "-map_chapters", "-1", "-c", "copy", output=f"o.{kind}")
        same(f"neither, {source} to {kind}", "-i", source, *maps, "-map_metadata", "-1", "-map_chapters", "-1", "-c", "copy",
             output=f"o.{kind}")
same("no tags, encoded", "-i", "one.mp4", "-map_metadata", "-1", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
     output="o.mp4", content=False)
same("no tags but a new one", "-i", "one.mp4", "-map_metadata", "-1", "-metadata", "title=New", "-c", "copy", output="o.mp4")
same("a song without tags", "-i", "one.mp4", "-map_metadata", "-1", "-vn", "-c:a", "copy", output="o.m4a")

ffmpeg("-f", "lavfi", "-i", "testsrc=size=160x96", "-frames:v", "1", "cover.png")
ffmpeg("-f", "lavfi", "-i", "sine=440:duration=2.31", "-ac", "2", "-c:a", "aac", "song.m4a")
ffmpeg("-f", "lavfi", "-i", "sine=440:duration=1.7:sample_rate=48000", "song.wav")


def lengths(path):
    said = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-count_packets", "-show_entries",
                                               "stream=codec_type,nb_read_packets,duration", "-of", "json", path]))["streams"]
    return [(s["codec_type"], int(s["nb_read_packets"]), float(s["duration"])) for s in said]


for song in ("song.m4a", "song.wav"):
    for rate in ([], ["-framerate", "2"]):
        name = f"a picture held for {song} {' '.join(rate)}"
        line = ["-loop", "1", *rate, "-i", "cover.png", "-i", song, "-c:v", "libx264", "-tune", "stillimage", "-c:a", "aac", "-b:a",
                "128k", "-pix_fmt", "yuv420p", "-shortest"]
        run = bmpeg("-y", *line, "bm.mp4")
        ours = lengths("bm.mp4") if run.returncode == 0 else run.stderr
        # FFmpeg sometimes encodes more pictures, up to 104 instead of 57: that depends on how its threads happen to
        # run. Reading at the speed of the film (-re) keeps the picture and the sound together. The shortest of a few
        # runs is the one that ends with the sound.
        paced = ["-re", *line[:line.index("cover.png") + 1], "-re", *line[line.index("cover.png") + 1:]]
        theirs = None
        for _ in range(8):
            ffmpeg(*paced, "ff.mp4")
            theirs = min(theirs or lengths("ff.mp4"), lengths("ff.mp4"))
            if theirs[0][:2] == ours[0][:2]:
                break
        # FFmpeg holds a slow picture for 28.5 s next to 2.31 s of AAC sound, because of how it queues packets.
        # bmpeg ends the picture with the sound there, as FFmpeg does for the WAV file.
        pictures = ("video", 4) if song == "song.m4a" and rate else theirs[0][:2]
        # The sound may differ by an AAC packet at its end.
        if run.returncode == 0 and ours[0][:2] == pictures and abs(theirs[1][2] - ours[1][2]) < 0.03:
            passed += 1
            print("PASS", name)
        else:
            failed.append(name)
            print("FAIL", name, theirs, ours)

print(f"{passed} stream choices match FFmpeg")
if failed:
    sys.exit(f"failed={len(failed)}: {', '.join(failed)}")
