"""Compares everyday command line options with FFmpeg: time windows, sizes, overwriting, messages, several outputs.

Usage: python3 tests/cli_options.py [path/to/bmpeg]
"""
import json
import os
import resource
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

binary = str(Path(sys.argv[1] if len(sys.argv) > 1 else "out/bmpeg").resolve())
work = tempfile.TemporaryDirectory(prefix="bmpeg-cli-")
os.chdir(work.name)
checks = 0


def ffmpeg(*args):
    return subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", "-xerror", *map(str, args)], timeout=300)


def bmpeg(*args, timeout=120, stdin=subprocess.DEVNULL):
    return subprocess.run([binary, *map(str, args)], env={**os.environ, "PATH": "/nonexistent"}, stdin=stdin,
                          capture_output=True, timeout=timeout)


def ok(*args):
    global checks
    run = bmpeg(*args)
    assert run.returncode == 0, (args, run.stderr)
    checks += 1
    return run


def refuse(*args, output=None, say=b""):
    global checks
    run = bmpeg(*args)
    assert run.returncode == 1, (args, run)
    assert b"bmpeg:" in run.stderr and say in run.stderr, (args, run.stderr)
    assert run.stdout == b"", args
    if output:
        assert not Path(output).exists(), (args, "left a file")
    checks += 1


def video(path):
    """Shown times of the pictures in seconds."""
    out = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                   "frame=pts_time", "-of", "json", path], timeout=300)
    return [float(f["pts_time"]) for f in json.loads(out)["frames"]]


def pictures(path):
    """How many pictures decode. AVI does not store shown times, so `video` cannot read them."""
    out = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames",
                                   "-show_entries", "stream=nb_read_frames", "-of", "json", path], timeout=300)
    return int(json.loads(out)["streams"][0]["nb_read_frames"])


def sound(path):
    """Seconds of decoded sound."""
    out = ffmpeg("-i", path, "-map", "0:a:0", "-f", "s16le", "-ac", "1", "-ar", "48000", "-")
    return len(out) / 96000


def size(path):
    out = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                   "stream=width,height", "-of", "csv=p=0", path], timeout=300)
    return out.decode().strip().rstrip(",")


def gray(path):
    """Mean brightness of every picture. The fixture gets brighter with time, so this tells when it was taken."""
    raw = ffmpeg("-i", path, "-map", "0:v:0", "-fps_mode", "passthrough", "-vf", "scale=16:16", "-pix_fmt", "gray", "-f", "rawvideo", "-")
    return [sum(raw[i:i + 256]) / 256 for i in range(0, len(raw), 256)]


def same(name, args, audio=True, slack=0.03, pictures=True):
    """Runs the same command with both programs and compares pictures, times and sound length."""
    ours, theirs = f"o_{name}.mp4", f"f_{name}.mp4"
    codec = [] if "copy" in args else ["-c:v", "h264"]
    ok(*args, *codec, ours)
    ffmpeg(*args, *(["-c:v", "libx264"] if codec else []), theirs)
    a, b = video(ours), video(theirs)
    assert len(a) == len(b), (name, len(a), len(b))
    for x, y in zip(a, b):
        assert abs(x - y) < 0.0025, (name, x, y)
    if pictures:
        for x, y in zip(gray(ours), gray(theirs)):
            assert abs(x - y) < 2, (name, "wrong picture", x, y)
    if audio:
        x, y = sound(ours), sound(theirs)
        assert abs(x - y) <= slack, (name, "sound", x, y)
    return ours


# Standalone help aliases must print the same usage text without an input.
ff_usage = ffmpeg("--help")
usage = ok("--help").stdout
assert usage.startswith(b"bmpeg ") and b"-allowed_media_types" in usage and b"anoisesrc" in usage
for alias in ("-h", "-help", "-?"):
    assert ff_usage and ffmpeg(alias) == ff_usage, alias
    result = ok(alias)
    assert result.stdout == usage and not result.stderr, alias


ffmpeg("-f", "lavfi", "-i", "color=gray:s=160x96:r=25:d=3,format=yuv420p,geq=lum='16+2.8*N':cb=128:cr=128",
       "-f", "lavfi", "-i", "sine=440:r=48000:d=3", "-c:v", "libx264", "-g", "25", "-bf", "2", "-c:a", "aac", "-ac", "2", "av.mp4")
