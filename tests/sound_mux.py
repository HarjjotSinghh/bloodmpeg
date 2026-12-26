"""Compare re-encoded sound and packet times with FFmpeg. Usage: sound_mux.py /absolute/path/to/bmpeg."""
import array
import json
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path

INPUTS = {
    "mkv": "pcm_s16le pcm_s24le libvorbis libopus libmp3lame mp2 flac alac ac3 eac3 aac",
    "mp4": "mp2 libmp3lame libopus flac alac ac3 eac3 aac",
    "mov": "mp2 pcm_s24le alac libmp3lame ac3",
    "ts": "libmp3lame mp2 ac3 eac3 aac",
    "webm": "libopus libvorbis",
}
OUTPUTS = {
    "mp4": "libmp3lame flac alac libopus pcm_s16le pcm_s24le ac3 mp2 libvorbis",
    "mov": "libmp3lame alac pcm_s16le pcm_s24le ac3 mp2 libvorbis",
    "mkv": "libmp3lame flac alac libopus pcm_s16le pcm_s24le ac3 mp2 libvorbis",
    "webm": "libopus libvorbis",
    "ts": "libmp3lame mp2 ac3",
}
MONO = "sine=sample_rate=44100:d=0.5"
TONE = "aevalsrc=0.22*sin(2*PI*410*t)|0.18*sin(2*PI*586*t):s=48000:d=0.96"
LOSSLESS = {"alac", "flac", "pcm_s16le", "pcm_s24le"}


def run(*args, clean=False):
    result = subprocess.run(args, capture_output=True, timeout=45)
    # Headerless AC-3 and ADTS have no duration field. ffprobe estimates it for both programs.
    warnings = [line for line in result.stderr.splitlines() if not (
        str(args[-1]).endswith((".aac", ".ac3")) and b"Estimating duration from bitrate" in line)]
    assert result.returncode == 0 and not (clean and warnings), (args, result.returncode, result.stderr[-500:])
    return result.stdout


def ff(*args):
    return run("ffmpeg", "-nostdin", "-y", "-v", "error", "-xerror", *args)


def bm(*args, refuse=False):
    result = subprocess.run([BIN, *args], capture_output=True, env={**os.environ, "PATH": "/nonexistent"}, timeout=45)
    assert result.returncode == int(refuse), (args, result.returncode, result.stderr[-500:])
    if refuse:
        assert b"bmpeg:" in result.stderr


def fixture(ext, codec, video="libx264", sound=TONE):
    prefix = "mono-" if sound == MONO else "surround-" if sound != TONE else ""
    file = prefix + f"{codec}-{video}.{ext}"
    if not Path(file).exists():
        picture = ["-c:v", video, "-pix_fmt", "yuv420p"]
        if video == "libvpx-vp9":
            picture += ["-deadline", "realtime"]
        else:
            picture += ["-g", "12", "-bf", "2", "-preset", "ultrafast"]
            if video == "libx265":
                picture += ["-x265-params", "pools=1:log-level=error"]
        ff("-f", "lavfi", "-i", "testsrc2=s=96x64:r=25:d=1.2", "-f", "lavfi", "-i", sound,
           *picture, "-c:a", codec, "-metadata:s:a", "language=deu", file)
    return file


def inspect_media(path):
    data = json.loads(run("ffprobe", "-v", "warning", "-of", "json", "-show_streams", "-show_packets",
                          "-show_data_hash", "md5", path, clean=True))
    return data


def probe(path):
    data = inspect_media(path)
    tracks = data["streams"]
    audio = next(s for s in tracks if s["codec_type"] == "audio")
    picture = [(p["data_hash"], p.get("pts_time"), p.get("dts_time")) for p in data["packets"] if p["codec_type"] == "video"]
    return tuple(audio.get(k) for k in ("codec_name", "sample_rate", "channels", "channel_layout")), picture


def samples(file):
    return array.array("i", ff("-i", file, "-map", "0:a:0", "-f", "s32le", "-"))


def db(x):
    return 10 * math.log10(sum(v*v for v in x) / len(x))


