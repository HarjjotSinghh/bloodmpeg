"""Packet copies against FFmpeg 9.1. Run with an absolute path to bmpeg."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

BINARY = str(Path(sys.argv[1]).resolve())


def run(*args, check=True):
    env = {**os.environ, "PATH": "/nonexistent"} if args[0] == BINARY else None
    p = subprocess.run(args, env=env, capture_output=True, timeout=60)
    if check and p.returncode:
        raise AssertionError((args, p.returncode, p.stderr[-500:]))
    return p


def ff(*args):
    return run("ffmpeg", "-nostdin", "-v", "error", "-y", *args).stdout


def probe(path):
    data = json.loads(run("ffprobe", "-v", "error", "-show_streams", "-show_packets",
                          "-show_data_hash", "sha256", "-of", "json", path).stdout)
    return [(s, [p for p in data["packets"] if p["stream_index"] == s["index"]])
            for s in data["streams"]]


def padding(packets):
    return [(i, d["skip_samples"], d["discard_padding"]) for i, p in enumerate(packets)
            for d in p.get("side_data_list", []) if d["side_data_type"] == "Skip Samples"]


def compare(got, ref):
    ours, theirs = probe(got), probe(ref)
    assert len(ours) == len(theirs) > 0, (len(ours), len(theirs))
    for i, ((a, pa), (b, pb)) in enumerate(zip(ours, theirs)):
        for key in ("codec_type", "codec_name", "channels", "sample_rate"):
            assert a.get(key) == b.get(key), (i, key, a.get(key), b.get(key))
        for key in ("start_time", "duration"):
            if key in b:
                assert abs(float(a[key]) - float(b[key])) <= 0.001, (i, key, a[key], b[key])
        if a["codec_name"].startswith("pcm_"):
            def payload(path):
                return ff("-i", path, "-map", f"0:{i}", "-c", "copy", "-f", "data", "-")
            assert payload(got) == payload(ref), (i, "PCM payload")
        else:
            assert len(pa) == len(pb) > 0, (i, "packets", len(pa), len(pb))
            assert padding(pa) == padding(pb), (i, "padding", padding(pa), padding(pb))
            for k, (x, y) in enumerate(zip(pa, pb)):
                assert x["data_hash"] == y["data_hash"], (i, k, "payload", x["size"], y["size"])
                if a["codec_name"] == "mp3" and str(ref).endswith((".mp4", ".mov")):
                    assert a["time_base"] == b["time_base"] and x["pts"] == y["pts"], (i, k, x["pts"], y["pts"])
                for key in ("pts_time", "dts_time"):
                    if key in y:
                        assert abs(float(x[key]) - float(y[key])) <= 0.001, (i, k, key, x[key], y[key])
        if a["codec_type"] == "audio":
            def decoded(path):
                return ff("-i", path, "-map", f"0:{i}", "-f", "s32le", "-")
            x, y = decoded(got), decoded(ref)
            assert x and x == y, (i, "decoded samples", len(x), len(y))


def copy(src, ext, opts):
    got, ref = "got." + ext, "ref." + ext
    args = ["-i", src, *opts.split()]
    ff(*args, ref)
    run(BINARY, "-y", *args, got)
    compare(got, ref)


def refuse(src, ext, opts):
    target = Path("refused." + ext)
    result = run(BINARY, "-i", src, *opts.split(), target, check=False)
    assert result.returncode > 0 and not target.exists(), (result.returncode, result.stderr[-400:])


def protect():
    src = Path("ac3.mkv")
    old = src.read_bytes()
    target = Path("exists.ac3")
    target.write_bytes(b"keep")
    assert run(BINARY, "-i", src, "-vn", "-c", "copy", target, check=False).returncode > 0
    assert target.read_bytes() == b"keep"
    for kind in ("symlink", "hardlink"):
        dest = Path(kind + ".ac3")
        getattr(dest, kind + "_to")(src)
        assert run(BINARY, "-y", "-i", src, "-vn", "-c", "copy", dest, check=False).returncode > 0
        assert dest.read_bytes() == src.read_bytes() == old


def cases():
    picture = ["-f", "lavfi", "-i", "testsrc2=s=96x64:r=25:d=1.2"]
    tone = ["-f", "lavfi", "-i", "sine=sample_rate=48000:d=1.013"]
    video = ["-c:v", "libx264", "-g", "12", "-bf", "2", "-preset", "ultrafast"]
    for container, pairs in (
        ("mkv", [("ac3", "ac3"), ("libopus", "opus"), ("libvorbis", "ogg"),
                 ("pcm_s16le", "wav"), ("pcm_s24le", "wav")]),
        ("ts", [("ac3", "ac3"), ("libmp3lame", "mp3"), ("aac", "aac")]),
    ):
        for codec, ext in pairs:
            src = codec + "." + container
            ff(*picture, *tone, *video, "-ac", "2", "-c:a", codec, "-metadata:s:a", "language=deu", src)
            yield copy, src, ext, "-vn -c:a copy"
            yield copy, src, ext, "-map 0:a:0 -c copy"
        multi = "multi." + container
        ff(*picture, *tone, "-f", "lavfi", "-i", "sine=frequency=710:sample_rate=48000:d=1",
           "-map", "0:v", "-map", "1:a", "-map", "2:a", *video, "-c:a:0", "aac", "-c:a:1", "ac3", multi)
        yield copy, multi, "ac3", "-vn -map 0:a:1 -c:a copy"
        yield refuse, multi, "ac3", "-vn -map 0:a:2 -c copy"
        broken = "broken." + container
        Path(broken).write_bytes(Path(multi).read_bytes()[:200])
        yield refuse, broken, "ac3", "-vn -c copy"
    ff(*tone, "-c:a", "aac", "only.ts")
    for ext in ("m4a", "aac"):
        yield copy, "only.ts", ext, "-c copy"
        yield copy, "only.ts", ext, "-map 0:a:0 -c:a copy"
    yield refuse, "libopus.mkv", "wav", "-vn -c copy"
    yield refuse, "ac3.ts", "mp3", "-vn -c copy"
    yield protect,
    for codec in ("ac3", "libmp3lame", "flac", "libopus", "libvorbis", "pcm_s16le", "pcm_s24le"):
        src = codec + ".mkv"
        if not Path(src).exists():
            ff(*picture, *tone, *video, "-ac", "2", "-c:a", codec, "-metadata:s:a", "language=deu", src)
        for ext in ("mp4", "mov"):
            if ext == "mov" and codec in ("libopus", "flac"):
                assert run("ffmpeg", "-nostdin", "-v", "error", "-y", "-i", src,
                           "-c", "copy", "bad.mov", check=False).returncode != 0
                yield refuse, src, ext, "-c copy"
            else:
                yield copy, src, ext, "-c copy"
                yield copy, src, ext, "-map 0:a:0 -map 0:v:0 -c:a copy -c:v copy"
    for rate in ("22050", "32000", "44100"):
        src = f"mp3-{rate}.mkv"
        ff(*picture, *tone, *video, "-ar", rate, "-c:a", "libmp3lame", src)
        yield copy, src, "mp4", "-c copy"
    yield copy, "multi.mkv", "mp4", "-map 0:v -map 0:a:1 -c copy"
    yield copy, "libopus.mkv", "mkv", "-c copy"
    # Replace DefaultDuration with a same-sized EBML Void. The padded
    # final Opus block now needs its duration from the TOC.
    padded = Path("libopus.mkv").read_bytes()
    duration = bytes.fromhex("23e3838401312d00")
    assert padded.count(duration) == 1
    Path("no-duration.mkv").write_bytes(padded.replace(duration, b"\xec\x86" + bytes(6)))
    yield copy, "no-duration.mkv", "mkv", "-c copy"
    ff(*picture, *tone, *video, "-ac", "2", "-c:a", "libmp3lame", "mp3.mp4")
    yield copy, "mp3.mp4", "ts", "-c copy"
    yield copy, "mp3.mp4", "ts", "-map 0:v -map 0:a:0 -c:v copy -c:a copy"
    yield refuse, "broken.mkv", "mp4", "-c copy"
    yield refuse, "multi.mkv", "mov", "-map 0:v -map 0:a:2 -c copy"



def main():
    failed = passed = 0
    for fn, *args in cases():
        try:
            fn(*args)
            passed += 1
        except Exception as e:
            failed += 1
            print("FAIL", fn.__name__, args, repr(e)[:600])
    print(f"{passed} cases passed")
    if failed:
        raise SystemExit(f"{failed} cases failed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="bmpeg-packet-copy-") as tmp:
        os.chdir(tmp)
        main()
