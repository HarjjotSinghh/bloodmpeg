"""Compare 1 to 8 channel FFmpeg standard layouts for anullsrc and aevalsrc against real FFmpeg.

Usage: python3 tests/sound_layouts.py /absolute/path/to/bmpeg
Needs ffmpeg and ffprobe on PATH. Compares WAV channel headers, ffprobe channel_layout metadata,
and exact s16le PCM bytes across 1 to 8 channels, plus invalid layout and expression count refusals.
"""
import json
import os
import struct
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import multi_input as base
from sources import lavfi

ONLY = os.environ.get("BMPEG_TEST_ONLY")

# (name, speakers, count_alias, mask) — all 30 FFmpeg 9.1 standard 1..8 channel layouts in WAV's 18-bit mask.
STANDARD_LAYOUTS = (
    ("mono", "FC", "1c", 0x4),
    ("stereo", "FL+FR", "2c", 0x3),
    ("2.1", "FL+FR+LFE", "3c", 0xb),
    ("3.0", "FL+FR+FC", None, 0x7),
    ("3.0(back)", "FL+FR+BC", None, 0x103),
    ("4.0", "FL+FR+FC+BC", "4c", 0x107),
    ("quad", "FL+FR+BL+BR", None, 0x33),
    ("quad(side)", "FL+FR+SL+SR", None, 0x603),
    ("3.1", "FL+FR+FC+LFE", None, 0xf),
    ("5.0", "FL+FR+FC+BL+BR", "5c", 0x37),
    ("5.0(side)", "FL+FR+FC+SL+SR", None, 0x607),
    ("4.1", "FL+FR+FC+LFE+BC", None, 0x10f),
    ("5.1", "FL+FR+FC+LFE+BL+BR", "6c", 0x3f),
    ("5.1(side)", "FL+FR+FC+LFE+SL+SR", None, 0x60f),
    ("6.0", "FL+FR+FC+BC+SL+SR", None, 0x707),
    ("6.0(front)", "FL+FR+FLC+FRC+SL+SR", None, 0x6c3),
    ("hexagonal", "FL+FR+FC+BL+BR+BC", None, 0x137),
    ("3.1.2", "FL+FR+FC+LFE+TFL+TFR", None, 0x500f),
    ("6.1", "FL+FR+FC+LFE+BC+SL+SR", "7c", 0x70f),
    ("6.1(back)", "FL+FR+FC+LFE+BL+BR+BC", None, 0x13f),
    ("6.1(front)", "FL+FR+LFE+FLC+FRC+SL+SR", None, 0x6cb),
    ("7.0", "FL+FR+FC+BL+BR+SL+SR", None, 0x637),
    ("7.0(front)", "FL+FR+FC+FLC+FRC+SL+SR", None, 0x6c7),
    ("7.1", "FL+FR+FC+LFE+BL+BR+SL+SR", "8c", 0x63f),
    ("7.1(wide)", "FL+FR+FC+LFE+BL+BR+FLC+FRC", None, 0xff),
    ("7.1(wide-side)", "FL+FR+FC+LFE+FLC+FRC+SL+SR", None, 0x6cf),
    ("5.1.2", "FL+FR+FC+LFE+SL+SR+TFL+TFR", None, 0x560f),
    ("5.1.2(back)", "FL+FR+FC+LFE+BL+BR+TFL+TFR", None, 0x503f),
    ("octagonal", "FL+FR+FC+BL+BR+BC+SL+SR", None, 0x737),
    ("cube", "FL+FR+BL+BR+TFL+TFR+TBL+TBR", None, 0x2d033),
)


def safe_label(text):
    return "".join(c if c.isalnum() else "_" for c in text)


def wav_fmt(path):
    data = Path(path).read_bytes()
    pos = 12
    while pos + 8 <= len(data):
        cid = data[pos:pos + 4]
        sz = struct.unpack_from("<I", data, pos + 4)[0]
        if cid == b"fmt ":
            tag, channels, rate = struct.unpack_from("<HHI", data, pos + 8)
            mask = struct.unpack_from("<I", data, pos + 28)[0] if tag == 0xfffe and sz >= 40 else None
            return tag, channels, rate, mask
        pos += 8 + sz + (sz % 2)
    raise AssertionError(f"missing fmt chunk in {path}")


def probe(path):
    text = base.command(
        "ffprobe", "-v", "error", "-select_streams", "a",
        "-show_entries", "stream=codec_name,sample_rate,channels,channel_layout",
        "-of", "json", path,
    )
    return json.loads(text)["streams"]