ffmpeg("-f", "lavfi", "-i", "sine=880:r=48000:d=3", "a.wav")
ffmpeg("-f", "lavfi", "-i", "sine=880:r=48000:d=1", "-c:a", "aac", "short.m4a")

# Where the time options stand.
same("to", ["-i", "av.mp4", "-to", "1.2"])
same("ss_to", ["-i", "av.mp4", "-ss", "1", "-to", "2"])
same("in_ss_to", ["-ss", "1", "-to", "2", "-i", "av.mp4"])
same("in_ss_out_to", ["-ss", "1", "-i", "av.mp4", "-to", "1.4"])
same("both", ["-ss", "0.4", "-t", "2", "-i", "av.mp4", "-ss", "0.4", "-t", "1"])
same("input_ends", ["-t", "1", "-i", "av.mp4", "-ss", "0.4", "-t", "2"])
same("t_wins", ["-i", "av.mp4", "-ss", "1", "-t", "1.2", "-to", "1.4"])
same("slow_out", ["-i", "av.mp4", "-vf", "setpts=2*PTS", "-t", "2"], slack=0.05)
same("slow_ss", ["-i", "av.mp4", "-vf", "setpts=2*PTS", "-ss", "1", "-t", "2"], slack=0.05)
same("slow_in", ["-t", "1", "-i", "av.mp4", "-vf", "setpts=2*PTS"], slack=0.05)
same("one_input", ["-t", "1", "-i", "av.mp4", "-i", "a.wav", "-map", "0:v", "-map", "1:a", "-c:a", "aac"])
same("other_input", ["-i", "av.mp4", "-ss", "1", "-i", "a.wav", "-map", "0:v", "-map", "1:a", "-c:a", "aac"])

same("sseof", ["-sseof", "-1", "-i", "av.mp4"])
same("sseof_to", ["-sseof", "-1.4", "-to", "0.6", "-i", "av.mp4"])
same("sseof_early", ["-sseof", "-20", "-i", "av.mp4", "-t", "1"])
same("sseof_second", ["-i", "av.mp4", "-sseof", "-1", "-i", "a.wav", "-map", "0:v", "-map", "1:a", "-c:a", "aac"])

# A fade counts from the start of the file when -ss follows the inputs, and from the cut before them.
for name, args in [("fade_out", ["-i", "av.mp4", "-af", "afade=t=in:d=2", "-ss", "1", "-t", "1", "-vn"]),
                   ("fade_in", ["-ss", "1", "-t", "1", "-i", "av.mp4", "-af", "afade=t=in:d=2", "-vn"])]:
    ok(*args, f"o_{name}.wav")
    ffmpeg(*args, f"f_{name}.wav")
    levels = []
    for side in "of":
        raw = ffmpeg("-i", f"{side}_{name}.wav", "-ac", "1", "-f", "s16le", "-")
        pcm = memoryview(raw).cast("h")
        levels.append([max(map(abs, pcm[i:i + 4800])) for i in range(0, len(pcm) - 4799, 4800)])
    assert len(levels[0]) == len(levels[1]) == 10, (name, levels)
    assert all(abs(x - y) <= 60 for x, y in zip(*levels)), (name, levels)

# Ends: a number of pictures, or the shorter stream.
same("frames", ["-i", "av.mp4", "-frames:v", "10"])
same("vframes", ["-ss", "1", "-i", "av.mp4", "-vframes", "7"])
same("frames_an", ["-i", "av.mp4", "-frames:v", "12", "-an"], audio=False)
same("shortest", ["-i", "av.mp4", "-i", "short.m4a", "-map", "0:v", "-map", "1:a", "-c:a", "aac", "-shortest"], slack=0.05)
same("shortest_v", ["-t", "1", "-i", "av.mp4", "-i", "a.wav", "-map", "0:v", "-map", "1:a", "-c:a", "aac", "-shortest"], slack=0.05)

