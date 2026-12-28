"""Compare packet dumps and hashes with ffprobe on local files."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def call(tool, *args):
    env = {**os.environ, "PATH": "/nonexistent"} if tool == binary else os.environ
    return subprocess.run([tool, "-v", "error", *args], capture_output=True, env=env, timeout=30)


def same(path, *args):
    want = call("ffprobe", *args, path)
    got = call(binary, *args, path)
    assert want.returncode == 0, (args, want.stderr)
    assert got.returncode == 0, (args, got.stderr)
    if "json" in args:
        ref, ours = (json.loads(p.stdout)["packets"] for p in (want, got))
        assert ref and all("data" in p or "data_hash" in p for p in ref)
        assert ours == ref, (path, args, str(ours)[:250], str(ref)[:250])
        assert [list(p) for p in ours] == [list(p) for p in ref], args
    else:
        assert want.stdout and got.stdout == want.stdout, (path, args, got.stdout[:200], want.stdout[:200])


def check():
    tone = ["-f", "lavfi", "-i", "sine=r=48000:d=0.27"]
    picture = ["-f", "lavfi", "-i", "testsrc2=s=96x64:r=25:d=0.28"]
    for name in ("tone.wav", "tone.flac", "tone.aac", "tone.mp3", "tone.ogg"):
        subprocess.run(["ffmpeg", "-v", "error", *tone, name], check=True)
    subprocess.run(["ffmpeg", "-v", "error", *picture, *tone, "-c:v", "libx264", "-c:a", "aac", "film.mp4"], check=True)
    # Every ASCII character, controls, high bytes and a short final line.
    subprocess.run(["ffmpeg", "-v", "error", "-f", "u8", "-ar", "8000", "-i", "-", "-c:a", "pcm_u8", "all.wav"],
                   input=bytes(range(256)) + b"end", check=True)
    for name in ("tone.wav", "tone.flac", "tone.aac", "tone.mp3", "film.mp4", "all.wav"):
        for algorithm in ("md5", "Sha160", "SHA256", "sha384", "SHA512"):
            same(name, "-show_packets", "-show_data_hash", algorithm, "-of", "json")
        same(name, "-show_packets", "-show_data", "-read_intervals", "%+#2", "-of", "json")
    for form in ("default", "csv=p=0", "json"):
        same("film.mp4", "-show_entries", "packet=pts,size,data_hash", "-select_streams", "a:0",
             "-show_data_hash", "sha256", "-read_intervals", "%+#3", "-of", form)
        same("all.wav", "-show_entries", "packet=data,data_hash", "-show_data", "-show_data_hash", "MD5", "-of", form)
    for tool in ("ffprobe", binary):
        bad = call(tool, "-show_packets", "-show_data_hash", "sha1", "tone.wav")
        assert bad.returncode != 0 and bad.stderr, tool
    for args in (["-show_packets", "-show_data_hash", "invalid", "tone.wav"],
                 ["-show_packets", "-show_data", "tone.ogg"],
                 ["-show_packets", "-show_data_hash", "md5", "tone.ogg"],
                 ["-show_packets", "film.mp4", "-show_data_hash"]):
        got = call(binary, *args)
        assert got.returncode == 1 and got.stderr and not got.stdout, (args, got.stderr)
    print("PASS 42 packet dump and hash comparisons plus 5 refusals")


if __name__ == "__main__":
    binary = str(Path(sys.argv[1]).resolve())
    with tempfile.TemporaryDirectory() as work:
        os.chdir(work)
        check()
