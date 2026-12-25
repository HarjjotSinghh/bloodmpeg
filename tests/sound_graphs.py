"""Compare filter graphs whose output holds only sound with FFmpeg.

Usage: python3 tests/sound_graphs.py /absolute/path/to/bmpeg
WAV and FLAC samples may differ from FFmpeg's by 2 of 32768. Files of the other formats are decoded, and
must have the same length but for one coded block and be at least 20 dB above the difference from FFmpeg's,
because the encoders differ.
"""
import array
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import graphs
from graphs import base

NEAR = 2
HALF = "[0:a]volume=0.5[a]"
OUT = ("-map", "[a]")


def layout(path):
    text = base.command("ffprobe", "-v", "error", "-show_entries", "stream=codec_name,sample_rate,channels", "-of", "json", path)
    return [{key: stream.get(key) for key in ("codec_name", "sample_rate", "channels")} for stream in json.loads(text)["streams"]]


def samples(path):
    return array.array("h", base.ffmpeg("-i", path, "-map", "0:a:0", "-f", "s16le", "-"))


def tidy(label):
    left = [path.name for path in Path(".").iterdir() if ".tmp" in path.name]
    assert not left, (label, "left temporary files", left)


def both(label, kind, args, theirs=()):
    ref, out = f"ref_{label}.{kind}", f"out_{label}.{kind}"
    base.ffmpeg(*args, *theirs, ref)
    base.convert(*args, out)
    assert layout(out) == layout(ref), (label, layout(out), layout(ref))
    tidy(label)
    return out, ref


def exact(label, args, kind="wav", theirs=()):
    out, ref = both(label, kind, args, theirs)
    ours, wanted = samples(out), samples(ref)
    assert wanted, (label, "FFmpeg wrote no sound")
    assert len(ours) == len(wanted), (label, "samples", len(ours), len(wanted))
    most = max(abs(a - b) for a, b in zip(ours, wanted))
    assert most <= NEAR, (label, "largest difference", most)


def coded(label, args, kind, theirs=(), floor=20):
    out, ref = both(label, kind, args, theirs)
    base.same_sound(label, out, ref, floor)


def every(title, check, cases):
    bad = []
    for label, *rest in cases:
        if graphs.ONLY and graphs.ONLY not in label:
            continue
        try:
            check(label, *rest)
        except Exception as problem:
            bad.append(label)
            print("FAIL", label, str(problem)[:400], flush=True)
    assert not bad, (title, len(bad), "of", len(cases), "failed", bad)
    print(f"PASS {len(cases)} {title}", flush=True)


def fixtures():
    wave = "aevalsrc='0.4*sin(2*PI*(300*t+200*t*t))|0.3*sin(2*PI*500*t)':s=48000:d=1.4"
    base.ffmpeg("-f", "lavfi", "-i", wave, "one.wav")
    base.ffmpeg("-f", "lavfi", "-i", "sine=f=700:r=48000:d=0.9", "-ac", "2", "two.wav")
    base.ffmpeg("-f", "lavfi", "-i", "sine=f=700:r=44100:d=0.9", "mono.wav")
    base.ffmpeg("-i", "one.wav", "-c:a", "flac", "one.flac")
    base.ffmpeg("-i", "t1.mp4", "-c:v", "libx265", "-x265-params", "log-level=none", "-c:a", "copy", "hevc.mp4")


