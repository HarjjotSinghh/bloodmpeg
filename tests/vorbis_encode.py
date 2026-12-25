"""Check Vorbis encoding against FFmpeg with libvorbis.

Usage: python3 tests/vorbis_encode.py out/bmpeg

FFmpeg decodes every file without a warning. Start, padding and length must be those of FFmpeg's files.
Block sizes are chosen by each encoder, so single packets differ. At the same quality the file must not be
much larger, and the noise not more audible. Never play the fixtures.
"""
import json
import math
import sys

sys.dont_write_bytecode = True
import enc_measure as measure
from enc_measure import bmpeg, command, decoded, ffmpeg, noise, probe


def alike(ours, theirs, skip=()):
    """The same stream values, start and end, and packets without a gap."""
    (a, pa), (b, pb) = probe(ours), probe(theirs)
    for key in a:
        assert key in skip or a[key] == b[key], (ours, key, a[key], b[key])
    assert pa[0][:2] == pb[0][:2], (ours, pa[0], pb[0])
    end = float(pa[0][0])
    for time, lasts, _ in pa:
        assert abs(float(time) - end) < 0.0021, (ours, time, end)
        end = float(time) + float(lasts)
    if ours.suffix in (".ogg", ".oga"):
        # The last packet counts whole there, so the end depends on the size of the last block.
        assert position(ours) == position(theirs), (ours, position(ours), position(theirs))
        return
    last = float(pb[-1][0]) + float(pb[-1][1])
    assert abs(end - last) < 0.0021, (ours, end, last)


def position(path):
    """The samples that an Ogg file says it has."""
    data = path.read_bytes()
    return int.from_bytes(data[data.rindex(b"OggS") + 6:][:8], "little")


def exact(d, path, channels, length):
    """The Ogg file must say that it has `length` samples, and our decoder must find them. FFmpeg drops the 128
    samples before position 0 a second time from Ogg, also from the files of libvorbis."""
    assert position(path) == length, (path, position(path), length)
    bmpeg("-i", path, "-c:a", "pcm_f32le", d / "exact.wav")
    found = len(decoded(d / "exact.wav", channels)[0])
    assert found == length, (path, found, length)
    found = len(decoded(path, channels)[0])
    assert found in (length, length - 128), (path, found, length)


