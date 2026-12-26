"""Compare the sound sources sine, anullsrc, aevalsrc and anoisesrc with FFmpeg, as inputs (`-f lavfi -i`) and at the
start of filter graphs.

Usage: python3 tests/sound_sources.py /absolute/path/to/bmpeg
WAV samples must be equal to FFmpeg's, and so must the number of channels and the sample rate. Files
with AAC are compared with a tolerance, because the two encoders differ.
"""
import json
import subprocess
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
    ("quiet_one_sample", "anullsrc=r=8000:n=17:d=125us"),
    ("quiet_one_per_frame", "anullsrc=cl=mono:r=8000:n=1:d=625us"),
    ("quiet_partial_frame", "anullsrc=mono:8000:3:625us"),
    ("quiet_large_frame", "anullsrc=channel_layout=mono:sample_rate=8000:nb_samples=4096:duration=625us"),
    ("quiet_odd", "anullsrc=r=8000:n=17:d=0.33333"),
]


SOURCE_LAYOUTS = (
    ("mono", "FC", "1c", "4", "0x4"),
    ("stereo", "FL+FR", "2c", "3", "0x3"),
    ("5.1", "FL+FR+FC+LFE+BL+BR", "6c", "63", "0x3f"),
)

for name, speakers, count, mask, hex_mask in SOURCE_LAYOUTS:
    TONES.extend([
        (f"quiet_layout_{name}_named", f"anullsrc=cl={name}:r=8000:d=1ms"),
        (f"quiet_layout_{name}_speakers", f"anullsrc=cl={speakers}:r=8000:d=1ms"),
        (f"quiet_layout_{name}_count", f"anullsrc=cl={count}:r=8000:d=1ms"),
        (f"quiet_layout_{name}_decimal", f"anullsrc=channel_layout={mask}:r=8000:d=1ms"),
        (f"quiet_layout_{name}_hex", f"anullsrc={hex_mask}:8000:17:1ms"),
    ])


AEVAL = [
    ("eval_zero", "aevalsrc=0:d=1:s=48000"),
    ("eval_sine", "aevalsrc=0.5*sin(2*PI*440*t):s=48000:d=1"),
    ("eval_default", "aevalsrc=0.125:d=0.1"),
    ("eval_both", "aevalsrc=0.25*sin(2*PI*440*t):c=stereo:d=0.1"),
    ("eval_stereo", "aevalsrc=0.4*sin(2*PI*300*t)|0.25*cos(2*PI*600*t):s=44100:d=0.12"),
    ("eval_index", "aevalsrc=sin(2*PI*880*n/s):n=13:s=32000:d=0.07"),
    ("eval_clock", "aevalsrc=exprs=n/4096|-t:sample_rate=8000:duration=0.33333:channel_layout=stereo"),
    ("eval_layout", "aevalsrc=0|0.125|-0.25|0.5|0.25|-0.5:c=5.1:d=0.05"),
    ("eval_surround_order", "aevalsrc=(n+1)/16|-(n+2)/16|(n+3)/16|-(n+4)/16|(n+5)/16|-(n+6)/16:c=0x3f:s=8000:n=3:d=1ms"),
    ("eval_stereo_order", "aevalsrc=(n+1)/16|-(n+2)/16:c=3:s=8000:n=3:d=1ms"),
    ("eval_ties", "aevalsrc=(n-2.5)/32768:s=1000:d=6ms"),
    ("eval_clip", "aevalsrc=2|-2:s=8000:c=stereo:d=0.01"),
    ("eval_condition", "aevalsrc='if(lt(t,0.01),0.125,-0.125)':d=0.02:c=mono"),
]


for name, speakers, count, mask, hex_mask in SOURCE_LAYOUTS:
    # Eight samples in frames of three, so the last frame is partial.
    for kind, layout_name in (("named", name), ("speakers", speakers), ("count", count), ("decimal", mask), ("hex", hex_mask)):
        AEVAL.append((f"eval_layout_{name}_{kind}", f"aevalsrc=(n-4)/8:s=8000:n=3:d=1ms:channel_layout={layout_name}"))


