"""Check Opus audio in WebM: copy from Ogg, encode with VP9, decode to WAV and extract to Ogg.

Usage: python3 tests/webm_audio.py /absolute/path/to/bmpeg

FFmpeg builds the fixtures and acts as the reference decoder, and needs libvpx-vp9 and libopus.
bmpeg runs with an empty PATH, so it cannot call FFmpeg. Every case runs even if an earlier one
fails, and any failure exits with 1. Audio fixtures are quiet numeric sweeps. Never play them.
"""
import array
import json
import math
import os
import struct
import subprocess
import sys
import tempfile
import traceback
import wave
from pathlib import Path

if len(sys.argv) != 2:
    sys.exit("usage: webm_audio.py BMPEG")
binary = Path(sys.argv[1])
if not binary.is_absolute() or not os.access(binary, os.X_OK):
    sys.exit(f"not an absolute path to an executable: {binary}")

RATE = 48000
WIDTH, HEIGHT, FPS, FRAMES = 160, 96, 25, 60  # 2.4 s, so the audio has to cross clusters.
SEEK_PREROLL_NS = 80_000_000
# Name: channels, samples, packet length in ms, application. No length is a whole number of
# packets, "lowdelay" has another pre-skip, and the audio ends after or before the video.
OPUS = {
    "stereo20": (2, 124345, 20, "audio"),
    "mono60": (1, 112345, 60, "audio"),
    "lowdelay10": (2, 60123, 10, "lowdelay"),
}


# Tools

def command(*args):
    result = subprocess.run([str(a) for a in args], stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=120)
    if result.returncode or result.stderr:
        raise RuntimeError(f"{' '.join(map(str, args))}\nexit {result.returncode}: "
                           f"{result.stderr.decode(errors='replace')[-2000:]}")
    return result.stdout


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", "-xerror", *args)


def bmpeg(*args):
    return subprocess.run([str(binary), *map(str, args)], stdin=subprocess.DEVNULL,
                          env={**os.environ, "PATH": "/nonexistent"}, capture_output=True, timeout=180)


def convert(*args):
    target = Path(args[-1])
    assert not target.exists(), f"test bug: {target} already exists"
    result = bmpeg(*args)
    assert result.returncode == 0, (f"bmpeg {' '.join(map(str, args))} exited {result.returncode}: "
                                    f"{result.stderr.decode(errors='replace')[-1000:]}")
    assert target.is_file() and target.stat().st_size, f"bmpeg wrote no {target}"


def pcm16(data):
    samples = array.array("h", data)
    if sys.byteorder == "big":
        samples.byteswap()
    return samples


def decoded(path):
    """48 kHz samples as libopus in FFmpeg returns them, after pre-skip and end padding."""
    return pcm16(ffmpeg("-c:a", "libopus", "-i", path, "-map", "0:a:0", "-f", "s16le",
                        "-c:a", "pcm_s16le", "-"))


def pixels(path):
    return ffmpeg("-i", path, "-map", "0:v:0", "-fps_mode", "passthrough",
                  "-pix_fmt", "yuv420p", "-f", "rawvideo", "-")


def inspect(path):
    """Streams by type, each with its packets, and the duration of the file."""
    info = json.loads(command(
        "ffprobe", "-v", "error", "-show_data_hash", "sha256", "-of", "json", "-show_entries",
        "format=duration:stream=index,codec_type,codec_name,sample_rate,channels,width,height:"
        "packet=stream_index,pts_time,flags,data_hash", path))
    streams = {}
    for stream in info["streams"]:
        assert stream["codec_type"] not in streams, f"{path}: repeated {stream['codec_type']} stream"
        stream["packets"] = [p for p in info["packets"] if p["stream_index"] == stream["index"]]
        streams[stream["codec_type"]] = stream
    return streams, float(info["format"].get("duration", 0))


def hashes(stream):
    return [p["data_hash"] for p in stream["packets"]]


