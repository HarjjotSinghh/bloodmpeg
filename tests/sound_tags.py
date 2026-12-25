"""Compare audio metadata with FFmpeg and compare decoded samples before and after tagging."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

binary = str(Path(sys.argv[1] if len(sys.argv) > 1 else "out/bmpeg").resolve())
work = tempfile.TemporaryDirectory(prefix="bmpeg-sound-tags-")
os.chdir(work.name)
passed = 0
failed = []
outputs = ("mp3", "flac", "ogg", "opus")


def run(tool, *args):
    env = {**os.environ, "PATH": "/nonexistent"} if tool == binary else os.environ
    p = subprocess.run([tool, *args], capture_output=True, timeout=180, env=env)
    assert p.returncode == 0 and (tool == binary or not p.stderr), (tool, p.returncode, p.stderr[:500])
    return p.stdout


def ff(*args):
    return run("ffmpeg", "-nostdin", "-v", "error", "-y", *args)


def probe(path):
    return json.loads(run("ffprobe", "-v", "warning", "-show_format", "-show_streams",
                          "-show_chapters", "-of", "json", path))


def tags(entry):
    return {k.lower(): v for k, v in entry.get("tags", {}).items() if k.lower() != "encoder"}


def look(path):
    info = probe(path)
    chapters = [(c["start_time"], c["end_time"] if path.endswith(".mp3") else None, tags(c))
                for c in info["chapters"]]
    return tags(info["format"]), tags(info["streams"][0]), chapters


def pcm(path):
    # Raw PCM has no metadata. Disable output tag copying so FFmpeg does not warn about
    # discarding encoded_by on the way to PCM. Input and decoder warnings still fail.
    return run("ffmpeg", "-nostdin", "-v", "warning", "-i", path, "-map", "0:a:0",
               "-map_metadata", "-1", "-f", "f32le", "-")


def case(name, check, *args):
    global passed
    try:
        check(*args)
        passed += 1
        print("PASS", name)
    except Exception as error:
        failed.append(name)
        print("FAIL", name, str(error)[:500])


def compare(src, kind, options=(), edits=()):
    ours, theirs = f"out.{kind}", f"ff.{kind}"
    args = ("-i", src, "-vn", *options)
    # Global -metadata cannot override an existing Ogg stream tag in FFmpeg. Target the stream
    # explicitly for the requested replace and delete semantics.
    stream = src.endswith((".ogg", ".opus")) and kind in ("ogg", "opus")
    oracle = ["-metadata:s:a:0" if stream and a == "-metadata" else a for a in edits]
    ff(*args, *oracle, theirs)
    run(binary, "-y", *args, *edits, ours)
    got, want = look(ours), look(theirs)
    assert got == want, (got, want)
    plain = f"plain.{kind}"
    run(binary, "-y", *args, "-map_metadata", "-1", "-map_chapters", "-1", plain)
    assert pcm(ours) == pcm(plain)
    assert probe(ours)["streams"][0]["duration"] == probe(plain)["streams"][0]["duration"]


source = ("-f", "lavfi", "-i", "sine=r=48000:d=3.5")
fields = ("-metadata", "title=चाय 🎧", "-metadata", "artist=Müller", "-metadata", "comment=One",
          "-metadata", "album_artist=Group", "-metadata", "track=2/9", "-metadata", "other=more=here")
for ext in (*outputs, "m4a", "wav", "mkv"):
    src = "in." + ext
    ff(*source, *fields, *(("-c:a", "aac") if ext == "mkv" else ()), src)
    for out in outputs:
        case(f"{ext} to {out}", compare, src, out)

Path("meta.txt").write_text(""";FFMETADATA1
title=A song
[CHAPTER]
TIMEBASE=1/1000
START=0
END=1002
title=First
[CHAPTER]
TIMEBASE=1/1000
START=1002
END=3500
title=दूसरा
""")
ff(*source, "-i", "meta.txt", "-map_metadata", "1", "-map_chapters", "1", "-c:a", "aac", "chap.mkv")
for out in outputs:
    src = "in." + out
    case("edit " + out, compare, "in.flac", out, (), ("-metadata", "artist=", "-metadata", "title=新",
                                                      "-metadata", "Custom=a=b"))
    case("drop " + out, compare, src, out, ("-c", "copy"), ("-map_metadata", "-1", "-metadata", "title=New"))
    case("copy " + out, compare, src, out, ("-c", "copy"), ("-metadata", "title=New", "-metadata", "artist="))
    case("large " + out, compare, src, out, ("-c", "copy"), ("-metadata", "notes=" + "é" * 36000))
    case("chapters " + out, compare, "chap.mkv", out)
    case("omit chapters " + out, compare, "chap.mkv", out, (), ("-map_chapters", "-1"))
for out in ("flac", "opus"):
    case("cut " + out, compare, "in." + out, out, ("-ss", "1", "-t", "2", "-c", "copy"))

for kind in ("mp3", "opus"):
    chaptered = "chaptered." + kind
    ff("-i", "chap.mkv", chaptered)
    case("strip source chapters " + kind, compare, chaptered, kind, ("-c", "copy"), ("-map_chapters", "-1"))
    case("keep unnamed chapters " + kind, compare, chaptered, kind, ("-c", "copy"), ("-map_metadata", "-1"))

names = ("album composer genre copyright encoded_by album_artist performer disc publisher track lyrics "
         "album-sort artist-sort title-sort disc_subtitle grouping").split()
mapped = [item for key in names for item in ("-metadata", key + "=7")]
mapped += ["-metadata", "language=eng", "-metadata", "compilation=1", "-metadata", "date=2024"]
for kind in outputs:
    case("field names " + kind, compare, "in.wav", kind, (), mapped)
    case("long encoded " + kind, compare, "in.wav", kind, (), ("-metadata", "notes=" + "a" * 70000))


def streamed():
    # Extend the FFmpeg fixture with sparse silence so only the streaming converter can take it.
    header = bytearray(Path("in.wav").read_bytes())
    at = header.index(b"data") + 4
    size = 270 << 20
    header[at:at + 4] = size.to_bytes(4, "little")
    header[4:8] = (at + 4 + size - 8).to_bytes(4, "little")
    with open("long.wav", "wb") as f:
        f.write(header)
        f.truncate(at + 4 + size)
    compare("long.wav", "flac", ("-t", "2"), ("-metadata", "artist=Stream"))


def damaged(kind):
    data = bytearray(Path("in." + kind).read_bytes())
    if kind == "mp3":
        data[6:10] = bytes([127]) * 4
    elif kind == "flac":
        data[46:50] = b"\xff" * 4
    else:
        data = data[:80]
    path = "broken." + kind
    Path(path).write_bytes(data)
    p = subprocess.run([binary, "-y", "-i", path, "-c", "copy", "-metadata", "title=x", "fixed." + kind],
                       capture_output=True, timeout=20)
    assert p.returncode in (0, 1) and b"panic" not in p.stderr.lower(), (p.returncode, p.stderr[:300])
    if p.returncode == 0:
        assert look("fixed." + kind)[int(kind in ("ogg", "opus"))]["title"] == "x"


case("streamed FLAC", streamed)
for out in outputs:
    case("damaged " + out, damaged, out)

print(f"{passed} passed, {len(failed)} failed")
sys.exit(bool(failed))
