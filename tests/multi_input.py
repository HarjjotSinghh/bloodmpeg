"""Check -filter_complex graphs that read video from several inputs against FFmpeg.

Usage: python3 tests/multi_input.py /absolute/path/to/bmpeg
Needs ffmpeg and ffprobe on PATH. Fixtures are generated test patterns and sine tones.

Overlay, hstack and vstack are compared lossless: both programs write FFV1 in MKV and the decoded
pixels and the packet times must be identical. concat is compared in MP4 with `-qp 0` for the
pixels, the packet times, and the sound, which both programs encode with AAC. Sound is compared
by length and by signal to noise ratio against FFmpeg's output.
"""
import array
import math
import operator
import os
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

SOURCES = ["testsrc2", "mandelbrot", "rgbtestsrc", "smptebars", "testsrc"]
WIDTH, HEIGHT = 160, 96
RATE = 48000


def command(*args):
    return subprocess.check_output(args, timeout=300)


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", "-xerror", *args)


def bmpeg(*args, timeout=300):
    # FFmpeg must not be reachable from the program under test.
    return subprocess.run([binary, *args], env={**os.environ, "PATH": "/nonexistent"},
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)


def convert(*args, timeout=300):
    result = bmpeg(*args, timeout=timeout)
    assert result.returncode == 0, (args, result.returncode, result.stderr)
    assert Path(args[-1]).is_file(), (args, "no output file")


def refuse(*args, output=None, text=None):
    result = bmpeg(*args)
    assert result.returncode == 1, (args, "should be refused", result.returncode, result.stderr)
    assert b"bmpeg:" in result.stderr, (args, result.stderr)
    assert not result.stdout, (args, "printed output", result.stdout[:200])
    if text:
        assert text.encode() in result.stderr, (args, "expected", text, "got", result.stderr)
    if output:
        assert not Path(output).exists(), (args, "left an output file")


def inputs(*paths):
    return [arg for path in paths for arg in ("-i", str(path))]


def make(name, source=0, size=(WIDTH, HEIGHT), rate=25, seconds=2.0, bframes=0, tone=None,
         audio_rate=48000, channels=2, audio_seconds=None):
    """An H.264 MP4 of a test pattern, with a sine tone when `tone` is a frequency in hertz."""
    args = ["-t", str(seconds), "-f", "lavfi", "-i",
            f"{SOURCES[source % len(SOURCES)]}=size={size[0]}x{size[1]}:rate={rate}"]
    if tone:
        length = seconds if audio_seconds is None else audio_seconds
        args += ["-t", str(length), "-f", "lavfi", "-i", f"sine=frequency={tone}:sample_rate={audio_rate}"]
    args += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", "12",
             "-x264-params", f"bframes={bframes}:b-adapt=0:b-pyramid=normal:scenecut=0"]
    if tone:
        args += ["-c:a", "aac", "-b:a", "128k", "-ac", str(channels)]
    ffmpeg(*args, name)
    return name


def times(path, stream="v"):
    """Packet times in milliseconds, in presentation order."""
    text = command("ffprobe", "-v", "error", "-select_streams", stream, "-show_entries",
                   "packet=pts_time", "-of", "csv=p=0", path).decode()
    return sorted(round(float(line.split(",")[0]) * 1000) for line in text.split() if line.strip(","))