for count in range(2, 6):
    exprs = "|".join(f"(n+{i})/16" for i in range(count))
    AEVAL.append((f"eval_partial_{count}", f"aevalsrc={exprs}:c=5.1:s=8000:n=3:d=1ms"))


NOISE = [
    ("noise_default", "anoisesrc=seed=42:d=1"),
    ("noise_short", "anoisesrc=s=0:d=0.33333:r=8000:n=17:c=white:a=0.37"),
    ("noise_named", "anoisesrc=sample_rate=32000:amplitude=0.2:duration=0.25:color=white:seed=5:nb_samples=113"),
    ("noise_high", "anoisesrc=seed=4294967295:d=0.2:colour=white"),
    ("noise_positional", "anoisesrc=44100:0.5:0.12:white:2147483648:19"),
    ("noise_silent", "anoisesrc=s=71:c=0:a=0:r=96000:d=1ms"),
    ("noise_pink", "anoisesrc=color=pink:seed=42:d=1"),
    ("noise_pink_short", "anoisesrc=c=pink:s=0:d=0.33333:r=8000:n=17:a=0.37"),
    ("noise_pink_positional", "anoisesrc=44100:0.5:0.12345:pink:2147483648:19"),
    ("noise_pink_named", "anoisesrc=sample_rate=32000:amplitude=0.2:duration=0.25007:colour=pink:seed=4294967295:nb_samples=113"),
    ("noise_pink_frame", "anoisesrc=s=42:c=1:d=1:n=31"),
    ("noise_brown", "anoisesrc=color=brown:seed=42:d=1"),
    ("noise_brown_low", "anoisesrc=c=brown:s=0:d=0.33333:r=8000:n=17:a=0.01"),
    ("noise_brown_positional", "anoisesrc=44100:0.5:0.12345:brown:2147483648:19"),
    ("noise_brown_named", "anoisesrc=sample_rate=32000:amplitude=0.2:duration=0.25007:colour=brown:seed=4294967295:nb_samples=113"),
    ("noise_brown_frame", "anoisesrc=s=42:c=2:d=1:n=31"),
]


for color, alias in (("blue", 3), ("violet", 4)):
    NOISE.extend([
        (f"noise_{color}", f"anoisesrc=color={color}:seed=42:d=0.125"),
        (f"noise_{color}_low", f"anoisesrc=c={color}:s=0:d=0.33333:r=8000:n=17:a=0.01"),
        (f"noise_{color}_positional", f"anoisesrc=44100:0.5:0.12345:{color}:2147483648:19"),
        (f"noise_{color}_named", f"anoisesrc=sample_rate=32000:amplitude=0.2:duration=0.25007:colour={color}:seed=4294967295:nb_samples=113"),
        (f"noise_{color}_frame", f"anoisesrc=s=42:c={alias}:d=0.125:n=31"),
    ])


