"""AIFF file and pipe comparisons against FFmpeg for signed PCM."""
from pathlib import Path
import os
import struct
import tempfile

from au import ff, info, run


def examples():
    for channels, rate in ((1, 44100), (2, 48000), (1, 11025)):
        raw = b"".join(struct.pack("<h", (i * 2571 % 65536) - 32768) for i in range(channels * 101))
        ff("-f", "s16le", "-ar", str(rate), "-ac", str(channels), "-i", "-", "source.wav", data=raw)
        for codec in ("s8", "s16be", "s24be", "s32be"):
            ff("-i", "source.wav", "-c:a", "pcm_" + codec, "ref.aiff")
            yield channels, rate, codec, Path("ref.aiff").read_bytes()


def inputs():
    for channels, rate, codec, blob in examples():
        expected = ff("-i", "ref.aiff", "-f", "s16le", "-")
        assert len(expected) == channels * 101 * 2
        run("-y", "-i", "ref.aiff", "-c:a", "pcm_s16le", "ours.wav")
        assert info("ours.wav")[0]["sample_rate"] == str(rate)
        assert ff("-i", "ours.wav", "-f", "s16le", "-") == expected, codec
        assert run("-i", "-", "-f", "s16le", "-", data=blob) == expected, codec

    # An unrelated chunk with an odd byte count plus an SSND offset.
    chunk = b"NAME" + struct.pack(">I", 3) + b"abc\0"
    extra = (blob[:4] + struct.pack(">I", len(blob) - 8 + len(chunk) + 2) + blob[8:12] + chunk + blob[12:42]
             + struct.pack(">II", len(blob) - 44, 2) + blob[50:54] + b"xy" + blob[54:])
    Path("offset.aif").write_bytes(extra)
    assert run("-i", "offset.aif", "-f", "s16le", "-") == expected
    for bad in (blob[:12], blob[:-1], blob[:8] + b"AIFC" + blob[12:], blob[:20] + bytes(2) + blob[22:],
                blob[:22] + bytes(4) + blob[26:], blob[:28] + bytes(10) + blob[38:],
                blob[:37] + b"\1" + blob[38:], blob[:46] + b"\xff" * 4 + blob[50:]):
        Path("bad.aiff").write_bytes(bad)
        run("-i", "bad.aiff", "invalid.wav", reject=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        os.chdir(folder)
        inputs()
        print("AIFF signed PCM inputs and malformed chunks passed")
