"""Check AC-3 encoding against FFmpeg.

Usage: python3 tests/ac3_encode.py out/bmpeg

FFmpeg decodes every file without a warning. Packets, times, lengths and stream values must be those of
FFmpeg's own encoder, and the sound must be at least as good at the same bitrate, by signal to noise
ratio or by noise to mask ratio. Never play the fixtures.
"""
import json
import math
import subprocess
import sys

sys.dont_write_bytecode = True
import enc_measure as measure
from enc_measure import bmpeg, command, decoded, ffmpeg, noise, probe, same

LAYOUTS = [(1, 0x4, "mono"), (2, 0x3, "stereo"), (3, 0x7, "3.0"), (4, 0x33, "quad"), (5, 0x37, "5.0"), (6, 0x3F, "5.1")]


def form_cases(d):
    """Every rate, layout and container, next to what FFmpeg writes."""
    count = 0
    source = d / "in.wav"
    for rate in (48000, 44100, 32000):
        for channels, mask, name in LAYOUTS:
            measure.write_wav(source, noise(rate // 2 + 77 * channels, channels, channels), rate, mask)
            for ending in ("ac3", "m4a") if rate != 48000 else ("ac3", "m4a", "mp4", "mov", "mkv", "mka", "ts"):
                ours, theirs = d / f"o.{ending}", d / f"t.{ending}"
                codec = [] if ending == "ac3" else ["-c:a", "ac3"]
                bmpeg("-i", source, *codec, ours)
                ffmpeg("-i", source, *codec, theirs)
                same(ours, theirs)
                a, b = decoded(ours, channels), decoded(theirs, channels)
                assert len(a[0]) == len(b[0]), (rate, name, ending, len(a[0]), len(b[0]))
                count += 1
    return count


def rate_cases(d):
    """Every bitrate, and one between two."""
    source = d / "in.wav"
    measure.write_wav(source, noise(24000, 2, 5), 48000)
    rates = [32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384, 448, 512, 576, 640, 200, 700]
    for kbit in rates:
        bmpeg("-i", source, "-b:a", f"{kbit}k", d / "o.ac3")
        ffmpeg("-i", source, "-b:a", f"{kbit}k", d / "t.ac3")
        same(d / "o.ac3", d / "t.ac3")
    return len(rates)


def quality_cases(d):
    """At the same bitrate the sound must not be worse than FFmpeg's."""
    cases = [(1, 96), (2, 96), (2, 128), (2, 192), (2, 384), (6, 448)]
    return measure.contest(d, "ac3", "ac3", [(channels, ["-b:a", f"{kbit}k"]) for channels, kbit in cases])


def option_cases(d):
    """Dialogue level, resampling, cuts and filters."""
    measure.write_wav(d / "in.wav", noise(60000, 2, 9), 48000)
    for level in (-31, -24, -1):
        for maker, name in ((bmpeg, "o.ac3"), (ffmpeg, "t.ac3")):
            maker("-i", d / "in.wav", "-dialnorm", level, d / name)
        a, b = (d / "o.ac3").read_bytes(), (d / "t.ac3").read_bytes()
        # acmod 2 has a two bit Dolby Surround mode, then the LFE flag and the five bits of dialnorm.
        assert (int.from_bytes(a[6:8], "big") >> 5 & 31) == (int.from_bytes(b[6:8], "big") >> 5 & 31) == -level
    cases = [["-ss", "0.25"], ["-t", "0.5"], ["-af", "volume=0.5"], ["-ar", "44100"], ["-ac", "1"]]
    for args in cases:
        bmpeg("-i", d / "in.wav", *args, "-c:a", "ac3", d / "o.m4a")
        ffmpeg("-i", d / "in.wav", *args, "-c:a", "ac3", d / "t.m4a")
        same(d / "o.m4a", d / "t.m4a")
    measure.write_wav(d / "low.wav", noise(22050, 1, 9), 22050)
    bmpeg("-i", d / "low.wav", d / "o.ac3")
    assert probe(d / "o.ac3")[0]["sample_rate"] == "32000"
    return 3 + len(cases) + 1


def picture_cases(d):
    """The sound next to a picture, in every container that takes both."""
    ffmpeg("-f", "lavfi", "-i", "testsrc=s=64x48:r=25:d=1.2", "-f", "lavfi", "-i", "anoisesrc=r=48000:d=1:seed=4:a=0.1",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-bf", "0", "-c:a", "aac", d / "film.mp4")
    count = 0
    for ending in ("mp4", "mov", "mkv", "ts"):
        for args in (["-c:v", "copy"], ["-c:v", "copy", "-shortest"], ["-c:v", "libx264"]):
            bmpeg("-i", d / "film.mp4", *args, "-c:a", "ac3", d / f"o.{ending}")
            # Our H.264 encoder makes no B-frames, which would start the transport stream later.
            plain = ["-bf", "0"] if "libx264" in args else []
            ffmpeg("-i", d / "film.mp4", *args, *plain, "-c:a", "ac3", d / f"t.{ending}")
            if "-shortest" not in args:
                same(d / f"o.{ending}", d / f"t.{ending}", ("duration",) if ending == "ts" else ())
            ffmpeg("-i", d / f"o.{ending}", "-f", "null", "-")
            pictures = json.loads(command("ffprobe", "-v", "warning", "-of", "json", "-select_streams", "v",
                                          "-show_packets", d / f"o.{ending}"))["packets"]
            assert len(pictures) in ((25, 26) if "-shortest" in args else (30,)), (ending, args, len(pictures))
            count += 1
    return count


def refusals(d):
    source = d / "in.wav"
    measure.write_wav(source, noise(4800, 2, 5), 48000)
    cases = [
        (["-i", source, "-c:a", "ac3", d / "o.webm"], "webm"),
        (["-i", source, "-c:a", "ac3", d / "o.ogg"], "ogg"),
        (["-i", source, "-dialnorm", "3", d / "o.ac3"], "-dialnorm must be -31 to -1"),
        (["-i", source, "-dialnorm", "-32", d / "o.ac3"], "-dialnorm must be -31 to -1"),
        (["-i", source, "-b:a", "fast", d / "o.ac3"], ""),
        (["-i", d / "none.wav", d / "o.ac3"], "none.wav"),
    ]
    measure.write_wav(d / "seven.wav", noise(4800, 7, 5), 48000, 0x13F)
    cases.append((["-i", d / "seven.wav", d / "o.ac3"], "AC-3"))
    measure.write_wav(d / "empty.wav", [[], []], 48000)
    cases.append((["-i", d / "empty.wav", d / "o.ac3"], ""))
    whole = source.read_bytes()
    (d / "cut.wav").write_bytes(whole[:30])
    cases.append((["-i", d / "cut.wav", d / "o.ac3"], ""))
    for args, reason in cases:
        bmpeg(*args, reject=reason)
    # A file that is already there stays as it is.
    (d / "there.ac3").write_bytes(b"keep")
    done = subprocess.run([measure.binary(), "-i", source, d / "there.ac3"], capture_output=True, timeout=60)
    assert done.returncode == 1 and (d / "there.ac3").read_bytes() == b"keep", done.stderr
    # Samples that are no numbers or far too loud still give a stream that decodes.
    wild = [[math.nan if i % 97 == 0 else math.inf if i % 89 == 0 else 1e30 if i % 83 == 0 else 0.1 for i in range(6000)]]
    measure.write_wav(d / "wild.wav", wild * 2, 48000)
    bmpeg("-i", d / "wild.wav", d / "o.ac3")
    decoded(d / "o.ac3", 2)
    return len(cases) + 2


if __name__ == "__main__":
    measure.run(form_cases, rate_cases, option_cases, picture_cases, refusals, quality_cases)
