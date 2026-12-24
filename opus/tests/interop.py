"""Compares the opus package with FFmpeg. run.sh passes the built converter and a private directory."""
import array
import os
import subprocess
import sys

tool, work = sys.argv[1:]


def ffmpeg(*args):
    return subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", *args], check=True, capture_output=True)


def path(name):
    return os.path.join(work, name)


def convert(mode, rate, source, target):
    subprocess.run([tool, mode, str(rate), path(source), path(target)], check=True)


def samples(name):
    """PCM as FFmpeg sees it, through libopus when the file is Opus."""
    codec = ["-c:a", "libopus"] if name.endswith((".opus", ".ogg")) else []
    out = ffmpeg(*codec, "-i", path(name), "-f", "s16le", "-c:a", "pcm_s16le", "-")
    assert not out.stderr, out.stderr
    return array.array("h", out.stdout)


def error(a, b, name):
    assert len(a) == len(b), f"{name}: {len(a)} and {len(b)} samples"
    return (sum((x - y) ** 2 for x, y in zip(a, b)) / len(a)) ** 0.5


for channels in (1, 2):
    pan = "sine=f=440:r=48000:d=2.345" if channels == 1 else \
        "aevalsrc=0.3*sin(2*PI*440*t)|0.2*sin(2*PI*660*t):s=48000:d=2.345"
    source = f"in{channels}.wav"
    ffmpeg("-f", "lavfi", "-i", pan, "-c:a", "pcm_s16le", path(source))
    original = samples(source)

    # Our file, read by FFmpeg.
    for rate in (0, 24000, 256000):
        name = f"ours{channels}-{rate}.opus"
        convert("encode", rate, source, name)
        e = error(samples(name), original, name)
        # FFmpeg uses the same encoder, so the loss has to match at the same bitrate.
        reference = f"reference{channels}-{rate}.opus"
        ffmpeg("-i", path(source), "-c:a", "libopus", "-b:a", str(rate or 32000 + 32000 * channels), path(reference))
        limit = error(samples(reference), original, reference) * 1.1 + 5
        assert e < limit, f"{name}: error {e:.1f}, limit {limit:.1f}"
        convert("decode", 0, name, "back.wav")
        same = error(samples("back.wav"), samples(name), name)
        assert same < 2, f"{name}: our decoder differs by {same:.2f}"
        print(f"{name}: {os.path.getsize(path(name))} bytes, error {e:.1f} (limit {limit:.1f}), decoders differ by {same:.2f}")

    # FFmpeg's files, read by us: frame sizes, a remux through millisecond timestamps, a late start.
    for ms in ("2.5", "20", "60", "120"):
        name = f"theirs{channels}-{ms}.opus"
        ffmpeg("-i", path(source), "-c:a", "libopus", "-frame_duration", ms, path(name))
        convert("decode", 0, name, "back.wav")
        same = error(samples("back.wav"), samples(name), name)
        assert same < 2, f"{name}: our decoder differs by {same:.2f}"
        print(f"{name}: decoders differ by {same:.2f}")
    ffmpeg("-i", path(f"theirs{channels}-20.opus"), "-c", "copy", path("step.webm"))
    ffmpeg("-i", path("step.webm"), "-c", "copy", path("remux.ogg"))
    convert("decode", 0, "remux.ogg", "back.wav")
    ours, theirs = samples("back.wav"), samples("remux.ogg")
    assert abs(len(ours) - len(theirs)) <= 960 * channels, f"remux: {len(ours)} and {len(theirs)} samples"
    size = min(len(ours), len(theirs))
    e = error(ours[:size], theirs[:size], "remux")
    assert e < 2, f"remux: our decoder differs by {e:.2f}"
    print(f"remux: {len(ours)} samples, FFmpeg {len(theirs)}, differ by {e:.2f}")
print("ok: opus interop")