def lossless():
    fixtures()
    one, two = base.inputs("one.wav"), base.inputs("two.wav")
    pair = [*one, *two]

    def graph(inputs, text, *extra):
        return [*inputs, "-filter_complex", text, *extra]

    every("graphs of sound into WAV and FLAC", exact, [
        ("volume", graph(one, HALF, *OUT)),
        ("no_map", graph(one, "[0:a]volume=0.5")),
        ("unnamed", graph(one, "anull")),
        ("concat", graph(pair, "[0:a][1:a]concat=n=2:v=0:a=1[a]", *OUT)),
        ("fade", graph(pair, "[0:a][1:a]acrossfade=d=0.3[a]", *OUT)),
        ("mix", graph(pair, "[0:a][1:a]amix=inputs=2,volume=0.5[a]", *OUT)),
        ("branches", graph(pair, "[0:a]volume=0.5[x];[1:a]volume=0.25[y];[x][y]amix=inputs=2[a]", *OUT)),
        ("split", graph(one, "[0:a]asplit[x][y];[x][y]concat=n=2:v=0:a=1[a]", *OUT)),
        ("trim", graph(one, "[0:a]atrim=0.2:0.9,asetpts=PTS-STARTPTS[a]", *OUT)),
        ("delay", graph(one, "[0:a]adelay=200|200[a]", *OUT)),
        ("flac", graph(one, HALF, *OUT), "flac"),
        ("from_flac", graph(base.inputs("one.flac"), HALF, *OUT)),
        ("mono", graph(base.inputs("mono.wav"), HALF, *OUT)),
        ("window", graph(one, HALF, *OUT, "-ss", "0.25", "-t", "0.5")),
        ("front", graph(["-ss", "0.25", "-t", "0.5", *one], HALF, *OUT)),
        ("channels", graph(one, HALF, *OUT, "-ac", "1")),
        ("vn", graph(one, HALF, *OUT, "-vn")),
        ("codec", graph(one, HALF, *OUT, "-c:a", "pcm_s16le")),
    ])


def lossy():
    one, two = base.inputs("one.wav"), base.inputs("two.wav")
    half = [*one, "-filter_complex", HALF, *OUT]
    join = [*one, *two, "-filter_complex", "[0:a][1:a]concat=n=2:v=0:a=1[a]", *OUT]
    every("graphs of sound into other formats", coded, [
        ("m4a", half, "m4a"), ("aac", half, "aac"), ("mp3", half, "mp3"), ("opus", half, "opus"),
        ("mka", [*half, "-c:a", "aac"], "mka"), ("mp4", [*join, "-c:a", "aac"], "mp4"), ("mkv", [*join, "-c:a", "aac"], "mkv"),
        ("ac3", half, "ac3"), ("mp4_vn", [*half, "-vn"], "mp4"), ("rate", [*half, "-ar", "44100"], "m4a"),
        ("bitrate", [*half, "-b:a", "96k"], "m4a"), ("joined", join, "mp3"),
        ("film", [*base.inputs("t1.mp4"), "-filter_complex", HALF, *OUT], "m4a"),
        ("films", [*base.inputs("t1.mp4", "t2.mkv"), "-filter_complex", "[0:a][1:a]amix=inputs=2[a]", *OUT], "m4a"),
        ("hevc", [*base.inputs("hevc.mp4"), "-filter_complex", HALF, *OUT], "m4a"),
    ])


def pipe():
    args = [*base.inputs("one.wav"), "-filter_complex", HALF, *OUT]
    base.ffmpeg(*args, "ref_piped.wav")
    for kind in ("wav", "flac"):
        made = base.bmpeg(*args, "-f", kind, "-")
        assert made.returncode == 0, made.stderr
        Path(f"piped.{kind}").write_bytes(made.stdout)
        assert samples(f"piped.{kind}") == samples("ref_piped.wav"), f"the {kind} on standard output differs"
    plain = base.bmpeg("-i", "one.wav", "-f", "wav", "-")
    Path("plain.wav").write_bytes(plain.stdout)
    assert samples("plain.wav") == samples("one.wav"), "a WAV without a graph on standard output differs"
    tidy("pipe")
    print("PASS sound on standard output", flush=True)


def refusals():
    one = base.inputs("one.wav")
    bad = [
        ([*one, "-filter_complex", HALF, *OUT, "-c:a", "copy"], "encoded, not copied"),
        ([*one, "-filter_complex", HALF, *OUT, "-af", "volume=2"], "-af"),
        ([*one, "-filter_complex", "[0:a]nosuch[a]", *OUT], None),
        ([*one, "-filter_complex", "[1:a]anull[a]", *OUT], None),
        ([*base.inputs("nosuch.wav"), "-filter_complex", HALF, *OUT], None),
    ]
    for args, text in bad:
        base.refuse(*args, "bad.wav", output="bad.wav", text=text)
        tidy(args)
    print(f"PASS {len(bad)} wrong graphs of sound are refused", flush=True)


if __name__ == "__main__":
    graphs.main((lossless, lossy, pipe, refusals))