def samples(path):
    return base.ffmpeg("-i", path, "-map", "0:a:0", "-f", "s16le", "-")


def tidy(label):
    left = [path.name for path in Path(".").iterdir() if ".tmp" in path.name]
    assert not left, (label, "left temporary files", left)


def exact(label, args):
    ref, out = f"ref_{label}.wav", f"out_{label}.wav"
    base.ffmpeg(*args, "-c:a", "pcm_s16le", ref)
    base.convert(*args, out)
    actual_fmt, expected_fmt = wav_fmt(out), wav_fmt(ref)
    assert actual_fmt == expected_fmt, (label, "wav fmt", actual_fmt, expected_fmt)
    actual, expected = probe(out), probe(ref)
    assert actual == expected, (label, "ffprobe", actual, expected)
    ours, theirs = samples(out), samples(ref)
    assert theirs, (label, "FFmpeg wrote no sound")
    assert len(ours) == len(theirs), (label, "bytes", len(ours), len(theirs))
    assert ours == theirs, (
        label, "samples differ, first at byte",
        next(n for n, (a, b) in enumerate(zip(ours, theirs)) if a != b),
    )
    tidy(label)


def every(title, check, cases):
    bad = []
    ran = 0
    for label, *rest in cases:
        if ONLY and ONLY not in label:
            continue
        ran += 1
        try:
            check(label, *rest)
        except Exception as problem:
            bad.append(label)
            print("FAIL", label, str(problem)[:400], flush=True)
    assert not bad, (title, len(bad), "of", ran, "failed", bad)
    print(f"PASS {ran} {title}", flush=True)


def named_layouts():
    cases = []
    for name, _, _, _ in STANDARD_LAYOUTS:
        slug = safe_label(name)
        cases.append((f"anull_{slug}", lavfi(f"anullsrc=cl={name}:r=8000:d=1ms")))
        cases.append((f"aeval_{slug}", lavfi(f"aevalsrc=(n-4)/8:c={name}:s=8000:n=3:d=1ms")))
    every("named 1-8 channel layouts", exact, cases)


def count_and_mask_spellings():
    cases = []
    for name, speakers, count_alias, mask in STANDARD_LAYOUTS:
        slug = safe_label(name)
        if count_alias:
            cases.append((f"anull_cnt_{count_alias}", lavfi(f"anullsrc=cl={count_alias}:r=8000:d=1ms")))
            cases.append((f"aeval_cnt_{count_alias}", lavfi(f"aevalsrc=(n+1)/16:c={count_alias}:s=8000:n=3:d=1ms")))
        # Verify speaker strings, decimal bitmasks, and hex bitmasks on representative layouts across 1..8 channels.
        if name in ("mono", "stereo", "2.1", "3.0", "quad", "quad(side)", "5.0(side)",
                    "5.1", "5.1(side)", "hexagonal", "6.1", "6.1(back)", "7.1", "7.1(wide-side)", "cube"):
            for kind, value in (("spk", speakers), ("dec", str(mask)), ("hex", hex(mask))):
                cases.append((f"anull_{slug}_{kind}", lavfi(f"anullsrc=channel_layout={value}:r=8000:d=1ms")))
                cases.append((f"aeval_{slug}_{kind}", lavfi(f"aevalsrc=(n+1)/16:channel_layout={value}:s=8000:n=3:d=1ms")))
    # Also verify an arbitrary non-standard 3-channel WAV speaker mask and uppercase/padded hex.
    cases.extend([
        ("anull_custom_tc", lavfi("anullsrc=cl=FL+FR+TC:r=8000:d=1ms")),
        ("aeval_custom_tc", lavfi("aevalsrc=(n+1)/16|-(n+2)/16|(n+3)/16:c=0x803:s=8000:n=3:d=1ms")),
        ("anull_upper_hex", lavfi("anullsrc=cl=0X00063F:r=8000:d=1ms")),
        ("aeval_upper_hex", lavfi("aevalsrc=n/16:c=0X00063F:s=8000:n=3:d=1ms")),
    ])
    every("channel count, speaker mask, decimal and hex spellings", exact, cases)


