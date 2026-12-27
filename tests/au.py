"""Compare Sun AU audio samples and metadata with FFmpeg on small synthetic tracks."""
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

binary = str(Path(sys.argv[1]).resolve())
CODES = {1: "mulaw", 2: "s8", 3: "s16be", 4: "s24be", 5: "s32be", 6: "f32be", 27: "alaw"}


def ff(*args, data=None):
    return subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", "-y", *args], input=data, timeout=15)


def run(*args, data=None, reject=False):
    p = subprocess.run([binary, *args], input=data, capture_output=True, timeout=15,
                       env={**os.environ, "PATH": "/nonexistent"})
    assert p.returncode == int(reject), (args, p.returncode, p.stderr)
    if reject:
        assert b"bmpeg:" in p.stderr and not Path(args[-1]).exists(), (args, p.stderr)
    return p.stdout


def info(path):
    return json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-show_entries", "stream=codec_name,sample_rate,channels,duration_ts",
        "-of", "json", path], timeout=10))["streams"]


def fixture(channels):
    data = b"".join(struct.pack("<h", (i * 2203 % 65536) - 32768) for i in range(101 * channels))
    ff("-f", "s16le", "-ar", "16000", "-ac", str(channels), "-i", "-", "src.wav", data=data)


def inputs():
    for channels in (1, 2):
        fixture(channels)
        for tag, name in CODES.items():
            ff("-i", "src.wav", "-c:a", "pcm_" + name, "ref.au")
            blob = Path("ref.au").read_bytes()
            assert struct.unpack(">4s5I", blob[:24]) == (b".snd", 32, len(blob)-32, tag, 16000, channels)
            ff("-i", "ref.au", "-c:a", "pcm_s16le", "ref.wav")
            run("-y", "-i", "ref.au", "-c:a", "pcm_s16le", "out.wav")
            assert info("out.wav") == info("ref.wav"), name
            expected = ff("-i", "ref.wav", "-f", "s16le", "-")
            assert ff("-i", "out.wav", "-f", "s16le", "-") == expected, name
            stream = blob[:8] + b"\xff"*4 + blob[12:]
            assert run("-i", "-", "-f", "s16le", "-", data=stream) == expected, name
    for bad in (blob[:20], blob[:-1], b"oops"+blob[4:], blob[:4]+bytes(4)+blob[8:],
                blob[:12]+bytes(4)+blob[16:], blob[:20]+bytes(4)+blob[24:]):
        Path("bad.au").write_bytes(bad)
        run("-i", "bad.au", "bad.wav", reject=True)
    assert not list(Path(".").glob("*.tmp.*"))
    print("AU file and pipe inputs, tags, decoded samples and invalid headers passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        os.chdir(folder)
        inputs()