# AVI gets its sound after the pictures, and 10-bit HEVC goes to Y4M without an encoder. AVI takes no
# copied B pictures.
ffmpeg("-i", "av.mp4", "-c:v", "libx264", "-bf", "0", "-c:a", "copy", "flat.mp4")
for name, args in [("frames", ["-i", "av.mp4", "-frames:v", "10"]),
                   ("copied", ["-i", "flat.mp4", "-c:v", "copy", "-frames:v", "10"]),
                   ("shortest", ["-i", "av.mp4", "-i", "short.m4a", "-map", "0:v", "-map", "1:a", "-shortest"])]:
    for coding in ["pcm_s16le", "mp3"]:
        out = f"{name}_{coding}.avi"
        ok(*args, "-c:a", coding, out)
        ffmpeg(*args, "-c:a", coding, "ref_" + out)
        assert pictures(out) == pictures("ref_" + out), (out, pictures(out), pictures("ref_" + out))
        assert abs(sound(out) - sound("ref_" + out)) <= 0.06, (out, sound(out), sound("ref_" + out))
ffmpeg("-f", "lavfi", "-i", "testsrc2=s=192x128:r=25:d=1", "-pix_fmt", "yuv420p10le", "-c:v", "libx265",
       "-x265-params", "log-level=error", "deep.mp4")
ok("-i", "deep.mp4", "-frames:v", "7", "deep.y4m")
assert ffmpeg("-i", "deep.y4m", "-f", "md5", "-") == ffmpeg("-i", "deep.mp4", "-frames:v", "7", "-f", "md5", "-")

ok("-i", "av.mp4", "-c", "copy", "-frames:v", "10", "cf.mp4")
ffmpeg("-i", "av.mp4", "-c", "copy", "-frames:v", "10", "cf_ref.mp4")
assert video("cf.mp4") == video("cf_ref.mp4")
ok("-i", "av.mp4", "-i", "short.m4a", "-map", "0:v", "-map", "1:a", "-c", "copy", "-shortest", "cs.mp4")
assert 0.9 <= max(video("cs.mp4")) + 0.04 <= 1.06, video("cs.mp4")
assert sound("cs.mp4") <= max(video("cs.mp4")) + 0.04 + 0.025

# Sizes, pixel formats and other names of options.
assert size(same("size", ["-i", "av.mp4", "-s", "80x48"])) == "80,48"
assert size(same("size_name", ["-i", "av.mp4", "-t", "0.2", "-s", "vga"])) == "640,480"
assert size(same("size_after", ["-i", "av.mp4", "-t", "0.4", "-vf", "crop=80:48:0:0", "-s", "40x24"])) == "40,24"
ok("-i", "av.mp4", "-c", "copy", "-s", "80x48", "copy_size.mp4")
assert size("copy_size.mp4") == "160,96"
ok("-i", "av.mp4", "-t", "0.4", "-pix_fmt", "yuv420p", "pix.mp4")
want = None
for i, names in enumerate([["-c:v", "h264", "-c:a", "aac"], ["-vcodec", "libx264", "-acodec", "aac"],
                           ["-codec:v", "libx264", "-codec:a", "aac"], ["-c:v:0", "libx264", "-c:a:0", "aac"]]):
    ok("-i", "av.mp4", "-t", "0.4", *names, f"alias{i}.mp4")
    got = Path(f"alias{i}.mp4").read_bytes()
    want = want or got
    assert got == want, names
# Thread and queue counts change nothing in the file.
ok("-threads", "2", "-thread_queue_size", "512", "-i", "av.mp4", "-t", "0.4", "-c:a", "aac", "-threads", "auto",
   "-filter_threads", "1", "-max_muxing_queue_size", "1024", "threads.mp4")
assert Path("threads.mp4").read_bytes() == want
ok("-threads", "1", "-i", "av.mp4", "-c", "copy", "-hls_time", "1", "threads.m3u8")
refuse("-threads", "many", "-i", "av.mp4", "x.mp4", output="x.mp4", say=b"-threads")
ok("-i", "av.mp4", "-c", "copy", "-c:a", "aac", "-b:a", "96k", "mixed.mp4")


def picture_hashes(path):
    """Hashes of the decoded pictures, without their times."""
    out = ffmpeg("-i", path, "-map", "0:v", "-f", "framemd5", "-").decode()
    return [line.split(",")[-1] for line in out.splitlines() if not line.startswith("#")]


assert len(picture_hashes("av.mp4")) == 75
assert picture_hashes("mixed.mp4") == picture_hashes("av.mp4")