def compare(file, out, args, exact=False):
    a, b = "ours." + out, "reference." + out
    ff("-i", file, *args, b)
    bm("-y", "-i", file, *args, a)
    (ours, video), (ref, expected) = probe(a), probe(b)
    assert ours == ref, (ours, ref)
    if "copy" in args:
        assert len(video) == len(expected) > 0, (len(video), len(expected))
        for i, (p, q) in enumerate(zip(video, expected)):
            assert p == q, (i, p, q)
    else:
        assert bool(video) == bool(expected)
    x, y = samples(a), samples(b)
    if exact:
        assert x == y, (len(x), len(y), next((i for i, v in enumerate(x) if i < len(y) and v != y[i]), None))
    else:
        frame = {"ac3": 1536, "mp3": 1152, "mp2": 1152, "opus": 960}.get(ours[0], 1024)
        assert abs(len(x) - len(y)) <= frame * ours[2], (len(x), len(y))
        assert abs(db(x) - db(y)) < 0.2, (db(x), db(y))


def cases():
    for ext, codecs in INPUTS.items():
        for codec in codecs.split():
            web = ext == "webm"
            file = fixture(ext, codec, "libvpx-vp9" if web else "libx264")
            yield file, "mp4", ["-c:v", "libx264" if web else "copy", "-c:a", "aac"], False
            audio = "pcm_s24le" if codec in ("pcm_s24le", "flac", "alac") else "pcm_s16le"
            yield file, "wav", ["-vn", "-c:a", audio], codec in LOSSLESS
    for ext, codec, video, out in (("mkv", "ac3", "copy", "mkv"), ("mp4", "alac", "copy", "ts"),
                                   ("mkv", "flac", "libx264", "mov"), ("ts", "mp2", "libx265", "mkv"),
                                   ("mkv", "pcm_s16le", "libx265", "mp4"), ("mov", "pcm_s24le", "libx264", "ts")):
        yield fixture(ext, codec), out, ["-c:v", video, "-c:a", "aac"], False
    yield fixture("mkv", "flac"), "ts", ["-c:v", "copy", "-c:a", "aac"], False
    for codec in ("aac", "libmp3lame"):
        yield fixture("mp4", "alac"), "ts", ["-vn", "-c:a", codec], False
    for ext in ("mkv", "mp4", "ts"):
        yield fixture(ext, "ac3", "libx265"), "mp4", ["-c:v", "copy", "-c:a", "aac"], False
    for ext, codecs in OUTPUTS.items():
        for encoder in codecs.split():
            web = ext == "webm"
            file = fixture("webm", "libopus", "libvpx-vp9") if web else fixture("mov", "pcm_s24le")
            if encoder == "libvorbis" and ext in ("mp4", "mov"):
                file = fixture("mov", "pcm_s16le", sound=MONO)
            args = ["-c:v", "copy", "-c:a", encoder]
            yield file, ext, args, encoder in LOSSLESS
    for ext in ("mp4", "mov"):
        yield fixture(ext, "libvorbis", sound=MONO), "wav", ["-vn"], False
    for ext in ("mp4", "mov", "ts"):
        yield fixture("mov", "pcm_s24le"), ext, ["-c:v", "copy"], False
    yield fixture("webm", "libvorbis", "libvpx-vp9"), "webm", ["-c:v", "copy"], False
    for v, a, fmt in (("libx264", "flac", "mp4"), ("libx265", "libopus", "mkv"),
                      ("libx264", "alac", "mov"), ("libx264", "libmp3lame", "ts")):
        yield fixture("mkv", "pcm_s24le"), fmt, ["-c:v", v, "-c:a", a], a in LOSSLESS
    for codec in ("mp2", "ac3", "eac3", "libmp3lame", "aac"):
        file = f"audio-{codec}.ts"
        ff("-f", "lavfi", "-i", TONE, "-c:a", codec, file)
        for out in ("wav", "mp3", "m4a", "aac", "flac", "opus", "ogg", "ac3"):
            yield file, out, [], False
    file = fixture("mkv", "eac3", sound="aevalsrc=0.1*sin(2*PI*410*t)|0.2|0.1|0|0|0:s=48000:d=0.96:c=5.1")
    yield file, "mp4", ["-c:v", "copy", "-c:a", "aac"], False
    yield file, "mp4", ["-c:v", "libx264", "-c:a", "aac", "-ac", "2", "-ar", "44100", "-b:a", "128k",
                        "-af", "volume=0.7", "-ss", "0.1", "-t", "0.6", "-shortest"], False
    ff("-i", fixture("mkv", "flac"), "-f", "lavfi", "-i", "sine=sample_rate=44100:d=0.96",
       "-map", "0", "-map", "1:a", "-c", "copy", "-c:a:1", "ac3", "two.mkv")
    yield "two.mkv", "mp4", ["-map", "0:v", "-map", "0:a:1", "-c:v", "copy", "-c:a", "aac"], False