def size(path):
    text = command("ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                   "stream=width,height", "-of", "csv=p=0", path).decode().strip()
    width, height = map(int, text.split(","))
    return width, height


def pixels(path):
    return ffmpeg("-i", path, "-map", "0:v:0", "-fps_mode", "passthrough", "-enc_time_base", "1/1000",
                  "-pix_fmt", "yuv420p", "-f", "rawvideo", "-")


def differ_times(label, ours, reference):
    if ours != reference:
        at = next((i for i, (a, b) in enumerate(zip(ours, reference)) if a != b), min(len(ours), len(reference)))
        raise AssertionError((label, "times differ at packet", at, "ours", ours[max(0, at - 2):at + 4],
                              "expected", reference[max(0, at - 2):at + 4], "counts", len(ours), len(reference)))


def same_video(label, ours, reference):
    """Equal packet times and equal decoded pixels, frame by frame."""
    differ_times(label, times(ours), times(reference))
    width, height = size(reference)
    assert size(ours) == (width, height), (label, "size", size(ours), (width, height))
    a, b = pixels(ours), pixels(reference)
    frame = width * height * 3 // 2
    assert len(a) == len(b), (label, "bytes", len(a) // frame, "frames, expected", len(b) // frame)
    if a != b:
        bad = [i for i in range(len(a) // frame) if a[i * frame:(i + 1) * frame] != b[i * frame:(i + 1) * frame]]
        raise AssertionError((label, "different frames", bad[:20], "of", len(a) // frame, "at", times(reference)[bad[0]]))


def video_case(label, paths, graph, extra=()):
    """The same graph through both programs into lossless MKV, which must match exactly."""
    ref, out = f"ref_{label}.mkv", f"out_{label}.mkv"
    ffmpeg(*inputs(*paths), "-filter_complex", graph, *extra, "-an", "-c:v", "ffv1", ref)
    convert(*inputs(*paths), "-filter_complex", graph, *extra, out)
    same_video(label, out, ref)
    return len(times(ref))


def pcm(path):
    data = ffmpeg("-i", path, "-map", "0:a:0", "-f", "s16le", "-ac", "2", "-ar", str(RATE), "-")
    samples = array.array("h", data)
    if sys.byteorder == "big":
        samples.byteswap()
    return samples


def snr(actual, expected):
    count = min(len(actual), len(expected))
    error = sum(d * d for d in map(operator.sub, actual[:count], expected[:count]))
    return 10 * math.log10(max(1, sum(x * x for x in expected[:count])) / max(error, 1e-9))


def same_sound(label, ours, reference, floor=20):
    a, b = pcm(ours), pcm(reference)
    assert len(b) > 0 and len(a) > 0, (label, "no sound")
    # One AAC frame is 1024 samples per channel. Both encoders pad to whole frames.
    assert abs(len(a) - len(b)) <= 2 * 2048, (label, "sound length", len(a) // 2, len(b) // 2)
    level = snr(a, b)
    assert level >= floor, (label, "sound differs", round(level, 1), "dB")
    return level


def concat_case(label, paths, graph, extra=(), floor=20):
    """concat into MP4: lossless H.264 pixels and times must match, sound within tolerance."""
    ref, out = f"ref_{label}.mp4", f"out_{label}.mp4"
    ffmpeg(*inputs(*paths), "-filter_complex", graph, *extra, "-c:v", "libx264", "-qp", "0",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", ref)
    convert(*inputs(*paths), "-filter_complex", graph, *extra, "-qp", "0", out)
    differ_times(label, times(out), times(ref))
    assert pixels(out) == pixels(ref), (label, "pixels differ")
    has_sound = bool(command("ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
                             "stream=index", "-of", "csv=p=0", ref).strip())
    if has_sound:
        assert command("ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
                       "stream=index", "-of", "csv=p=0", out).strip(), (label, "no sound")
        same_sound(label, out, ref, floor)
    else:
        assert not command("ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
                           "stream=index", "-of", "csv=p=0", out).strip(), (label, "unexpected sound")


def fixtures():
    make("a.mp4", 0, rate=25, seconds=2.0)
    make("b.mp4", 1, rate=25, seconds=2.0)
    make("b10.mp4", 1, rate=10, seconds=1.5)
    make("b50.mp4", 1, rate=50, seconds=1.0)
    make("b20.mp4", 2, rate=20, seconds=1.8)
    make("short.mp4", 2, rate=25, seconds=0.6)
    make("long.mp4", 3, rate=25, seconds=3.0)
    make("small.mp4", 3, size=(64, 48), rate=25, seconds=1.2)
    make("narrow.mp4", 4, size=(80, 96), rate=25, seconds=1.2)
    make("flat.mp4", 4, size=(160, 48), rate=25, seconds=1.2)
    make("ba.mp4", 0, rate=25, seconds=2.0, bframes=3)
    make("bb.mp4", 1, rate=20, seconds=1.6, bframes=2)
    for i in range(4):
        make(f"tiny{i}.mp4", i, size=(32, 32), rate=25 if i % 2 == 0 else 10, seconds=0.8)


def equal_rates():
    for name, graph in [("overlay", "[0:v][1:v]overlay=10:10"), ("hstack", "[0:v][1:v]hstack"),
                        ("vstack", "[0:v][1:v]vstack")]:
        frames = video_case(f"equal_{name}", ["a.mp4", "b.mp4"], graph)
        assert frames >= 40, (name, frames)
    print("PASS overlay, hstack and vstack of equal rates match FFmpeg pixel for pixel")


def different_rates():
    for other in ["b10.mp4", "b50.mp4", "b20.mp4"]:
        for name, graph in [("overlay", "[0:v][1:v]overlay=x=12:y=6"), ("hstack", "[0:v][1:v]hstack"),
                            ("vstack", "[0:v][1:v]vstack"), ("reverse", "[1:v][0:v]overlay=0:0")]:
            video_case(f"rate_{name}_{other[:-4]}", ["a.mp4", other], graph)
    print("PASS inputs with different frame rates match FFmpeg's frame timing")


def different_lengths():
    for other in ["short.mp4", "long.mp4"]:
        stem = other[:-4]
        for name, graph in [
            ("overlay", "[0:v][1:v]overlay=10:10"),
            ("repeat", "[0:v][1:v]overlay=10:10:eof_action=repeat"),
            ("endall", "[0:v][1:v]overlay=10:10:eof_action=endall"),
            ("pass", "[0:v][1:v]overlay=10:10:eof_action=pass"),
            ("shortest", "[0:v][1:v]overlay=10:10:shortest=1"),
            ("hstack", "[0:v][1:v]hstack"),
            ("hshortest", "[0:v][1:v]hstack=shortest=1"),
            ("vstack", "[0:v][1:v]vstack"),
            ("vshortest", "[0:v][1:v]vstack=inputs=2:shortest=1"),
        ]:
            video_case(f"length_{name}_{stem}", ["a.mp4", other], graph)
        video_case(f"length_swapped_{stem}", [other, "a.mp4"], "[0:v][1:v]overlay=0:0")
    video_case("length_mixed_rate", ["a.mp4", "b10.mp4"], "[0:v][1:v]overlay=0:0:eof_action=pass")
    video_case("length_mixed_rate_end", ["b10.mp4", "a.mp4"], "[0:v][1:v]overlay=0:0:eof_action=endall")
    print("PASS inputs of different lengths with repeat, pass, endall and shortest match FFmpeg")


def different_sizes():
    video_case("size_small", ["a.mp4", "small.mp4"], "[0:v][1:v]overlay=20:8")
    video_case("size_edge", ["a.mp4", "small.mp4"], "[0:v][1:v]overlay=130:70")
    video_case("size_outside", ["a.mp4", "small.mp4"], "[0:v][1:v]overlay=-20:-10")
    video_case("size_offscreen", ["a.mp4", "small.mp4"], "[0:v][1:v]overlay=500:500")
    video_case("size_big", ["small.mp4", "a.mp4"], "[0:v][1:v]overlay=0:0")
    video_case("size_hstack", ["a.mp4", "narrow.mp4"], "[0:v][1:v]hstack")
    video_case("size_vstack", ["a.mp4", "flat.mp4"], "[0:v][1:v]vstack")
    video_case("size_hstack_rate", ["narrow.mp4", "b10.mp4"], "[0:v][1:v]hstack")
    print("PASS inputs of different sizes match FFmpeg")


def many_inputs():
    video_case("three_overlay", ["a.mp4", "small.mp4", "b10.mp4"],
               "[0:v][1:v]overlay=4:4[t];[t][2:v]overlay=80:40")
    video_case("three_hstack", ["a.mp4", "b.mp4", "b20.mp4"], "[0:v][1:v][2:v]hstack=inputs=3")
    video_case("three_vstack", ["a.mp4", "b.mp4", "b10.mp4"], "[0:v][1:v][2:v]vstack=inputs=3")
    video_case("grid", ["a.mp4", "b.mp4", "b10.mp4", "b20.mp4"],
               "[0:v][1:v]hstack[t];[2:v][3:v]hstack[u];[t][u]vstack")
    video_case("mapped", ["a.mp4", "b10.mp4"], "[0:v][1:v]hstack[v]", ("-map", "[v]"))
    video_case("filters_around", ["a.mp4", "b10.mp4"],
               "[0:v]hflip[x];[1:v]negate[y];[x][y]hstack,crop=200:64:40:16")
    names = [f"tiny{i % 4}.mp4" for i in range(16)]
    video_case("sixteen", names, "".join(f"[{i}:v]" for i in range(16)) + "hstack=inputs=16")
    # the last overlay of the chain has no output label, so it is the graph output
    video_case("sixteen_chain", names, "[0:v][1:v]overlay=0:0[o1];" + ";".join(
        f"[o{i - 1}][{i}:v]overlay={i + i % 2}:{i + i % 2}" + (f"[o{i}]" if i < 15 else "")
        for i in range(2, 16)))
    print("PASS three, four and sixteen inputs in one graph match FFmpeg")


def reordered():
    """H.264 inputs with B-frames, so decode order differs from display order."""
    for name, graph in [("overlay", "[0:v][1:v]overlay=8:8"), ("hstack", "[0:v][1:v]hstack"),
                        ("vstack", "[0:v][1:v]vstack"), ("reverse", "[1:v][0:v]overlay=0:0")]:
        video_case(f"bframes_{name}", ["ba.mp4", "bb.mp4"], graph)
    video_case("bframes_plain", ["ba.mp4", "b.mp4"], "[0:v][1:v]hstack")
    print("PASS inputs with B-frames match FFmpeg")


def joins():
    """concat of clips with sound, the most common use."""
    make("c1.mp4", 0, rate=25, seconds=1.0, tone=440)
    make("c2.mp4", 1, rate=25, seconds=1.4, tone=660)
    make("c3.mp4", 2, rate=25, seconds=0.8, tone=880)
    make("c4.mp4", 3, rate=25, seconds=1.0, tone=550, audio_seconds=1.3)   # sound longer than picture
    make("c5.mp4", 4, rate=25, seconds=1.2, tone=770, audio_seconds=0.9)   # sound shorter than picture
    make("c6.mp4", 0, rate=20, seconds=1.0, tone=330)
    make("cb1.mp4", 0, rate=25, seconds=1.0, tone=440, bframes=3)
    make("cb2.mp4", 1, rate=25, seconds=1.2, tone=660, bframes=2)
    make("mono.mp4", 1, rate=25, seconds=1.0, tone=500, channels=1)
    make("mono2.mp4", 2, rate=25, seconds=1.0, tone=700, channels=1)
    make("silent1.mp4", 0, rate=25, seconds=1.0)
    make("silent2.mp4", 1, rate=25, seconds=1.2)
    bad = []

    def each(*args):
        """Run every case even when one fails, so one run shows all differences."""
        try:
            concat_case(*args)
        except Exception as problem:
            bad.append(args[0])
            print("FAIL", args[0], str(problem)[:600])

    both = "[0:v][0:a][1:v][1:a]concat=n=2:v=1:a=1"
    each("join_two", ["c1.mp4", "c2.mp4"], both)
    each("join_three", ["c1.mp4", "c2.mp4", "c3.mp4"],
                "[0:v][0:a][1:v][1:a][2:v][2:a]concat=n=3:v=1:a=1")
    each("join_longer_sound", ["c4.mp4", "c1.mp4"], both)
    each("join_shorter_sound", ["c5.mp4", "c1.mp4"], both)
    each("join_last_longer_sound", ["c1.mp4", "c4.mp4"], both)
    each("join_last_shorter_sound", ["c1.mp4", "c5.mp4"], both)
    each("join_rates", ["c1.mp4", "c6.mp4"], both)
    each("join_bframes", ["cb1.mp4", "cb2.mp4"], both)
    each("join_mono", ["mono.mp4", "mono2.mp4"], "[0:v][0:a][1:v][1:a]concat=n=2:v=1:a=1")
    each("join_mapped", ["c1.mp4", "c2.mp4"],
                "[0:v][0:a][1:v][1:a]concat=n=2:v=1:a=1[v][a]", ("-map", "[v]", "-map", "[a]"))
    each("join_silent", ["silent1.mp4", "silent2.mp4"], "[0:v][1:v]concat=n=2:v=1:a=0")
    each("join_video_only", ["c1.mp4", "c2.mp4"], "[0:v][1:v]concat=n=2:v=1:a=0[v]", ("-map", "[v]"))
    assert not bad, f"concat cases differ from FFmpeg: {bad}"
    print("PASS concat of clips with sound matches FFmpeg in length, timing, pixels and sound")


def sound_sync():
    """Tones in each clip must start at the clip's start, not early or late."""
    make("s1.mp4", 0, rate=25, seconds=1.0, tone=440)
    make("s2.mp4", 1, rate=25, seconds=1.0, tone=1000, audio_seconds=0.5)
    make("s3.mp4", 2, rate=25, seconds=1.0, tone=440)
    out = "sync.mp4"
    convert(*inputs("s1.mp4", "s2.mp4", "s3.mp4"), "-filter_complex",
            "[0:v][0:a][1:v][1:a][2:v][2:a]concat=n=3:v=1:a=1", out)
    samples = pcm(out)
    frames = len(samples) // 2
    # Segment two is a tone for half a second then silence, and starts one second in.
    def energy(start, stop):
        part = samples[2 * int(start * RATE):2 * int(stop * RATE)]
        return sum(x * x for x in part) / max(1, len(part))
    loud, quiet = energy(1.05, 1.45), energy(1.6, 1.95)
    assert loud > 1e5 and quiet < loud / 1000, ("segment two tone and padding", loud, quiet)
    assert energy(2.05, 2.95) > 1e5, "third segment is silent"
    assert abs(frames / RATE - 3.0) < 0.1, ("length", frames / RATE)
    print("PASS concat keeps each clip's sound at its place and pads short sound with silence")


def refusals():
    make("one_mono.mp4", 0, rate=25, seconds=1.0, tone=440, channels=1)
    make("one_44.mp4", 1, rate=25, seconds=1.0, tone=440, audio_rate=44100)
    make("one_mkv_src.mp4", 1, rate=25, seconds=0.5)
    ffmpeg("-i", "one_mkv_src.mp4", "-c:v", "ffv1", "ffv1.mkv")
    out = "bad.mp4"
    g = "[0:v][1:v]"
    refuse(*inputs("a.mp4", "b.mp4"), "-filter_complex", g + "overlay[x]", out, output=out,
           text="needs a matching -map")
    refuse(*inputs("a.mp4", "b.mp4"), "-filter_complex", "[0:v][2:v]overlay=0:0", out, output=out)
    refuse(*inputs("a.mp4", "b.mp4"), "-filter_complex", "[0:v][1:a]overlay=0:0", out, output=out)
    refuse(*inputs("a.mp4", "b.mp4"), "-filter_complex", "[0:v][5:v]hstack", out, output=out)
    refuse(*inputs("a.mp4", "b.mp4"), "-filter_complex", "[0:v][x]overlay=0:0", out, output=out)
    refuse(*inputs("a.mp4", "b.mp4", "short.mp4"), "-filter_complex", g + "overlay=0:0", out,
           output=out, text="input 2 is not used")
    refuse(*inputs("a.mp4", "b.mp4"), "-filter_complex", "[0:v]hflip[x];[0:v]vflip[y];[x][y]hstack",
           out, output=out)
    refuse(*inputs("a.mp4", "b.mp4"), "-filter_complex", "[0:v]hflip[x];[x][1:v]hstack[y];[x][y]vstack",
           out, output=out)
    refuse(*inputs("a.mp4", "narrow.mp4"), "-filter_complex", g + "vstack", out, output=out,
           text="same width")
    refuse(*inputs("a.mp4", "flat.mp4"), "-filter_complex", g + "hstack", out, output=out,
           text="same height")
    refuse(*inputs("a.mp4", "small.mp4"), "-filter_complex", g + "concat=n=2:v=1:a=0", out,
           output=out, text="same size")
    refuse(*inputs("a.mp4", "b.mp4"), "-filter_complex", g + "concat=n=3:v=1:a=0", out, output=out)
    refuse(*inputs("a.mp4", "b.mp4"), "-filter_complex", g + "concat=n=1:v=1:a=0", out, output=out)
    refuse(*inputs("a.mp4", "b.mp4"), "-filter_complex", g + "concat=n=2:v=0:a=1", out, output=out)
    refuse(*inputs("a.mp4", "b.mp4"), "-filter_complex", g + "concat=n=2:v=1:a=2", out, output=out)
    refuse(*inputs("c1.mp4", "c2.mp4"), "-filter_complex",
           "[0:v][1:v][0:a][1:a]concat=n=2:v=1:a=1", out, output=out)
    refuse(*inputs("a.mp4", "c2.mp4"), "-filter_complex",
           "[0:v][0:a][1:v][1:a]concat=n=2:v=1:a=1", out, output=out, text="no audio")
    refuse(*inputs("c1.mp4", "one_mono.mp4"), "-filter_complex",
           "[0:v][0:a][1:v][1:a]concat=n=2:v=1:a=1", out, output=out, text="sample rate")
    refuse(*inputs("c1.mp4", "one_44.mp4"), "-filter_complex",
           "[0:v][0:a][1:v][1:a]concat=n=2:v=1:a=1", out, output=out, text="sample rate")
    refuse(*inputs("a.mp4", "b.mp4"), "-filter_complex", g + "overlay=10:10:format=rgb", out, output=out)
    refuse(*inputs("a.mp4", "b.mp4"), "-filter_complex", g + "overlay=10:10:eof_action=bogus", out,
           output=out)
    refuse(*inputs("a.mp4", "b.mp4"), "-filter_complex", g + "overlay=enable='gt(t,1)'", out, output=out)
    refuse(*inputs("a.mp4", "b.mp4"), "-filter_complex", g + "overlay=x=w:y=h", out, output=out)
    refuse(*inputs("a.mp4", "b.mp4"), "-filter_complex", g + "hstack=inputs=3", out, output=out)
    refuse(*inputs("a.mp4", "b.mp4"), "-filter_complex", g + "hstack=bogus=1", out, output=out)
    refuse(*inputs("a.mp4", "b.mp4"), "-filter_complex", g + "blend", out, output=out)
    refuse(*inputs("a.mp4", "b.mp4"), "-filter_complex", "[0:v]split[x][y];[x][y]hstack", out, output=out)
    refuse(*inputs("a.mp4", "b.mp4"), "-filter_complex", g + "hstack", "-map", "0:v", out, output=out)
    refuse(*inputs("a.mp4", "b.mp4"), "-filter_complex", g + "hstack[v]", "-map", "[w]", out, output=out)
    for option in (["-ss", "0.5"], ["-t", "1"], ["-vf", "hflip"], ["-vn"], ["-r", "10"],
                   ["-hls_time", "2"]):
        refuse(*inputs("a.mp4", "b.mp4"), "-filter_complex", g + "hstack", *option, out, output=out)
    refuse(*inputs("c1.mp4", "c2.mp4"), "-filter_complex", "[0:v][0:a][1:v][1:a]concat=n=2:v=1:a=1",
           "-af", "volume=2", out, output=out)
    refuse(*inputs("a.mp4", "ffv1.mkv"), "-filter_complex", g + "hstack", out, output=out,
           text="must be MP4")
    refuse(*inputs("a.mp4", "missing.mp4"), "-filter_complex", g + "hstack", out, output=out)
    refuse(*inputs("a.mp4", "b.mp4"), "-filter_complex", g + "hstack", "b.mp4")
    refuse(*inputs("a.mp4", "b.mp4"), "-filter_complex", g + "hstack", "out.wav")
    refuse(*inputs(*["tiny0.mp4"] * 17), "-filter_complex", "".join(f"[{i}:v]" for i in range(17))
           + "hstack=inputs=17", out, output=out)
    print("PASS wrong labels, unused inputs, mismatched geometry or audio, and unsupported options are refused")


def peak(args):
    """Peak resident memory in megabytes of one bmpeg run."""
    process = subprocess.Popen([binary, *args], env={**os.environ, "PATH": "/nonexistent"},
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
    _, status, usage = os.wait4(process.pid, 0)
    assert os.waitstatus_to_exitcode(status) == 0, (args, "failed")
    scale = 1 << 20 if sys.platform == "darwin" else 1 << 10
    return usage.ru_maxrss / scale


def memory():
    """Two long inputs must not be held in memory. Tripling their length may only add what the
    encoder's growing output adds (the whole output file is kept until it is written)."""
    results = {}
    for seconds in (12, 36):
        first, second = f"mem_a{seconds}.mp4", f"mem_b{seconds}.mp4"
        make(first, 0, size=(480, 272), rate=25, seconds=seconds)
        make(second, 1, size=(480, 272), rate=25, seconds=seconds)
        out = f"mem{seconds}.mp4"
        used = peak([*inputs(first, second), "-filter_complex", "[0:v][1:v]overlay=0:0", out])
        results[seconds] = (used, os.path.getsize(out) / (1 << 20))
        os.remove(out)
    # Holding every decoded frame of both inputs would add this much.
    held = (36 - 12) * (25 + 25) * 480 * 272 * 3 // 2 / (1 << 20)
    grown = results[36][0] - results[12][0]
    allowed = 20 + 3 * (results[36][1] - results[12][1])
    assert grown < allowed and grown < held / 4, ("memory grows with length", results,
                                                   "megabytes, would be", round(held))
    print(f"PASS peak memory {results[12][0]:.0f} MB for 12 s and {results[36][0]:.0f} MB for 36 s "
          f"of two inputs, where holding the frames would add {held:.0f} MB")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not os.path.isabs(sys.argv[1]):
        sys.exit("usage: multi_input.py /absolute/path/to/bmpeg")
    binary = sys.argv[1]
    only = os.environ.get("BMPEG_TEST_ONLY")
    failed = []
    with tempfile.TemporaryDirectory() as directory:
        os.chdir(directory)
        try:
            fixtures()
            print("PASS fixtures", flush=True)
            for test in (equal_rates, different_rates, different_lengths, different_sizes, many_inputs,
                         reordered, joins, sound_sync, refusals, memory):
                if only and only != test.__name__:
                    continue
                try:
                    test()
                except Exception:
                    failed.append(test.__name__)
                    print(f"FAIL {test.__name__}", flush=True)
                    traceback.print_exc()
        finally:
            os.chdir("/")
    if failed:
        sys.exit("failed: " + ", ".join(failed))