def read_wav(path, channels):
    with wave.open(str(path), "rb") as source:
        assert source.getparams()[:3] == (channels, 2, RATE), f"{path}: {source.getparams()}"
        samples = pcm16(source.readframes(source.getnframes()))
        assert len(samples) == source.getnframes() * channels, f"{path}: truncated data"
    return samples


# Container fields that FFmpeg does not report exactly

def elements(data, at, end):
    while at < end:
        length = 9 - data[at].bit_length()
        ident = int.from_bytes(data[at:at + length], "big")
        at += length
        length = 9 - data[at].bit_length()
        size = int.from_bytes(data[at:at + length], "big") & ((1 << 7 * length) - 1)
        at += length
        assert at + size <= end, f"element {ident:X} at byte {at} has a bad or unknown size"
        yield ident, at, at + size
        at += size


def read_webm(path):
    """Track fields by codec, and (track, time in ms, discard padding in ns) for each block."""
    data = Path(path).read_bytes()
    tracks, blocks = {}, []

    def add_block(start, base, padding):
        assert data[start] & 0x80, "track number above 127"
        blocks.append((data[start] & 0x7F, base + struct.unpack_from(">h", data, start + 1)[0], padding))

    top = {ident: (a, b) for ident, a, b in elements(data, 0, len(data))}
    header = {i: data[a:b] for i, a, b in elements(data, *top[0x1A45DFA3])}
    assert header.get(0x4282) == b"webm", f"{path}: DocType {header.get(0x4282)}"
    for ident, start, end in elements(data, *top[0x18538067]):
        if ident == 0x1654AE6B:
            for _, a, b in elements(data, start, end):
                fields = {i: data[x:y] for i, x, y in elements(data, a, b)}
                codec = fields[0x86].rstrip(b"\0").decode("ascii")
                tracks[codec] = {
                    "number": int.from_bytes(fields[0xD7], "big"),
                    "delay": int.from_bytes(fields.get(0x56AA, b""), "big"),
                    "preroll": int.from_bytes(fields.get(0x56BB, b""), "big"),
                    "private": fields.get(0x63A2, b""),
                }
        elif ident == 0x1F43B675:
            base = None
            for child, a, b in elements(data, start, end):
                if child == 0xE7:
                    base = int.from_bytes(data[a:b], "big")
                elif child == 0xA3:
                    add_block(a, base, 0)
                elif child == 0xA0:
                    group = {i: (x, y) for i, x, y in elements(data, a, b)}
                    x, y = group.get(0x75A2, (0, 0))
                    add_block(group[0xA1][0], base, int.from_bytes(data[x:y], "big", signed=True))
    return tracks, blocks


def opus_head(data):
    """Channels and pre-skip."""
    assert data[:8] == b"OpusHead", f"bad Opus header {data[:19]}"
    return data[9], struct.unpack_from("<H", data, 10)[0]


def read_ogg(path):
    """Channels, pre-skip and the last granule position."""
    data = Path(path).read_bytes()
    channels, skip = opus_head(data[data.index(b"OpusHead"):])
    return channels, skip, struct.unpack_from("<q", data, data.rindex(b"OggS") + 6)[0]


# Checks

def rms(a, b):
    assert len(a) == len(b), f"{len(a)} and {len(b)} samples"
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)) / len(a))


def aligned(actual, expected, channels, label):
    """A wrong pre-skip shifts the sound. The unshifted sound has to match best."""
    size = min(len(actual), len(expected))
    edge = 960 * channels
    middle = expected[edge:size - edge]
    own = rms(actual[edge:size - edge], middle)
    for lag in (-312, -120, -24, -6, 6, 24, 120, 312):
        shift = lag * channels
        other = rms(actual[edge + shift:size - edge + shift], middle)
        assert own < other, f"{label}: matches better {lag} samples away ({other:.1f} < {own:.1f})"