def mapped_tracks(path):
    data = inspect_media(path)
    streams = []
    for stream in data["streams"]:
        packets = []
        if stream["codec_type"] == "video":
            packets = [(p["data_hash"], p.get("pts_time"), p.get("dts_time")) for p in data["packets"]
                       if p["stream_index"] == stream["index"]]
            assert packets
        streams.append((stream["codec_name"], packets))
    return streams


def map_cases():
    ff("-f", "lavfi", "-i", "sine=frequency=997:sample_rate=44100:d=0.96",
       "-c:a", "aac", "-metadata:s:a", "language=fra", "french.m4a")
    for src in ("mp4", "mkv"):
        source = "pictures." + src
        ff("-f", "lavfi", "-i", "testsrc2=s=96x64:r=25:d=0.96",
           "-f", "lavfi", "-i", "color=blue:s=96x64:r=25:d=0.96",
           "-f", "lavfi", "-i", TONE, "-map", "0:v", "-map", "1:v", "-map", "2:a",
           "-c:v", "libx264", "-preset", "ultrafast", "-bf", "2", "-g", "12", "-c:a", "alac", "-metadata:s:a", "language=deu", source)
        first, second, _ = mapped_tracks(source)
        assert first[1][0][0] != second[1][0][0]
        for out in ("mp4", "mkv"):
            for codec in ("libmp3lame", "aac"):
                for maps in (["-map", "0:v"], ["-map", "0:v:1"], ["-map", "0:v:1", "-map", "0:a:0"]):
                    yield source, out, [*maps, "-c:v", "copy", "-c:a", codec]
                for video in ("0:v:0", "0:v"):
                    yield source, out, ["-i", "french.m4a", "-map", video, "-map", "1:a", "-c:v", "copy", "-c:a", codec]


def check_maps():
    passed = failed = 0
    for file, out, args in map_cases():
        a, b = "ours." + out, "reference." + out
        ff("-i", file, *args, b)
        expected = mapped_tracks(b)
        try:
            bm("-y", "-i", file, *args, a)
            got = mapped_tracks(a)
            assert [c for c, _ in got] == [c for c, _ in expected], ([c for c, _ in got], [c for c, _ in expected])
            if "1:a" in args:
                for path in (b, a):
                    track = next(s for s in inspect_media(path)["streams"] if s["codec_type"] == "audio")
                    assert (track.get("tags", {}).get("language"), track["sample_rate"]) == ("fra", "44100"), (path, track.get("tags"), track["sample_rate"])
            for n, ((_, packets), (_, reference)) in enumerate(zip(got, expected)):
                assert len(packets) == len(reference), (n, len(packets), len(reference))
                for i, (p, q) in enumerate(zip(packets, reference)):
                    assert p == q, (n, i, p, q)
            passed += 1
        except Exception as e:
            print("FAIL", file, out, args, e, flush=True)
            failed += 1
    for src in ("mp4", "mkv"):
        for out in ("mp4", "mkv"):
            path = "missing." + out
            bm("-i", "pictures." + src, "-map", "0:v:2", "-map", "0:a:0",
               "-c:v", "copy", "-c:a", "libmp3lame", path, refuse=True)
            assert not Path(path).exists()
            passed += 1
    return passed, failed


def main():
    passed, failed = check_maps()
    for file, out, args, exact in cases():
        try:
            compare(file, out, args, exact)
            passed += 1
        except Exception as e:
            print("FAIL", file, out, args, e, flush=True)
            failed += 1
    file = fixture("mkv", "flac")
    Path("exists.mp4").write_bytes(b"keep")
    bm("-i", file, "-c:v", "copy", "-c:a", "aac", "exists.mp4", refuse=True)
    assert Path("exists.mp4").read_bytes() == b"keep"
    Path("damaged.ts").write_bytes(b"\x47" * 188)
    bm("-i", "damaged.ts", "-vn", "bad.wav", refuse=True)
    assert not Path("bad.wav").exists()
    passed += 2
    for codec, ext in (("libopus", "mov"), ("flac", "mov"), ("pcm_s16le", "ts"), ("libmp3lame", "webm")):
        bm("-i", file, "-c:v", "copy", "-c:a", codec, f"bad.{ext}", refuse=True)
        assert not Path(f"bad.{ext}").exists()
        passed += 1
    print(f"{passed} cases passed")
    if failed:
        raise SystemExit(f"{failed} cases failed")


if __name__ == "__main__":
    BIN = str(Path(sys.argv[1]).resolve())
    with tempfile.TemporaryDirectory() as directory:
        os.chdir(directory)
        main()