# Options that ask for what bmpeg does anyway change nothing in the file.
for i, options in enumerate([["-strict", "experimental"], ["-max_interleave_delta", "0"], ["-avoid_negative_ts", "auto"], ["-sc_threshold", "0"],
                             ["-map_metadata", "0", "-map_chapters", "0"], ["-tag:v", "avc1", "-level", "4.1"], ["-refs", "4"],
                             ["-flags", "+global_header"], ["-tune", "film"], ["-stats_period", "2"], ["-vsync", "auto"]]):
    ok("-probesize", "50M", "-analyzeduration", "50M", "-fflags", "+genpts", "-i", "av.mp4", "-t", "0.4", "-c:a", "aac", *options, f"idle{i}.mp4")
    assert Path(f"idle{i}.mp4").read_bytes() == want, options
for options, value in [("-strict", "loose"), ("-level", "9"), ("-refs", "17"), ("-tune", "loud"), ("-fps_mode", "often"),
                       ("-x264-params", "nal-hrd=cbr")]:
    refuse("-i", "av.mp4", options, value, "x.mp4", output="x.mp4")
# Settings for x264 are the same as the options they stand for.
ok("-i", "av.mp4", "-t", "1", "-an", "-crf", "30", "-x264-params", "keyint=10:bframes=0:no-cabac", "params.mp4")
ok("-i", "av.mp4", "-t", "1", "-an", "-crf", "30", "-g", "10", "-bf", "0", "-coder", "0", "options.mp4")
assert Path("params.mp4").read_bytes() == Path("options.mp4").read_bytes()
same("cfr", ["-i", "av.mp4", "-r", "30", "-fps_mode", "cfr"])
ok("-i", "av.mp4", "-t", "1", "-an", "-r", "30", "-vsync", "cfr", "vsync.mp4")
ok("-i", "av.mp4", "-t", "1", "-an", "-r", "30", "-fps_mode", "cfr", "mode.mp4")
assert Path("vsync.mp4").read_bytes() == Path("mode.mp4").read_bytes()
same("copyts", ["-copyts", "-i", "av.mp4"])
# Bitstream filters that a container needs are applied without being asked for.
ok("-i", "av.mp4", "-c", "copy", "-bsf:v", "h264_mp4toannexb", "annexb.ts")
assert picture_hashes("annexb.ts") == picture_hashes("av.mp4")
ok("-i", "annexb.ts", "-c", "copy", "-bsf:a", "aac_adtstoasc", "asc.mp4")
assert picture_hashes("asc.mp4") == picture_hashes("av.mp4")
# One command, two files.
ok("-i", "av.mp4", "-c", "copy", "-f", "tee", "[f=mpegts]tee.ts|tee.mp4")
assert picture_hashes("tee.ts") == picture_hashes("tee.mp4") == picture_hashes("av.mp4")
# One picture needs no `-frames:v 1`.
ok("-i", "av.mp4", "-frames:v", "1", "-update", "1", "one.png")
ok("-i", "one.png", "one.jpg")
assert size("one.jpg") == "160,96"

# Overwriting.
keep = Path("keep.mp4")
keep.write_bytes(b"keep me" * 1000000)
refuse("-i", "av.mp4", "-t", "0.4", keep, say=b"exists")
refuse("-n", "-i", "av.mp4", "-t", "0.4", keep, say=b"exists")
assert keep.read_bytes() == b"keep me" * 1000000
ok("-y", "-i", "av.mp4", "-t", "0.4", keep)
assert keep.read_bytes() == Path("pix.mp4").read_bytes(), "old bytes were left behind"
ok("-i", "av.mp4", "-t", "0.4", keep, "-y")
refuse("-y", "-n", "-i", "av.mp4", "new.mp4", output="new.mp4")
before = Path("av.mp4").read_bytes()
os.symlink("av.mp4", "link.mp4")
os.link("av.mp4", "hard.mp4")
for name in ["av.mp4", "./av.mp4", "link.mp4", "hard.mp4"]:
    refuse("-y", "-i", "av.mp4", "-c", "copy", name, say=b"same file")
    assert Path("av.mp4").read_bytes() == before
os.mkdir("dir.mp4")
refuse("-y", "-i", "av.mp4", "dir.mp4")
for name in ["over.mkv", "over.wav", "over.png", "over.gif", "over.webm"]:
    extra = ["-an"] if name.endswith("webm") else []
    ok("-i", "av.mp4", "-t", "0.4", *(["-frames:v", "1"] if name.endswith("png") else []), *extra, name)
    first = Path(name).read_bytes()
    Path(name).write_bytes(first + b"x" * 100000)
    ok("-y", "-i", "av.mp4", "-t", "0.4", *(["-frames:v", "1"] if name.endswith("png") else []), *extra, name)
    assert Path(name).read_bytes() == first, name

