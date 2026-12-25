"""Compare the sound sources sine and anullsrc with FFmpeg, as inputs (`-f lavfi -i`) and at the
start of filter graphs.

Usage: python3 tests/sound_sources.py /absolute/path/to/bmpeg
WAV samples must be equal to FFmpeg's, and so must the number of channels and the sample rate. Files
with AAC are compared with a tolerance, because the two encoders differ.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import graphs
from graphs import base
from sources import lavfi

TONES = [
    ("plain", "sine=d=1"), ("pitch", "sine=1000:d=0.5"), ("rate", "sine=f=1000:r=48000:d=2.3337"),
    ("beep", "sine=frequency=1000:beep_factor=4:sample_rate=48000:duration=2.3337"), ("beep_half", "sine=97.3:2.5:8000:1.99994"),
    ("slow", "sine=f=1.3458:d=0.8"), ("high", "sine=f=30000:d=0.1"), ("short", "sine=d=0.00003"), ("still", "sine=f=0:d=0.2"),
    ("quiet", "anullsrc=d=1"), ("quiet_mono", "anullsrc=r=48000:cl=mono:d=0.5"), ("quiet_named", "anullsrc=channel_layout=5.1:sample_rate=48000:d=0.4"),
    ("quiet_part", "anullsrc=r=8000:cl=stereo:d=0.33333"), ("quiet_order", "anullsrc=stereo:32000:d=0.25"),
]


def layout(path):
    text = base.command("ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
                        "stream=codec_name,sample_rate,channels", "-of", "json", path)
    return json.loads(text)["streams"]


def samples(path):
    return base.ffmpeg("-i", path, "-map", "0:a:0", "-f", "s16le", "-")


def length(path):
    text = base.command("ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path)
    return float(text)


def tidy(label):
    left = [path.name for path in Path(".").iterdir() if ".tmp" in path.name]
    assert not left, (label, "left temporary files", left)


def exact(label, args, extra=()):
    ref, out = f"ref_{label}.wav", f"out_{label}.wav"
    base.ffmpeg(*args, *extra, "-c:a", "pcm_s16le", ref)
    base.convert(*args, *extra, out)
    assert layout(out) == layout(ref), (label, layout(out), layout(ref))
    ours, theirs = samples(out), samples(ref)
    assert theirs, (label, "FFmpeg wrote no sound")
    assert len(ours) == len(theirs), (label, "bytes", len(ours), len(theirs))
    assert ours == theirs, (label, "samples differ, first at byte", next(n for n, (a, b) in enumerate(zip(ours, theirs)) if a != b))
    tidy(label)


def film(label, args, extra=(), kind="mp4"):
    """The picture must be equal, and the sound the same but for the encoder."""
    ref, out = f"ref_{label}.{kind}", f"out_{label}.{kind}"
    copied = "copy" in extra
    base.ffmpeg(*args, *extra, *(() if copied else ("-c:v", "libx264", "-qp", "0", "-pix_fmt", "yuv420p")), "-c:a", "aac", ref)
    base.convert(*args, *extra, *(() if copied else ("-qp", "0")), "-c:a", "aac", out)
    base.differ_times(label, base.times(out), base.times(ref))
    assert base.pixels(out) == base.pixels(ref), (label, "pixels differ")
    ours, theirs = layout(out), layout(ref)
    assert ours == theirs, (label, ours, theirs)
    base.same_sound(label, out, ref)
    assert abs(length(out) - length(ref)) < 0.06, (label, "length", length(out), length(ref))
    tidy(label)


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


def inputs():
    every("sound sources as inputs", exact, [(name, lavfi(spec)) for name, spec in TONES]
          + [("cut", lavfi("sine"), ("-t", "0.7")), ("front", ["-t", "0.5", *lavfi("sine=r=48000")]),
             ("cut_quiet", lavfi("anullsrc"), ("-t", "0.31")), ("later", lavfi("sine=d=1"), ("-ss", "0.4")),
             ("until", lavfi("sine"), ("-to", "0.6"))])


def films():
    base.ffmpeg(*lavfi("testsrc2=s=160x96:d=1"), "-c:v", "libx264", "-pix_fmt", "yuv420p", "silent.mp4")
    silent = ["-i", "silent.mp4"]
    every("films with a sound source", film, [
        ("add", [*silent, *lavfi("anullsrc=r=48000:cl=stereo")], ("-shortest", "-c:v", "copy")),
        ("add_tone", [*silent, *lavfi("sine=r=48000")], ("-shortest", "-c:v", "copy")),
        ("mapped", [*lavfi("sine=r=48000:d=1"), *silent], ("-map", "1:v", "-map", "0:a", "-c:v", "copy")),
        ("made", lavfi("testsrc2=s=160x96:d=1", "sine=r=48000:d=1")),
        ("made_mkv", lavfi("testsrc2=s=160x96:d=1", "sine=r=48000:d=1"), (), "mkv"),
        ("made_first", lavfi("sine=r=48000:d=1", "testsrc2=s=160x96:d=1")),
        ("made_cut", lavfi("testsrc2=s=160x96", "sine=r=48000"), ("-t", "0.8")),
        ("made_short", lavfi("testsrc2=s=160x96:d=1", "anullsrc=r=48000"), ("-shortest",)),
    ])


def graph():
    every("graphs with sound sources", film, [
        ("whole", [], ("-filter_complex", "testsrc2=s=160x96:d=1[v];sine=r=48000:d=1[a]", "-map", "[v]", "-map", "[a]")),
        ("mixed", lavfi("testsrc2=s=160x96:d=1"), ("-filter_complex", "sine=r=48000:d=1[a];sine=880:r=48000:d=1[b];[a][b]amix=inputs=2[m]",
                                                   "-map", "0:v", "-map", "[m]")),
        ("joined", [], ("-filter_complex", "testsrc2=s=160x96:d=0.8[v];sine=r=48000:d=0.4[a];sine=880:r=48000:d=0.4[b];[a][b]concat=n=2:v=0:a=1[m]",
                        "-map", "[v]", "-map", "[m]")),
    ])


def refusals():
    bad = ["sine=f=-1:d=1", "sine=f=x:d=1", "sine=r=0:d=1", "sine=bogus=1:d=1", "sine=b=-1:d=1", "sine=d=x", "sine=d=9999999",
           "anullsrc=cl=nosuch:d=1", "anullsrc=r=0:d=1", "sine=d=1,nosuch", "sine=d=1[a];[a]anull"]
    for spec in bad:
        base.refuse(*lavfi(spec), "bad.wav", output="bad.wav")
        tidy(spec)
    for spec in ("sine", "anullsrc"):
        base.refuse(*lavfi(spec), "bad.wav", output="bad.wav", text="never ends")
    # The output cannot be written: the generated sound must still be removed.
    base.refuse(*lavfi("sine=d=1"), "nowhere/bad.wav", output="nowhere/bad.wav")
    tidy("unwritable output")
    print(f"PASS {len(bad) + 3} wrong sound sources are refused", flush=True)


if __name__ == "__main__":
    graphs.main((inputs, films, graph, refusals))