def omitted_and_replicated_eval():
    cases = []
    # Omitted channel_layout infers 1..8 channels with FFmpeg's default masks and exact speaker order.
    for channels in range(1, 9):
        exprs = "|".join(f"({'-' if i % 2 else ''}(n+{i + 1})/16)" for i in range(channels))
        cases.append((f"aeval_inferred_{channels}ch", lavfi(f"aevalsrc={exprs}:s=8000:n=3:d=1ms")))
    # Expression replication: 1 <= exprs <= channels repeats the last expression.
    for layout_name, channels in (("2.1", 3), ("3.0", 3), ("quad", 4), ("5.0", 5), ("5.1(side)", 6), ("6.1", 7), ("7.1", 8)):
        slug = safe_label(layout_name)
        for count in sorted({1, 2, channels - 1, channels}):
            exprs = "|".join(f"(n+{i + 1})/16" for i in range(count))
            cases.append((f"aeval_rep_{slug}_{count}", lavfi(f"aevalsrc={exprs}:c={layout_name}:s=8000:n=3:d=1ms")))
    # Full 8 distinct expressions on 7.1 with time-varying functions.
    eight = "|".join(f"{(i + 1) / 10:.1f}*sin(2*PI*{(i + 1) * 110}*t)" for i in range(8))
    cases.append(("aeval_7_1_distinct_sines", lavfi(f"aevalsrc={eight}:c=7.1:s=8000:n=5:d=2ms")))
    every("omitted-layout and replicated aevalsrc expressions", exact, cases)


def reject_eval_count(label, layout_name, count):
    exprs = "|".join(f"{i}/16" for i in range(count))
    args = lavfi(f"aevalsrc={exprs}:c={layout_name}:s=8000:d=1ms")
    ref = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", *args, "-f", "s16le", "-"],
        capture_output=True, timeout=10,
    )
    assert ref.returncode > 0 and ref.stderr and not ref.stdout, (label, "FFmpeg expected to refuse", ref.returncode)
    base.refuse(*args, "bad.wav", output="bad.wav", text="expression")
    tidy(label)


def refusals():
    every("excess aevalsrc expression counts", reject_eval_count, [
        (f"excess_{safe_label(name)}_{count}", name, count)
        for name, count in (
            ("mono", 2), ("stereo", 3), ("3.0", 4), ("quad", 5),
            ("5.0", 6), ("5.1(side)", 7), ("6.1", 8), ("7.1", 9),
        )
    ])
    # 9 expressions with omitted channel_layout exceeds 8-channel WAV support.
    nine = "|".join(f"{i}/16" for i in range(9))
    base.refuse(*lavfi(f"aevalsrc={nine}:s=8000:d=1ms"), "bad.wav", output="bad.wav")
    tidy("nine_inferred")
    bad_layouts = (
        "1", "2", "5", "6", "8", "0x1", "0x2", "0x5", "0x6", "FL", "FL+FC",
        "FR+FL", "FC+FL+FR", "FL+FL", "FL+FR+", "+FL+FR", "FL++FR",
        "0c", "9c", "1C", "3C", "8C", "0", "0x", "0x0", "0x3g", "0x1ff", "0x40003",
        "07", "017", "077", "0x10000000000000003", "downmix", "binaural", "FL+FR+DL", "9.1.4", "nosuch", "",
    )
    for mask in bad_layouts:
        base.refuse(*lavfi(f"anullsrc=cl={mask}:d=1ms"), "bad.wav", output="bad.wav")
        tidy(f"anull_bad_{mask}")
        base.refuse(*lavfi(f"aevalsrc=0:c={mask}:d=1ms"), "bad.wav", output="bad.wav")
        tidy(f"aeval_bad_{mask}")
    print(f"PASS {len(bad_layouts) * 2 + 1} invalid layouts and 9-channel aevalsrc refused", flush=True)


def main():
    if len(sys.argv) != 2 or not os.path.isabs(sys.argv[1]):
        sys.exit(f"usage: {Path(sys.argv[0]).name} /absolute/path/to/bmpeg")
    base.binary = sys.argv[1]
    tests = (named_layouts, count_and_mask_spellings, omitted_and_replicated_eval, refusals)
    failed = []
    with tempfile.TemporaryDirectory() as directory:
        os.chdir(directory)
        try:
            for test in tests:
                try:
                    test()
                except Exception as problem:
                    failed.append(test.__name__)
                    print(f"FAIL {test.__name__}", flush=True)
                    if not isinstance(problem, AssertionError) or test.__name__ == "refusals":
                        traceback.print_exc()
                    else:
                        print(str(problem)[:600], flush=True)
        finally:
            os.chdir("/")
    if failed:
        sys.exit("failed: " + ", ".join(failed))


if __name__ == "__main__":
    main()