def check_webm(path, channels, samples, packet, skip=None):
    """Check a WebM file with VP9 and Opus. `samples` is the audible length in each channel."""
    streams, duration = inspect(path)
    assert set(streams) == {"video", "audio"}, f"{path}: streams {sorted(streams)}"
    video, audio = streams["video"], streams["audio"]
    assert (video["codec_name"], video["width"], video["height"]) == ("vp9", WIDTH, HEIGHT), video
    assert (audio["codec_name"], int(audio["sample_rate"]), audio["channels"]) == ("opus", RATE, channels)
    assert len(video["packets"]) == FRAMES, f"{path}: {len(video['packets'])} video packets"

    tracks, blocks = read_webm(path)
    track = tracks["A_OPUS"]
    head_channels, head_skip = opus_head(track["private"])
    assert head_channels == channels, f"{path}: header has {head_channels} channels"
    assert skip is None or head_skip == skip, f"{path}: pre-skip {head_skip}, expected {skip}"
    skip = head_skip
    assert skip > 0, f"{path}: no pre-skip"
    assert abs(track["delay"] - skip * 1e9 / RATE) <= 1, f"{path}: CodecDelay {track['delay']} for {skip}"
    assert track["preroll"] == SEEK_PREROLL_NS, f"{path}: SeekPreRoll {track['preroll']}"

    count = len(audio["packets"])
    padding = count * packet - skip - samples
    assert 0 <= padding < packet, f"{path}: {count} packets for {samples} samples"
    discard = [b[2] for b in blocks if b[0] == track["number"]]
    assert not any(discard[:-1]), f"{path}: padding before the last packet"
    assert abs(discard[-1] - padding * 1e9 / RATE) < 0.5e9 / RATE + 1, (
        f"{path}: DiscardPadding {discard[-1]} ns, expected {padding} samples")

    # Players need both streams close together in the file.
    latest = 0
    for _, time, _ in blocks:
        assert latest - time <= 1000, f"{path}: a block at {time} ms follows one at {latest} ms"
        latest = max(latest, time)

    # Times are whole milliseconds. FFmpeg takes CodecDelay off the audio times, so the first
    # audible sample and the first picture have to start together.
    zero = float(video["packets"][0]["pts_time"])
    assert -0.001 <= zero <= 0.02, f"{path}: video starts at {zero}"
    for i, p in enumerate(video["packets"]):
        time = float(p["pts_time"]) - zero
        assert abs(time - i / FPS) < 0.0015, f"{path}: frame {i} at {time}"
    for i, p in enumerate(audio["packets"]):
        time, expected = float(p["pts_time"]) - zero, (i * packet - skip) / RATE
        assert abs(time - expected) < 0.0021, f"{path}: audio packet {i} at {time}, expected {expected}"
    expected = max(FRAMES / FPS, samples / RATE)
    assert abs(duration - expected) < 0.07, f"{path}: duration {duration}, expected {expected}"

    sound = decoded(path)
    assert len(sound) == samples * channels, f"{path}: {len(sound) / channels} samples, expected {samples}"
    return streams, sound, skip


def sweep(path, channels, count, rate):
    """Sweeps with a changing level, different in each channel, so that any shift is visible."""
    data = array.array("h")
    for i in range(count):
        t = i / rate
        fade = min(1.0, i / 480, (count - 1 - i) / 480)
        level = 6000 * fade * (0.7 + 0.3 * math.sin(2 * math.pi * 3 * t))
        for c in range(channels):
            data.append(round(level * math.sin(2 * math.pi * ((300 + 170 * c) * t + 400 * t * t))))
    if sys.byteorder == "big":
        data.byteswap()
    with wave.open(path, "wb") as out:
        out.setparams((channels, 2, rate, 0, "NONE", ""))
        out.writeframes(data.tobytes())