# Messages.
assert ok("-i", "av.mp4", "-t", "0.2", "loud.mp4").stderr
for i, level in enumerate(["error", "warning", "quiet", "16", "repeat+level+fatal"]):
    assert ok("-hide_banner", "-nostdin", "-nostats", "-loglevel", level, "-i", "av.mp4", "-t", "0.2", f"q{i}.mp4").stderr == b"", level
assert ok("-v", "info", "-stats", "-i", "av.mp4", "-t", "0.2", "info.mp4").stderr
assert bmpeg("-v", "error", "-i", "none.mp4", "x.mp4").stderr.startswith(b"bmpeg: ")
hidden = bmpeg("-v", "quiet", "-i", "none.mp4", "x.mp4")
assert hidden.returncode == 1 and hidden.stderr == b""
refuse("-v", "loud", "-i", "av.mp4", "x.mp4", output="x.mp4", say=b"-loglevel")

# Several outputs, each with its own options.
ok("-i", "av.mp4", "-c", "copy", "m.mkv", "-vn", "m.wav", "-t", "0.4", "-s", "80x48", "m.mp4")
ffmpeg("-i", "av.mp4", "-vn", "m_ref.wav")
assert picture_hashes("m.mkv") == picture_hashes("av.mp4")
assert abs(sound("m.wav") - sound("m_ref.wav")) < 0.001
assert len(video("m.mp4")) == 10 and size("m.mp4") == "80,48"
refuse("-i", "av.mp4", "n.mkv", "-vn", "n.mkv", output="n.mkv", say=b"twice")
# Several outputs are written sequentially. Check aliases before creating the first file.
os.symlink(".", "alias-dir", target_is_directory=True)
for other in ("./new.mp4", "alias-dir/new.mp4", "dir.mp4/../new.mp4"):
    refuse("-y", "-i", "av.mp4", "-c", "copy", "-fs", "32k", "new.mp4", "-c", "copy", other,
           output="new.mp4", say=b"twice")
    refuse("-y", "-progress", other, "-i", "av.mp4", "-c", "copy", "new.mp4",
           output="new.mp4", say=b"-progress")
Path("keep-a.mp4").write_bytes(b"unchanged")
os.link("keep-a.mp4", "keep-b.mp4")
refuse("-y", "-i", "av.mp4", "-c", "copy", "keep-a.mp4", "-c", "copy", "keep-b.mp4", say=b"twice")
assert Path("keep-a.mp4").read_bytes() == b"unchanged"
refuse("-i", "av.mp4", "n.mkv", "-crf", "99", "n.mp4", output="n.mkv")
refuse("-i", "av.mp4", "n.mkv", keep, output="n.mkv", say=b"exists")
refuse("-i", "-", "n.mkv", "-vn", "n.wav", output="n.mkv", say=b"standard input")
refuse("-i", "av.mp4", "n.mkv", "-t", "1", output="n.mkv", say=b"after the last output")

# Refusals.
for args in [["-to", "0"], ["-ss", "2", "-to", "1"], ["-to", "1", "-to", "2"], ["-ss", "1", "-ss", "2"], ["-s", "0x48"],
             ["-s", "80"], ["-s", "99999x10"], ["-s", "axb"], ["-pix_fmt", "yuv444p"], ["-ss", "50"], ["-vf", "setpts=2*PTS", "-ss", "50"],
             ["-frames:v", "0"], ["-to"], ["-y", "-to", ""]]:
    refuse("-i", "av.mp4", *args, "bad.mp4", output="bad.mp4")
