"""Compare whole-stream MD5 and SHA output and input metadata with FFmpeg and ffprobe."""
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


HASHES = ("md5", "sha160", "sha256", "sha384", "sha512")


def compare(path, video=False, check_probe=True):
    fields = "codec_name,width,height,pix_fmt" if video else "codec_name,sample_rate,channels"
    probe = ["-show_entries", "stream=" + fields, "-of", "json", path]
    reference = json.loads(subprocess.check_output(["ffprobe", "-v", "error", *probe], timeout=30))
    if check_probe:
        assert json.loads(invoke(*probe)) == reference, (path, reference)
    raw = ff("-i", path, "-f", "rawvideo" if video else "s16le", "-")
    extra = ["-map", "0:v:0", "-an", "-c:v", "rawvideo"] if video else ["-map", "0:a:0", "-vn", "-c:a", "pcm_s16le"]
    digests = {}
    for muxer, algorithm in [("md5", "md5")] + [("hash", a) for a in HASHES]:
        base = ["-i", path, "-f", muxer]
        if muxer == "hash" and algorithm != "sha256":
            base += ["-hash", algorithm]
        expected = ff(*base, "-")
        assert raw and expected == (algorithm.upper() + "=" + hashlib.new("sha1" if algorithm == "sha160" else algorithm, raw).hexdigest() + "\n").encode()
        assert invoke(*base, "-") == expected, path
        args = ["-i", path, *extra, "-f", muxer]
        if algorithm == "sha256":
            explicit = [*base, "-hash", "sha256", "-"]
            assert invoke(*explicit) == ff(*explicit) == expected, path
        if muxer == "hash":
            args += ["-hash", algorithm.capitalize()]
        assert invoke(*args, "pipe:1") == ff(*args, "pipe:1") == expected, args
        dest = Path(f"{path}.{muxer}.{algorithm}")
        assert not invoke(*args, dest)
        assert dest.read_bytes() == expected
        digests[algorithm] = expected
        print(path, reference["streams"], expected.decode().strip())
    return digests


def guards(muxer, algorithm):
    output = ["-f", muxer]
    if muxer == "hash" and algorithm != "sha256":
        output += ["-hash", algorithm]
    dest = Path("protected." + algorithm)
    dest.write_bytes(b"keep")
    invoke("-i", "tone.flac", *output, dest, fail=True)
    assert dest.read_bytes() == b"keep"
    assert not invoke("-y", "-i", "tone.flac", *output, dest)
    assert dest.read_bytes() == Path(f"tone.flac.{muxer}.{algorithm}").read_bytes()
    original = Path("same.wav").read_bytes()
    invoke("-y", "-i", "same.wav", *output, "same.wav", fail=True)
    assert Path("same.wav").read_bytes() == original
    bad = Path("bad." + algorithm)
    for path, options in (("broken.y4m", []), ("broken.flac", []), ("tone.flac", ["-c", "copy"]),
                          ("same.wav", ["-af", "volume=0"]), ("film.y4m", ["-vn"]),
                          ("film.y4m", ["-map", "0:v", "-map", "0:v"])):
        invoke("-i", path, *options, *output, bad, fail=True)
        assert not bad.exists()


def check():
    tone = ["-f", "lavfi", "-i", "sine=frequency=997:r=48000:d=0.763"]
    ff(*tone, "tone.flac")
    ff(*tone, "-metadata", "title=Not part of the digest", "same.wav")
    ff(*tone, "-ac", "2", "-c:a", "pcm_s24le", "wide.wav")
    ff(*tone, "-c:a", "alac", "tone.m4a")
    ff("-f", "lavfi", "-i", "testsrc2=s=96x64:r=25:d=0.28", "film.y4m")
    ff("-f", "lavfi", "-i", "testsrc2=s=34x26:r=10:d=0.9", "odd-block.y4m")
    assert compare("tone.flac") == compare("same.wav")
    compare("tone.m4a", check_probe=False)
    compare("wide.wav")
    compare("film.y4m", True)
    compare("odd-block.y4m", True)

    Path("broken.y4m").write_bytes(Path("film.y4m").read_bytes()[:-1])
    Path("broken.flac").write_bytes(Path("tone.flac").read_bytes()[:-32])
    guards("md5", "md5")
    for algorithm in HASHES:
        guards("hash", algorithm)
    for name in ("sha1", "SHA-256", "SHA-384", "SHA-512"):
        invalid = ["-i", "tone.flac", "-f", "hash", "-hash", name, "-"]
        ref = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", *invalid], capture_output=True, timeout=30)
        assert ref.returncode != 0 and not ref.stdout, ref
        invoke(*invalid, fail=True)
    for option in (["-hash", "sha224"], ["-hash", "sha256", "-hash", "sha512"]):
        invoke("-i", "tone.flac", "-f", "hash", *option, "bad.sha256", fail=True)
        assert not Path("bad.sha256").exists()
    print("PASS 15 SHA160, 15 SHA384, 15 SHA512, 20 SHA256 and 30 MD5 outputs, 5 stream probes, overwrite and refusal checks")


if __name__ == "__main__":
    binary = str(Path(sys.argv[1]).resolve())
    with tempfile.TemporaryDirectory(prefix="bmpeg-md5-") as work:
        os.chdir(work)
        check()