def fixtures():
    ffmpeg("-f", "lavfi", "-i", f"testsrc=size={WIDTH}x{HEIGHT}:rate={FPS}", "-frames:v", FRAMES,
           "-pix_fmt", "yuv420p", "video.y4m")
    ffmpeg("-i", "video.y4m", "-c:v", "libvpx-vp9", "-crf", "30", "-b:v", "0", "-g", "12",
           "-threads", "1", "video.ivf")
    for name, (channels, samples, ms, application) in OPUS.items():
        sweep(f"{name}.wav", channels, samples, RATE)
        ffmpeg("-i", f"{name}.wav", "-c:a", "libopus", "-b:a", "96k", "-frame_duration", ms,
               "-application", application, f"{name}.opus")
        _, skip, end = read_ogg(f"{name}.opus")
        assert end - skip == samples, f"test bug: {name}.opus holds {end - skip} samples"
        ffmpeg("-i", "video.ivf", "-i", f"{name}.opus", "-map", "0:v", "-map", "1:a", "-c", "copy",
               f"ffmpeg-{name}.webm")
    assert read_ogg("stereo20.opus")[1] != read_ogg("lowdelay10.opus")[1], "test bug: equal pre-skips"


# Cases

def check_export(source, name, prefix):
    """Decode to WAV and copy to Ogg, against FFmpeg's reading of the original Ogg file."""
    channels, samples, _, _ = OPUS[name]
    original = f"{name}.opus"
    expected = decoded(original)
    convert("-i", source, "-vn", f"{prefix}.wav")
    wav = read_wav(f"{prefix}.wav", channels)
    assert len(wav) == samples * channels, f"{prefix}.wav: {len(wav) / channels} samples, not {samples}"
    difference = rms(wav, expected)
    assert difference < 2, f"{prefix}.wav: differs from FFmpeg by {difference:.2f}"

    convert("-i", source, "-c:a", "copy", f"{prefix}.opus")
    streams, _ = inspect(f"{prefix}.opus")
    assert set(streams) == {"audio"}, f"{prefix}.opus: streams {sorted(streams)}"
    assert hashes(streams["audio"]) == hashes(inspect(original)[0]["audio"]), "audio packets changed"
    # Equal fields mean the same pre-skip and the same padding after the last sample.
    assert read_ogg(f"{prefix}.opus") == read_ogg(original), (read_ogg(f"{prefix}.opus"), read_ogg(original))
    assert decoded(f"{prefix}.opus") == expected, f"{prefix}.opus: decoded samples changed"
    return difference


def copy_case(name):
    channels, samples, ms, _ = OPUS[name]
    target = f"copy-{name}.webm"
    convert("-i", "video.ivf", "-i", f"{name}.opus", "-c", "copy", target)
    streams, sound, skip = check_webm(target, channels, samples, ms * RATE // 1000,
                                      read_ogg(f"{name}.opus")[1])
    old = inspect("video.ivf")[0]["video"]
    assert hashes(streams["video"]) == hashes(old), "video packets changed"
    assert (["K" in p["flags"] for p in streams["video"]["packets"]]
            == ["K" in p["flags"] for p in old["packets"]]), "key flags changed"
    assert hashes(streams["audio"]) == hashes(inspect(f"{name}.opus")[0]["audio"]), "audio packets changed"
    assert sound == decoded(f"{name}.opus"), "decoded samples changed"
    assert pixels(target) == pixels("video.ivf"), "decoded pictures changed"
    difference = check_export(target, name, f"back-{name}")
    return f"pre-skip {skip}, packets unchanged, WAV differs by {difference:.2f}"


def foreign_case(name):
    return f"WAV differs by {check_export(f'ffmpeg-{name}.webm', name, f'foreign-{name}'):.2f}"


