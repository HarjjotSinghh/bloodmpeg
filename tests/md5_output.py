"""Compare single-stream MD5 output and input metadata with FFmpeg and ffprobe."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def invoke(*args, fail=False):
    result = subprocess.run([binary, *args], env={**os.environ, "PATH": "/nonexistent"},
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    if fail:
        assert result.returncode == 1 and result.stderr and not result.stdout, (args, result)
    else:
        assert result.returncode == 0, (args, result.stderr)
    return result.stdout


def ff(*args):
    return subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", "-xerror", *args], timeout=30)


def compare(path, video=False):
    fields = "codec_name,width,height,pix_fmt" if video else "codec_name,sample_rate,channels"
    probe = ["-show_entries", "stream=" + fields, "-of", "json", path]
    reference = json.loads(subprocess.check_output(["ffprobe", "-v", "error", *probe], timeout=30))
    assert json.loads(invoke(*probe)) == reference, (path, reference)
    raw = ff("-i", path, "-f", "rawvideo" if video else "s16le", "-")
    expected = ff("-i", path, "-f", "md5", "-")
    assert raw and expected == b"MD5=" + hashlib.md5(raw).hexdigest().encode() + b"\n"
    assert invoke("-i", path, "-f", "md5", "-") == expected, path
    extra = ["-map", "0:v:0", "-an", "-c:v", "rawvideo"] if video else ["-map", "0:a:0", "-vn", "-c:a", "pcm_s16le"]
    args = ["-i", path, *extra, "-f", "md5"]
    assert invoke(*args, "pipe:1") == ff(*args, "pipe:1") == expected, args
    dest = Path(path + ".md5")
    assert not invoke(*args, dest)
    assert dest.read_bytes() == expected
    print(path, reference["streams"], expected.decode().strip())
    return expected


def check():
    tone = ["-f", "lavfi", "-i", "sine=frequency=997:r=48000:d=0.763"]
    ff(*tone, "tone.flac")
    ff(*tone, "-metadata", "title=Not part of the digest", "same.wav")
    ff(*tone, "-ac", "2", "-c:a", "pcm_s24le", "wide.wav")
    ff("-f", "lavfi", "-i", "testsrc2=s=96x64:r=25:d=0.28", "film.y4m")
    ff("-f", "lavfi", "-i", "testsrc2=s=34x26:r=10:d=0.9", "odd-block.y4m")
    assert compare("tone.flac") == compare("same.wav")
    compare("wide.wav")
    compare("film.y4m", True)
    compare("odd-block.y4m", True)

    dest = Path("protected.md5")
    dest.write_bytes(b"keep")
    invoke("-i", "tone.flac", "-f", "md5", dest, fail=True)
    assert dest.read_bytes() == b"keep"
    assert not invoke("-y", "-i", "tone.flac", "-f", "md5", dest)
    assert dest.read_bytes() == Path("tone.flac.md5").read_bytes()
    original = Path("same.wav").read_bytes()
    invoke("-y", "-i", "same.wav", "-f", "md5", "same.wav", fail=True)
    assert Path("same.wav").read_bytes() == original
    Path("broken.y4m").write_bytes(Path("film.y4m").read_bytes()[:-1])
    Path("broken.flac").write_bytes(Path("tone.flac").read_bytes()[:-32])
    for path, options in (("broken.y4m", []), ("broken.flac", []), ("tone.flac", ["-c", "copy"]),
                          ("same.wav", ["-af", "volume=0"]), ("film.y4m", ["-vn"]),
                          ("film.y4m", ["-map", "0:v", "-map", "0:v"])):
        invoke("-i", path, *options, "-f", "md5", "bad.md5", fail=True)
        assert not Path("bad.md5").exists()
    print("PASS 15 MD5 outputs, 5 stream metadata comparisons, overwrite and 8 refusals")


if __name__ == "__main__":
    binary = str(Path(sys.argv[1]).resolve())
    with tempfile.TemporaryDirectory(prefix="bmpeg-md5-") as work:
        os.chdir(work)
        check()
