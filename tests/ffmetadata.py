"""Check ffmetadata exports by reading both outputs back with ffprobe."""
import json
import os
import subprocess
import sys
import tempfile
from fractions import Fraction
from pathlib import Path


def ff(*args):
    return subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", *args], timeout=30)


def fixtures():
    Path("in.txt").write_text(";FFMETADATA1\ntitle=Chai\\=yes\nartist=Tea\n"
                              "[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=200\ntitle=Intro\n"
                              "[CHAPTER]\nTIMEBASE=1/1000\nSTART=200\nEND=500\ntitle=Two\\#2\n")
    for ext, codec in (("m4a", "aac"), ("mkv", "flac"), ("mp3", "libmp3lame"), ("wav", "pcm_s16le"), ("flac", "flac")):
        source = "src." + ext
        ff("-f", "lavfi", "-i", "sine=r=16000:d=0.5", "-i", "in.txt", "-map_metadata", "1",
           "-map_chapters", "1" if ext in ("m4a", "mkv") else "-1", "-metadata",
           "comment=hi; #=xx\\abc\nend", "-c:a", codec, source)
        yield source


def read(text, writer):
    assert text.startswith(b";FFMETADATA1\n")
    data = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-of", "json", "-show_chapters",
                      "-show_format", "-f", "ffmetadata", "-i", "-"], input=text, timeout=30))
    tags = data["format"]["tags"]
    assert tags.pop("encoder").startswith(writer)
    # The writer can choose a different time base for the same timestamp.
    return tags, [(Fraction(c["time_base"]) * c["start"], Fraction(c["time_base"]) * c["end"], c.get("tags", {}))
                  for c in data["chapters"]]


def run(*args, reject=False):
    p = subprocess.run([sys.argv[1], *args], env={**os.environ, "PATH": ""}, capture_output=True, timeout=30)
    if reject:
        assert p.returncode == 1 and not p.stdout and b"bmpeg:" in p.stderr, p
    else:
        assert p.returncode == 0, p.stderr
    return p.stdout


def main():
    for src in fixtures():
        for flags in ([], ["-map_chapters", "-1"], ["-map_metadata", "-1", "-map_chapters", "-1"]):
            args = ["-i", src, *flags, "-f", "ffmetadata"]
            ref = read(ff(*args, "-"), "Lavf")
            assert read(run(*args, "-"), "bmpeg") == ref, (src, flags, ref)
            out = Path("export.txt")
            run("-y", *args, out)
            assert read(out.read_bytes(), "bmpeg") == ref
            before = out.read_bytes()
            run("-n", *args, out, reject=True)
            assert out.read_bytes() == before
    for bad in (["-map_chapters", "1"], ["-i", "src.flac"], ["-c", "copy"], ["-map_metadata", "2"]):
        run("-i", "src.wav", *bad, "-f", "ffmetadata", "bad.txt", reject=True)
        assert not Path("bad.txt").exists()
    original = Path("src.wav").read_bytes()
    run("-y", "-i", "src.wav", "-f", "ffmetadata", "src.wav", reject=True)
    assert Path("src.wav").read_bytes() == original
    print("ffmetadata tags, chapters, escaping, selection and overwrite checks passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        os.chdir(tmp)
        main()