def encode_case(channels, rate, count):
    name = f"encode-{channels}-{rate}"
    source, target = f"{name}.wav", f"{name}.webm"
    sweep(source, channels, count, rate)
    convert("-i", "video.y4m", "-i", source, "-c:v", "vp9", "-c:a", "opus", target)

    original = pcm16(ffmpeg("-i", source, "-ar", RATE, "-f", "s16le", "-c:a", "pcm_s16le", "-"))
    sound = decoded(target)
    samples = len(sound) // channels
    # Resamplers may round the length differently. Without one it has to be exact.
    slack = 0 if rate == RATE else 2
    assert abs(samples - count * RATE / rate) <= slack, f"{samples} samples from {count} at {rate} Hz"
    _, _, skip = check_webm(target, channels, samples, 960)
    aligned(sound, original, channels, target)

    # The same codec in FFmpeg sets the acceptable loss.
    reference = f"{name}-reference.opus"
    ffmpeg("-i", source, "-ar", RATE, "-c:a", "libopus", "-b:a", 32000 + 32000 * channels, reference)
    size = min(len(sound), len(original))
    loss = rms(sound[:size], original[:size])
    theirs = decoded(reference)
    size = min(len(theirs), len(original))
    limit = rms(theirs[:size], original[:size]) * 1.25 + (20 if rate == RATE else 60)
    assert loss < limit, f"{target}: audio error {loss:.1f}, limit {limit:.1f}"

    before, after = pixels("video.y4m"), pixels(target)
    assert len(before) == len(after) == WIDTH * HEIGHT * 3 // 2 * FRAMES, f"{len(after)} picture bytes"
    size = WIDTH * HEIGHT * 3 // 2
    worst = math.inf
    for i in range(FRAMES):
        a, b = before[i * size:(i + 1) * size], after[i * size:(i + 1) * size]
        mse = sum((x - y) ** 2 for x, y in zip(a, b)) / size
        worst = min(worst, 10 * math.log10(255 ** 2 / mse) if mse else math.inf)
    assert worst >= 25, f"{target}: worst picture is {worst:.1f} dB"

    convert("-i", target, "-vn", f"{name}-back.wav")
    difference = rms(read_wav(f"{name}-back.wav", channels), sound)
    assert difference < 2, f"{name}-back.wav: differs from FFmpeg by {difference:.2f}"
    return f"pre-skip {skip}, audio error {loss:.1f} (limit {limit:.1f}), worst picture {worst:.1f} dB"