def layout(path, speakers=False):
    fields = "stream=codec_name,sample_rate,channels"
    if speakers:
        fields += ",channel_layout"
    text = base.command("ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
                        fields, "-of", "json", path)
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
    # Equal samples and channel counts cannot distinguish 5.1 back from 5.1 side.
    speakers = any(arg.startswith(("anullsrc=", "aevalsrc=")) for arg in args)
    actual, expected = layout(out, speakers), layout(ref, speakers)
    assert actual == expected, (label, actual, expected)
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
    every("sound sources as inputs", exact, [(name, lavfi(spec)) for name, spec in TONES + AEVAL + NOISE]
          + [("eval_end", lavfi("aevalsrc=0.5*sin(2*PI*440*t):s=48000"), ("-t", "0.125")),
             ("eval_front", ["-t", "0.25", *lavfi("aevalsrc=0|0:s=48000")]),
             ("eval_shorter", lavfi("aevalsrc=t:d=0.5"), ("-t", "0.1")),
             ("noise_blue_end", lavfi("anoisesrc=c=blue:s=19:a=0.75:r=32000:n=37"), ("-t", "0.125")),
             ("noise_violet_end", lavfi("anoisesrc=c=violet:s=19:a=0.75:r=32000:n=37"), ("-t", "0.125")),
             ("noise_brown_end", lavfi("anoisesrc=c=brown:s=19:a=0.75:r=32000:n=37"), ("-t", "0.125")),
             ("noise_pink_end", lavfi("anoisesrc=c=pink:s=19:a=0.75:r=32000"), ("-t", "0.125")),
             ("noise_end", lavfi("anoisesrc=s=1234:a=0.1"), ("-t", "0.125")),
             ("noise_front", ["-t", "0.25", *lavfi("anoisesrc=seed=32:d=0:r=44100")]),
             ("noise_shorter", lavfi("anoisesrc=s=3:d=0.5"), ("-t", "0.1")),
             ("cut", lavfi("sine"), ("-t", "0.7")), ("front", ["-t", "0.5", *lavfi("sine=r=48000")]),
             ("quiet_min_frame", lavfi("anullsrc=r=8000:cl=mono:n=1"), ("-t", "0.001")),
             ("quiet_max_frame", lavfi("anullsrc=r=8000:cl=mono:n=65535"), ("-t", "0.001")),
             ("quiet_unlimited_us", lavfi("anullsrc=r=8000:cl=mono:d=-1us"), ("-t", "0.001")),
             ("quiet_unlimited_ms", lavfi("anullsrc=r=8000:cl=mono:duration=-0.001ms"), ("-t", "0.001")),
             ("quiet_unlimited_s", lavfi("anullsrc=r=8000:cl=mono:d=-0.000001"), ("-t", "0.001")),
             ("quiet_odd_cut", lavfi("anullsrc=r=8000:n=17"), ("-t", "0.125")),
             ("quiet_odd_front", ["-t", "0.125", *lavfi("anullsrc=sample_rate=8000:nb_samples=31")]),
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
    every("PCM from a sound source graph", exact, [
        ("noise_graph", [], ("-filter_complex", "anoisesrc=s=42:r=48000:d=0.125:n=17[a]", "-map", "[a]")),
        ("noise_pink_graph", [], ("-filter_complex", "anoisesrc=c=pink:s=42:d=0.125:n=17[a]", "-map", "[a]")),
        ("noise_brown_graph", [], ("-filter_complex", "anoisesrc=c=brown:s=42:d=0.125:n=17[a]", "-map", "[a]")),
    ])
    every("graphs with sound sources", film, [
        ("eval_graph", [], ("-filter_complex", "testsrc2=s=160x96:d=1[v];aevalsrc=0.5*sin(2*PI*440*t):s=48000:d=1[a]",
                            "-map", "[v]", "-map", "[a]")),
        ("whole", [], ("-filter_complex", "testsrc2=s=160x96:d=1[v];sine=r=48000:d=1[a]", "-map", "[v]", "-map", "[a]")),
        ("mixed", lavfi("testsrc2=s=160x96:d=1"), ("-filter_complex", "sine=r=48000:d=1[a];sine=880:r=48000:d=1[b];[a][b]amix=inputs=2[m]",
                                                   "-map", "0:v", "-map", "[m]")),
        ("joined", [], ("-filter_complex", "testsrc2=s=160x96:d=0.8[v];sine=r=48000:d=0.4[a];sine=880:r=48000:d=0.4[b];[a][b]concat=n=2:v=0:a=1[m]",
                        "-map", "[v]", "-map", "[m]")),
    ])


def reject_eval_count(label, layout_name, count):
    exprs = "|".join(f"{i}/8" for i in range(count))
    args = lavfi(f"aevalsrc={exprs}:c={layout_name}:s=8000:d=1ms")
    ref = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", *args, "-f", "s16le", "-"],
                         capture_output=True, timeout=10)
    assert ref.returncode > 0 and ref.stderr and not ref.stdout, (label, "FFmpeg expected to refuse", ref.returncode, ref.stderr)
    base.refuse(*args, "bad.wav", output="bad.wav", text="expression")
    tidy(label)


def eval_counts():
    every("mismatched aevalsrc expression counts", reject_eval_count, [
        (f"eval_count_{layout_name}_{count}", layout_name, count)
        for layout_name, counts in (("mono", (2,)), ("stereo", (3,)), ("5.1", (7,)))
        for count in counts
    ])


def refusals():
    bad = ["sine=f=-1:d=1", "sine=f=x:d=1", "sine=r=0:d=1", "sine=bogus=1:d=1", "sine=b=-1:d=1", "sine=d=x", "sine=d=9999999",
           "anullsrc=cl=nosuch:d=1", "anullsrc=r=0:d=1", "sine=d=1,nosuch", "sine=d=1[a];[a]anull"]
    bad += [f"anullsrc=cl={mask}:d=1ms" for mask in ("1", "2", "6", "0x1", "0x2", "0x6", "0x60f", "5.1(side)", "3c", "")]
    bad += ["aevalsrc", "aevalsrc=nosuch:d=0.1", "aevalsrc=sin(:d=1", "aevalsrc=0|0:c=mono:d=1",
            "aevalsrc=0:s=0:d=1", "aevalsrc=0:n=0:d=1", "aevalsrc=0:d=bogus", "aevalsrc=0:fake=1:d=1",
            "aevalsrc=0/0:d=1", "aevalsrc='while(1,0)':d=1", "aevalsrc=0:d=1000000"]
    bad += [f"aevalsrc=0:c={mask}:d=1ms" for mask in ("1", "2", "6", "3c", "0x60f", "5.1(side)", "0x3g")]
    bad += ["anoisesrc=d=1", "anoisesrc=s=-1:d=1", "anoisesrc=s=4294967296:d=1", "anoisesrc=s=5:c=velvet:d=1",
            "anoisesrc=s=5:c=5:d=1", "anoisesrc=s=5:c=invalid:d=1",
            "anoisesrc=s=5:n=0:d=1", "anoisesrc=s=5:r=0:d=1", "anoisesrc=s=5:a=-1:d=1", "anoisesrc=s=5:a=1.1:d=1",
            "anoisesrc=s=5:d=-1", "anoisesrc=s=5:d=1000000", "anoisesrc=s=5:density=0.1:d=1"]
    for spec in bad:
        base.refuse(*lavfi(spec), "bad.wav", output="bad.wav")
        tidy(spec)
    # Bound the job so a malformed duration cannot pass as an endless source.
    bad_quiet = ("n=0", "nb_samples=-1", "n=", "n=oops", "n=65536", "n=1048576", "nb_samples=1048577",
                 "mono:8000:0:1", "d=", "d=-1", "duration=-2", "d=-0.5", "d=-2us", "duration=-oops", "d=--1")
    for option in bad_quiet:
        spec = f"anullsrc={option}"
        base.refuse(*lavfi(spec), "-t", "0.001", "bad.wav", output="bad.wav")
        tidy(spec)
    endless = ("sine", "anullsrc", "aevalsrc=0", "anoisesrc=seed=3")
    for spec in endless:
        base.refuse(*lavfi(spec), "bad.wav", output="bad.wav", text="never ends")
    # The output cannot be written: the generated sound must still be removed.
    base.refuse(*lavfi("sine=d=1"), "nowhere/bad.wav", output="nowhere/bad.wav")
    tidy("unwritable output")
    print(f"PASS {len(bad) + len(bad_quiet) + len(endless) + 1} wrong sound sources are refused", flush=True)


if __name__ == "__main__":
    graphs.main((inputs, films, graph, eval_counts, refusals))
