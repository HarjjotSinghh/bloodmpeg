"""Check MP2 encoding, and MP1 and MP2 files as inputs, against FFmpeg.

Usage: python3 tests/mp2.py out/bmpeg

FFmpeg decodes every file without a warning. Packets, times, lengths and stream values must be those of
FFmpeg's own encoder, and the sound must be at least as good at the same bitrate. Files that FFmpeg made
must decode to the samples that FFmpeg gives. Never play the fixtures.
"""
import json
import sys

sys.dont_write_bytecode = True
import enc_measure as measure
from enc_measure import bmpeg, command, decoded, ffmpeg, noise, probe, same


def form_cases(d):
    """Every rate, one and two channels, and every container."""
    count = 0
    source = d / "in.wav"
    for rate in (48000, 44100, 32000, 24000, 22050, 16000):
        for channels in (1, 2):
            measure.write_wav(source, noise(rate // 2 + 77 * channels, channels, channels), rate)
            for ending in ("mp2",) if rate not in (48000, 22050) else ("mp2", "m2a", "mpa", "mp4", "mkv", "mka", "ts"):
                ours, theirs = d / f"o.{ending}", d / f"t.{ending}"
                codec = [] if ending in ("mp2", "m2a", "mpa") else ["-c:a", "mp2"]
                bmpeg("-i", source, *codec, ours)
                ffmpeg("-i", source, *codec, theirs)
                same(ours, theirs)
                a, b = decoded(ours, channels), decoded(theirs, channels)
                assert len(a[0]) == len(b[0]), (rate, channels, ending, len(a[0]), len(b[0]))
                count += 1
    # A MOV file names all MPEG sound `.mp3`, which FFmpeg reads as that codec. It plays the same.
    bmpeg("-i", source, "-c:a", "mp2", d / "o.mov")
    ffmpeg("-i", source, "-c:a", "mp2", d / "t.mov")
    same(d / "o.mov", d / "t.mov", ("codec_name", "codec_tag_string"))
    return count + 1


def rate_cases(d):
    """Every bitrate that the format has."""
    count = 0
    for rate, channels, rates in (
            (48000, 1, (32, 48, 56, 64, 80, 96, 112, 128, 160, 192)), (48000, 2, (64, 96, 112, 128, 160, 192, 224, 256, 320, 384)),
            (44100, 2, (64, 96, 112, 128, 192, 384)), (24000, 1, (8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)),
            (22050, 2, (16, 32, 64, 160))):
        measure.write_wav(d / "in.wav", noise(rate // 2, channels, 5), rate)
        for kbit in rates:
            bmpeg("-i", d / "in.wav", "-b:a", f"{kbit}k", d / "o.mp2")
            ffmpeg("-i", d / "in.wav", "-b:a", f"{kbit}k", d / "t.mp2")
            same(d / "o.mp2", d / "t.mp2")
            count += 1
    return count


def option_cases(d):
    """Resampling, cuts and filters."""
    measure.write_wav(d / "in.wav", noise(60000, 2, 9), 48000)
    cases = [["-ss", "0.25"], ["-t", "0.5"], ["-af", "volume=0.5"], ["-ar", "44100"], ["-ar", "24000"], ["-ac", "1"]]
    for args in cases:
        bmpeg("-i", d / "in.wav", *args, "-c:a", "mp2", d / "o.mka")
        ffmpeg("-i", d / "in.wav", *args, "-c:a", "mp2", d / "t.mka")
        same(d / "o.mka", d / "t.mka")
    for rate, near in ((96000, "48000"), (8000, "16000")):
        measure.write_wav(d / "in.wav", noise(rate, 1, 9), rate)
        bmpeg("-i", d / "in.wav", d / "o.mp2")
        assert probe(d / "o.mp2")[0]["sample_rate"] == near
    return len(cases) + 2


def picture_cases(d):
    """The sound next to a picture."""
    ffmpeg("-f", "lavfi", "-i", "testsrc=s=64x48:r=25:d=1.2", "-f", "lavfi", "-i", "anoisesrc=r=48000:d=1:seed=4:a=0.1",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-bf", "0", "-c:a", "aac", d / "film.mp4")
    count = 0
    for ending in ("mp4", "mkv", "ts"):
        args = ["-i", d / "film.mp4", "-c:v", "copy", "-c:a", "mp2"]
        bmpeg(*args, d / f"o.{ending}")
        ffmpeg(*args, d / f"t.{ending}")
        same(d / f"o.{ending}", d / f"t.{ending}", ("duration",) if ending == "ts" else ())
        pictures = json.loads(command("ffprobe", "-v", "warning", "-of", "json", "-select_streams", "v",
                                      "-show_packets", d / f"o.{ending}"))["packets"]
        assert len(pictures) == 30, (ending, len(pictures))
        count += 1
    return count


def input_cases(d):
    """Files that FFmpeg made, decoded here."""
    count = 0
    for rate, channels, kbit in ((48000, 2, 384), (48000, 2, 64), (44100, 2, 192), (44100, 1, 56), (32000, 1, 192), (24000, 2, 160), (22050, 1, 8), (16000, 2, 64)):
        measure.write_wav(d / "in.wav", measure.music(rate, channels, 0.6), rate)
        ffmpeg("-i", d / "in.wav", "-b:a", f"{kbit}k", d / "in.mp2")
        # The decoder that FFmpeg takes by itself counts in whole numbers, which is less exact.
        theirs = measure.floats(ffmpeg("-c:a", "mp2float", "-i", d / "in.mp2", "-f", "f32le", "-c:a", "pcm_f32le", "-"), channels)
        bmpeg("-i", d / "in.mp2", "-c:a", "pcm_f32le", d / "o.wav")
        ours = decoded(d / "o.wav", channels)
        assert len(ours[0]) == len(theirs[0]) and probe(d / "o.wav")[0]["sample_rate"] == str(rate), (rate, len(ours[0]), len(theirs[0]))
        ratio = measure.snr(theirs, ours)
        assert ratio > 100, (rate, channels, kbit, ratio)
        for name in ("o.wav", "o.flac", "o.m4a"):
            bmpeg("-i", d / "in.mp2", d / name)
            decoded(d / name, channels)
        count += 1
    return count


def quality_cases(d):
    """At the same bitrate the sound must not be worse than FFmpeg's."""
    cases = [(1, 64), (1, 128), (2, 128), (2, 192), (2, 256), (2, 384)]
    return measure.contest(d, "mp2", "mp2", [(channels, ["-b:a", f"{kbit}k"]) for channels, kbit in cases])


def refusals(d):
    source = d / "in.wav"
    measure.write_wav(source, noise(4800, 2, 5), 48000)
    cases = [
        (["-i", source, "-b:a", "100k", d / "o.mp2"], "MP2 at 48000 Hz has no bitrate of 100000 bit/s"),
        (["-i", source, "-c:a", "mp2", d / "o.m4a"], "mp2 audio does not go into"),
        (["-i", source, "-c:a", "mp2", d / "o.webm"], "mp2 audio does not go into"),
        (["-i", source, "-c:a", "mp2", d / "o.ogg"], "mp2 audio does not go into"),
        (["-i", source, "-ar", "11025", d / "o.mp2"], "sample rate of 11025 Hz"),
        (["-i", source, "-q:a", "2", d / "o.mp2"], ""),
    ]
    measure.write_wav(d / "six.wav", noise(4800, 6, 5), 48000, 0x3F)
    cases.append((["-i", d / "six.wav", d / "o.mp2"], ""))
    measure.write_wav(d / "empty.wav", [[], []], 48000)
    cases.append((["-i", d / "empty.wav", d / "o.mp2"], ""))
    (d / "none.mp2").write_bytes(bytes(5000))
    cases.append((["-i", d / "none.mp2", d / "o.wav"], "MP2"))
    (d / "short.mp2").write_bytes(b"\xff\xfd")
    cases.append((["-i", d / "short.mp2", d / "o.wav"], "MP2"))
    for args, reason in cases:
        bmpeg(*args, reject=reason)
    # Damage inside the file costs some sound, never the program.
    ffmpeg("-i", source, d / "in.mp2")
    whole = (d / "in.mp2").read_bytes()
    for at in range(0, 2300, 97):
        (d / "bad.mp2").write_bytes(whole[:at] + bytes([whole[at] ^ 0x5A]) + whole[at + 1:-at - 1])
        done = measure.attempt("-i", d / "bad.mp2", d / "o.wav")
        assert done.returncode in (0, 1) and b"panic" not in done.stderr, (at, done.returncode, done.stderr)
    return len(cases) + 24


if __name__ == "__main__":
    measure.run(form_cases, rate_cases, option_cases, picture_cases, input_cases, refusals, quality_cases)