def embedded_case(ext):
    """Transcode the same embedded AAC track directly and via WAV."""
    source = f"embedded.{ext}"
    target = f"from-{ext}.webm"
    reference = f"from-{ext}.wav"
    convert("-i", "video.y4m", "-i", "stereo20.wav", "-c:a", "aac", source)
    convert("-i", source, "-vn", reference)
    convert("-i", source, "-c:v", "vp9", "-c:a", "opus", target)
    original = read_wav(reference, 2)
    sound = decoded(target)
    assert len(sound) == len(original), f"{ext}: audio length changed"
    aligned(sound, original, 2, target)
    check_webm(target, 2, len(sound) // 2, 960)
    return f"{len(sound) // 2} frames at 48 kHz"


def film_case(codec):
    """The sound of an MKV with H.264 pictures, for each codec that FFmpeg puts there."""
    source, target, reference = f"film-{codec}.mkv", f"film-{codec}.webm", f"film-{codec}.wav"
    ffmpeg("-i", "video.y4m", "-i", "stereo20.wav", "-c:v", "libx264", "-c:a", codec, source)
    convert("-i", source, "-vn", reference)
    convert("-i", source, "-c:v", "vp9", "-c:a", "opus", target)
    original = read_wav(reference, 2)
    sound = decoded(target)
    assert abs(len(sound) - len(original)) <= 2, f"{codec}: audio length changed"
    aligned(sound, original, 2, target)
    return f"{len(sound) // 2} frames at 48 kHz"


def reject_case(label, args, target):
    assert not Path(target).exists(), f"test bug: {target} already exists"
    result = bmpeg(*args, target)
    assert result.returncode == 1, f"{label}: exit {result.returncode}, {result.stderr[-500:]}"
    assert b"bmpeg:" in result.stderr, f"{label}: no error message, {result.stderr[-500:]}"
    assert not Path(target).exists(), f"{label}: left an output file"
    return result.stderr.decode(errors="replace").strip().splitlines()[-1]


def keep_output_case():
    Path("existing.webm").write_bytes(b"keep")
    result = bmpeg("-i", "video.ivf", "-i", "stereo20.opus", "-c", "copy", "existing.webm")
    assert result.returncode == 1, f"exit {result.returncode}"
    assert Path("existing.webm").read_bytes() == b"keep", "existing output changed"
    return "file unchanged"


def rejects():
    opus = Path("stereo20.opus").read_bytes()
    Path("truncated.opus").write_bytes(opus[:-1])
    Path("corrupt.opus").write_bytes(opus[:-1] + bytes([opus[-1] ^ 1]))  # The page checksum fails.
    Path("truncated.webm").write_bytes(Path("ffmpeg-stereo20.webm").read_bytes()[:-1])
    ffmpeg("-i", "video.ivf", "-c", "copy", "silent.webm")
    ffmpeg("-i", "stereo20.wav", "-c:a", "aac", "audio.m4a")
    ffmpeg("-i", "video.ivf", "-i", "stereo20.wav", "-c:v", "copy", "-c:a", "vorbis",
           "-strict", "-2", "vorbis.webm")
    copy = ("-i", "video.ivf", "-c", "copy")
    encode = ("-i", "video.y4m", "-i", "stereo20.wav", "-c:v", "vp9")
    return [
        ("truncated Ogg input", (*copy, "-i", "truncated.opus"), "bad.webm"),
        ("damaged Ogg input", (*copy, "-i", "corrupt.opus"), "bad.webm"),
        ("copying PCM into WebM", (*copy, "-i", "stereo20.wav"), "bad.webm"),
        ("copying AAC into WebM", (*copy, "-i", "audio.m4a"), "bad.webm"),
        ("filtering copied audio", (*copy, "-i", "stereo20.opus", "-af", "volume=0.5"), "bad.webm"),
        ("AAC encoding into WebM", (*encode, "-c:a", "aac"), "bad.webm"),
        ("audio in IVF", (*encode, "-c:a", "opus"), "bad.ivf"),
        ("WAV from a WebM without audio", ("-i", "silent.webm", "-vn"), "bad.wav"),
        ("Opus from a WebM without audio", ("-i", "silent.webm", "-c:a", "copy"), "bad.opus"),
        ("Opus copy from Vorbis", ("-i", "vorbis.webm", "-c:a", "copy"), "bad.opus"),
        ("WAV from a truncated WebM", ("-i", "truncated.webm", "-vn"), "bad.wav"),
        ("Opus from a truncated WebM", ("-i", "truncated.webm", "-c:a", "copy"), "bad.opus"),
    ]


def main():
    fixtures()
    cases = []
    for name in OPUS:
        cases.append((f"copy {name} into WebM and back", copy_case, (name,)))
        cases.append((f"read {name} from FFmpeg's WebM", foreign_case, (name,)))
    for channels, rate, count in ((2, 48000, 112345), (1, 48000, 124345), (2, 44100, 100001)):
        cases.append((f"encode {channels} channels at {rate} Hz with VP9", encode_case, (channels, rate, count)))
    cases += [(f"transcode embedded AAC from {ext}", embedded_case, (ext,)) for ext in ("mp4", "mkv")]
    cases += [(f"transcode {codec} from MKV with H.264", film_case, (codec,))
              for codec in ("aac", "libopus", "flac", "libmp3lame", "ac3")]
    cases += [(f"reject {case[0]}", reject_case, case) for case in rejects()]
    cases.append(("keep an existing output", keep_output_case, ()))
    failures = 0
    for name, case, args in cases:
        try:
            print(f"PASS {name}: {case(*args)}", flush=True)
        except AssertionError as problem:
            failures += 1
            print(f"FAIL {name}: {problem}", flush=True)
        except Exception:
            failures += 1
            print(f"FAIL {name}:\n{traceback.format_exc()}", flush=True)
        for leftover in Path().glob("bad.*"):  # One wrongly accepted case must not affect the next.
            leftover.unlink()
    print(f"{len(cases) - failures} of {len(cases)} cases passed")
    return int(failures > 0)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        os.chdir(directory)
        try:
            status = main()
        finally:
            os.chdir("/")
    sys.exit(status)