def form_cases(d):
    """Every number of channels, many rates and every container."""
    count = 0
    source = d / "in.wav"
    for rate in (48000, 44100, 32000, 22050, 16000, 8000, 96000):
        for channels in range(1, 7) if rate == 48000 else (1, 2):
            sound = noise(rate // 2 + 77 * channels, channels, channels)
            if channels == 6:
                # Both encoders keep nothing but bass in the channel for it.
                sound[3] = [0.3 * math.sin(2 * math.pi * 60 * i / rate) for i in range(len(sound[3]))]
            measure.write_wav(source, sound, rate, measure.MASKS[channels])
            for ending in ("ogg",) if rate not in (48000, 22050) else ("ogg", "oga", "mkv", "mka", "webm"):
                ours, theirs = d / f"o.{ending}", d / f"t.{ending}"
                codec = [] if ending == "ogg" else ["-c:a", "libvorbis"]
                bmpeg("-i", source, *codec, ours)
                ffmpeg("-i", source, "-c:a", "libvorbis", theirs)
                # libvorbis has no usual bitrate for high rates and says -1.
                alike(ours, theirs, ("bit_rate",) if rate == 96000 else ())
                if ending in ("ogg", "oga"):
                    exact(d, ours, channels, len(sound[0]))
                    a = decoded(d / "exact.wav", channels)
                else:
                    a, b = decoded(ours, channels), decoded(theirs, channels)
                    assert len(a[0]) == len(b[0]), (rate, channels, ending, len(a[0]), len(b[0]))
                # Every channel is where it was.
                for own, back in zip(sound, a):
                    assert measure.snr([own], [back]) > 3, (rate, channels, ending)
                count += 1
    return count


def length_cases(d):
    """Sounds from one sample to a few pages."""
    lengths = [1, 2, 100, 127, 128, 129, 575, 576, 577, 1024, 5000, 48000, 48001, 150000]
    for length in lengths:
        measure.write_wav(d / "in.wav", noise(length, 1, length), 48000)
        bmpeg("-i", d / "in.wav", "-c:a", "vorbis", d / "o.mka")
        found = len(decoded(d / "o.mka", 1)[0])
        assert found == length, (length, found)
        bmpeg("-i", d / "in.wav", "-c:a", "vorbis", d / "o.ogg")
        exact(d, d / "o.ogg", 1, length)
    return len(lengths)


def rate_cases(d):
    """Bitrates and qualities: the size follows, and so does the hint in the header."""
    measure.write_wav(d / "in.wav", measure.music(48000, 2, 4), 48000)
    count = 0
    for kbit in (64, 96, 128, 192, 256, 320):
        bmpeg("-i", d / "in.wav", "-b:a", f"{kbit}k", d / "o.ogg")
        ffmpeg("-i", d / "in.wav", "-c:a", "libvorbis", "-b:a", f"{kbit}k", d / "t.ogg")
        alike(d / "o.ogg", d / "t.ogg")
        took = sum(int(p[2]) for p in probe(d / "o.ogg")[1]) * 8 / 4000
        assert 0.85 * kbit < took < 1.15 * kbit, (kbit, took)
        count += 1
    sizes = []
    for quality in (-0.9, 0, 1, 2.5, 4, 6, 8, 10):
        bmpeg("-i", d / "in.wav", "-q:a", quality, d / "o.ogg")
        ffmpeg("-i", d / "in.wav", "-c:a", "libvorbis", "-q:a", quality, d / "t.ogg")
        alike(d / "o.ogg", d / "t.ogg", ("bit_rate",) if quality == -0.9 else ())
        sizes.append((d / "o.ogg").stat().st_size)
        count += 1
    assert sizes == sorted(sizes), sizes
    return count


def option_cases(d):
    """Tags, cuts, filters and a sound that is long enough for several looks at it."""
    measure.write_wav(d / "in.wav", noise(60000, 2, 9), 48000)
    cases = [["-ss", "0.25"], ["-t", "0.5"], ["-af", "volume=0.5"], ["-ar", "44100"], ["-ac", "1"]]
    for args in cases:
        bmpeg("-i", d / "in.wav", *args, d / "o.ogg")
        ffmpeg("-i", d / "in.wav", *args, "-c:a", "libvorbis", d / "t.ogg")
        alike(d / "o.ogg", d / "t.ogg")
    tags = ["-metadata", "title=Grüße", "-metadata", "track=3", "-metadata", "comment=a=b"]
    bmpeg("-i", d / "in.wav", *tags, d / "o.ogg")
    found = json.loads(command("ffprobe", "-v", "warning", "-of", "json", "-show_streams", d / "o.ogg"))["streams"][0]["tags"]
    assert found["title"] == "Grüße" and found["track"] == "3" and found["comment"] == "a=b", found
    measure.write_wav(d / "in.wav", noise(16000 * 21, 1, 3), 16000)
    bmpeg("-i", d / "in.wav", d / "o.ogg")
    exact(d, d / "o.ogg", 1, 16000 * 21)
    first = (d / "o.ogg").read_bytes()
    bmpeg("-i", d / "in.wav", d / "o.ogg")
    assert (d / "o.ogg").read_bytes() == first, "the same job gave another file"
    return len(cases) + 3


def picture_cases(d):
    """The sound next to a picture."""
    ffmpeg("-f", "lavfi", "-i", "testsrc=s=64x48:r=25:d=1.2", "-f", "lavfi", "-i", "anoisesrc=r=48000:d=1:seed=4:a=0.1",
           "-c:v", "libvpx-vp9", "-pix_fmt", "yuv420p", "-c:a", "libopus", d / "film.mkv")
    for ending in ("webm", "mkv"):
        args = ["-i", d / "film.mkv", "-c:v", "copy", "-c:a", "libvorbis"]
        bmpeg(*args, d / f"o.{ending}")
        ffmpeg(*args, d / f"t.{ending}")
        alike(d / f"o.{ending}", d / f"t.{ending}")
        pictures = json.loads(command("ffprobe", "-v", "warning", "-of", "json", "-select_streams", "v",
                                      "-show_packets", d / f"o.{ending}"))["packets"]
        assert len(pictures) == 30, (ending, len(pictures))
    return 2


def quality_cases(d):
    """At the same size the noise may not be clearly more than with libvorbis, and a quality means a similar size."""
    cases = [(1, 3), (2, 0), (2, 3), (2, 6), (2, 9), (6, 3)]
    return measure.contest(d, "vorbis", "libvorbis", [(channels, ["-q:a", str(q)]) for channels, q in cases], 1.0, (0.7, 1.3))


def refusals(d):
    source = d / "in.wav"
    measure.write_wav(source, noise(4800, 2, 5), 48000)
    cases = [
        (["-i", source, "-c:a", "vorbis", d / "o.m4a"], "vorbis audio does not go into"),
        (["-i", source, "-c:a", "vorbis", d / "o.ts"], "vorbis audio does not go into"),
        (["-i", source, "-c:a", "vorbis", d / "o.mp3"], "vorbis audio does not go into"),
        (["-i", source, "-q:a", "11", d / "o.ogg"], "-q:a must be -1 to 10"),
        (["-i", source, "-q:a", "loud", d / "o.ogg"], "-q:a must be -1 to 10"),
        (["-i", source, "-b:a", "2k", d / "o.ogg"], "a bitrate of 2000 is not possible"),
        (["-i", source, "-metadata", "title", d / "o.ogg"], "KEY=VALUE"),
    ]
    measure.write_wav(d / "empty.wav", [[], []], 48000)
    cases.append((["-i", d / "empty.wav", d / "o.ogg"], ""))
    for args, reason in cases:
        bmpeg(*args, reject=reason)
    # Samples that are no numbers or far too loud still give a stream that decodes.
    wild = [[float("nan") if i % 97 == 0 else float("inf") if i % 89 == 0 else 1e30 if i % 83 == 0 else 0.1 for i in range(6000)]]
    measure.write_wav(d / "wild.wav", wild * 2, 48000)
    bmpeg("-i", d / "wild.wav", d / "o.ogg")
    exact(d, d / "o.ogg", 2, 6000)
    return len(cases) + 1


if __name__ == "__main__":
    measure.run(form_cases, length_cases, rate_cases, option_cases, picture_cases, refusals, quality_cases)