refuse("-ss", "2", "-to", "1", "-i", "av.mp4", "bad.mp4", output="bad.mp4")
refuse("-t", "1", "-i", "av.mp4", "-ss", "1", "bad.mp4", output="bad.mp4")
refuse("-sseof", "1", "-i", "av.mp4", "bad.mp4", output="bad.mp4", say=b"negative")
refuse("-i", "av.mp4", "-sseof", "-1", "bad.mp4", output="bad.mp4", say=b"-sseof")
refuse("-sseof", "-1", "-i", "http://127.0.0.1:1/a.mp4", "bad.mp4", output="bad.mp4", say=b"local input")
refuse("-sseof", "-1", "-i", "-", "bad.mp4", output="bad.mp4", say=b"standard input is empty")
refuse("-s", "80x48", "-i", "av.mp4", "bad.mp4", output="bad.mp4")
refuse("-i", "av.mp4", "-ss", "18446744073709551615", "bad.mp4", output="bad.mp4")
refuse("-ss", "999999999", "-i", "av.mp4", "-ss", "999999999", "bad.mp4", output="bad.mp4")

# Options for pictures do nothing for a video, so they are refused.
for key, value in [("-framerate", "10"), ("-loop", "1"), ("-loop", "0"), ("-start_number", "3")]:
    refuse(key, value, "-i", "av.mp4", "bad.mp4", output="bad.mp4", say=b"pictures only")
refuse("-i", "av.mp4", "-q:v", "3", "bad.mp4", output="bad.mp4", say=b"JPEG output only")
refuse("-i", "av.mp4", "-c", "copy", "-q:v", "3", "bad.mp4", output="bad.mp4", say=b"JPEG output only")
refuse("-i", "av.mp4", "-i", "av.mp4", "-filter_complex", "[0:v][1:v]hstack[v]", "-map", "[v]", "-q:v", "3", "bad.mp4",
       output="bad.mp4", say=b"JPEG output only")

# A bare HEVC stream runs at the rate it gives itself.
for rate in ["24", "30000/1001", "50"]:
    name = "hevc" + rate.split("/")[0]
    ffmpeg("-f", "lavfi", "-i", f"color=gray:s=160x96:r={rate}:d=1,format=yuv420p,geq=lum='16+2.8*N':cb=128:cr=128",
           "-c:v", "libx265", "-x265-params", "log-level=error", f"{name}.hevc")
    assert abs(video(same(name, ["-i", f"{name}.hevc"], audio=False))[-1] - (1 - 1 / eval(rate))) < 0.05, rate


# Copies between containers take the same general options as conversions.
ffmpeg("-i", "av.mp4", "-c", "copy", "carry.mkv")
ffmpeg("-i", "av.mp4", "-c", "copy", "carry.ts")
for source in ["carry.mkv", "carry.ts"]:
    for target in ["carried.mkv", "carried.ts", "carried.mp4"]:
        if Path(target).exists():
            os.remove(target)
        ok("-i", source, "-c", "copy", target)
        first = Path(target).read_bytes()
        assert len(picture_hashes(target)) == len(picture_hashes(source)), (source, target)
        refuse("-i", source, "-c", "copy", target)
        assert Path(target).read_bytes() == first, (source, target, "a refused copy changed the file")
        Path(target).write_bytes(b"old")
        run = ok("-y", "-loglevel", "error", "-i", source, "-c", "copy", target)
        assert Path(target).read_bytes() == first, (source, target, "-y wrote something else")
        assert run.stderr == b"", (source, target, run.stderr)
    held = Path(source).read_bytes()
    refuse("-y", "-i", source, "-c", "copy", source, say=b"same file")
    assert Path(source).read_bytes() == held, (source, "the input was changed")
    ok("-i", source, "-c", "copy", "two.mkv", "-c", "copy", "two.ts", "-y")
    for target in ["two.mkv", "two.ts"]:
        assert len(picture_hashes(target)) == len(picture_hashes(source)), (source, target)


def full_disk():
    """Lets every file grow to 1000 bytes only."""
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (1000, 1000))


# An output that cannot be written whole is not left behind.
for args in [["-i", "a.wav", "cut.wav"], ["-y", "-i", "a.wav", "cut.wav"], ["-i", "av.mp4", "-c:v", "h264", "cut.mp4"]]:
    run = subprocess.run([binary, *args], capture_output=True, timeout=120, preexec_fn=full_disk)
    assert run.returncode == 1 and run.stderr, (args, run)
    assert not Path(args[-1]).exists(), (args, "a partial file was left")
    checks += 1
# A device is not a partial file.
os.symlink("/dev/full", "full.wav")
run = subprocess.run([binary, "-y", "-i", "a.wav", "full.wav"], capture_output=True, timeout=120)
assert run.returncode == 1 and os.path.islink("full.wav"), run
checks += 1

print(f"ok: {checks} command line checks")
