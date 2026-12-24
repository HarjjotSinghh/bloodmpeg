"""Exercise the installed CLI with FFmpeg available only to the test harness."""
import json
import os
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

binary = Path(sys.argv[1]).resolve()


def command(*args):
    return subprocess.check_output(args, timeout=45)


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", "-xerror", *args)


def convert(*args, reject=False):
    result = subprocess.run([binary, *args], env={**os.environ, "PATH": "/nonexistent"},
                            capture_output=True, timeout=45)
    assert result.returncode == int(reject), (args, result.returncode, result.stderr)
    if reject:
        assert b"bloodmpeg:" in result.stderr, result.stderr


def probe(path):
    data = command("ffprobe", "-v", "error", "-of", "json", "-show_entries",
                   "stream=width,height,pix_fmt,codec_name:packet=pts_time", path)
    info = json.loads(data)
    return info["streams"], [p["pts_time"] for p in info["packets"]]


def pixels(path, filters="null"):
    return ffmpeg("-i", path, "-vf", filters, "-fps_mode", "passthrough", "-f", "rawvideo", "-")


def video():
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x96:rate=30000/1001",
           "-frames:v", "75", "test input.y4m")
    ffmpeg("-i", "test input.y4m", "-c:v", "ffv1", "-level", "3", "-g", "1",
           "-slices", "4", "-coder", "range_def", "-slicecrc", "1", "reference.mkv")
    _, timestamps = probe("reference.mkv")
    assert len(timestamps) == 75
    for index, (source, spec, reference, width, height) in enumerate([
        ("test input.y4m", "hflip", "hflip", 160, 96),
        ("reference.mkv", "crop=128:80:8:4,vflip,scale=256:160",
         "crop=128:80:8:4,vflip,scale=256:160:flags=neighbor", 256, 160),
        ("0.mkv", "hflip", "hflip", 160, 96),
        ("reference.mkv", "gray", "lutyuv=u=128:v=128", 160, 96),
        ("reference.mkv", "negate", "negate", 160, 96),
    ]):
        target = f"{index}.mkv"
        convert("-i", source, "-vf", spec, target)
        streams, pts = probe(target)
        assert streams == [dict(width=width, height=height, pix_fmt="yuv420p", codec_name="ffv1")]
        assert pts == timestamps, (source, pts[:5], timestamps[:5])
        assert pixels(target) == pixels(source, reference), spec
    assert pixels("2.mkv") == pixels("test input.y4m")
    print("PASS 5 video pipelines, 75 frames each, every plane and timestamp")


def audio():
    for channels in [1, 2]:
        source = f"{channels}.wav"
        coded = f"{channels}.flac"
        target = f"back{channels}.wav"
        with wave.open(source, "wb") as f:
            f.setparams((channels, 2, 44100, 0, "NONE", ""))
            f.writeframes(bytes(4410 * channels * 2))
        convert("-i", source, coded)
        convert("-i", coded, target)
        for path in [coded, target]:
            assert ffmpeg("-i", path, "-f", "s16le", "-") == bytes(4410 * channels * 2)
        with wave.open(target, "rb") as f:
            assert f.getparams()[:4] == (channels, 2, 44100, 4410)
    print("PASS mono and stereo WAV to FLAC to WAV")


def errors():
    sentinel = Path("keep.mkv")
    sentinel.write_bytes(b"existing")
    convert("-i", "reference.mkv", sentinel, reject=True)
    assert sentinel.read_bytes() == b"existing"
    for source, target in [("reference.mkv", "bad.mkv"), ("test input.y4m", "bad.mkv"),
                           ("1.wav", "bad.flac"), ("2.flac", "bad.wav")]:
        broken = Path("short" + Path(source).suffix)
        broken.write_bytes(Path(source).read_bytes()[:-1])
        convert("-i", broken, target, reject=True)
        assert not Path(target).exists()
    for spec in ["dance", "crop=32:32:1:0", "scale=99:0", "crop=32:16:18446744073709551615:0"]:
        convert("-i", "reference.mkv", "-vf", spec, "bad.mkv", reject=True)
        assert not Path("bad.mkv").exists()
    convert("-i", "1.wav", "-vf", "gray", "bad.flac", reject=True)
    ffmpeg("-i", "reference.mkv", "-i", "1.wav", "-c", "copy", "two-tracks.mkv")
    convert("-i", "two-tracks.mkv", "bad.mkv", reject=True)
    assert not Path("bad.mkv").exists()
    convert("-i", "missing.mkv", "bad.mkv", reject=True)
    convert(reject=True)
    print("PASS no overwrite, malformed inputs, invalid arguments and missing files")


with tempfile.TemporaryDirectory() as tmp:
    os.chdir(tmp)
    video()
    audio()
    errors()
