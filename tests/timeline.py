"""Check --probe, -ss/-t and MP4 files over 256 MiB against FFmpeg.

Usage: timeline.py BMPEG

Every expectation is checked against FFmpeg before bmpeg runs. All pictures are test patterns
or noise and all sound is silence. Set BMPEG_TEST_LARGE=1 to add a file with more than 256 MiB
of real packets. It writes about 600 MB to the temporary directory and fails if less than
1.5 GB is free there.
"""
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import traceback
import wave
from fractions import Fraction
from pathlib import Path

LIMIT = 256 * 1024 * 1024
WIDTH, HEIGHT = 160, 96
FRAME = WIDTH * HEIGHT * 3 // 2

# Name, frame rate, frames, H.264 profile, audio rate, audio channels.
CLIPS = [("high.mp4", Fraction(25), 60, "high", 48000, 2),
         ("main.mp4", Fraction(30000, 1001), 72, "main", 44100, 1)]

# Source, -ss, -t, first expected frame, expected frame count.
# When -ss falls between two frames, FFmpeg's last frame can depend on whether -ss comes before or
# after -i. video_fixtures() checks that each case here gives the same frames both ways, and that
# they are the frames shown from -ss up to but not including -ss plus -t.
CUTS = [
    ("high.mp4", "0.16", "0.4", 4, 10),
    ("high.mp4", "1.32", "0.2", 33, 5),
    ("high.mp4", "00:00:01.16", "00:00:00.28", 29, 7),
    ("high.mp4", "0:01.5", None, 38, 22),      # between two frames, through the end
    ("high.mp4", "0.51", "0.48", 13, 12),      # between two frames, with a duration
    ("high.mp4", None, "0.36", 0, 9),
    ("high.mp4", "0.96", "0.04", 24, 1),       # exactly one keyframe
    ("high.mp4", "2.2", "9", 55, 5),           # duration runs past the end
    ("main.mp4", "1", "0.5", 30, 15),
    ("main.mp4", "00:01.7", "0:00.3", 51, 9),
]

# Source, -ss, -t, expected seconds. Every source holds two seconds of sound.
SOUNDS = [
    ("high.mp4", None, None, "2"),
    ("high.mp4", "0.5", "1.25", "1.25"),
    ("high.mp4", "00:00:00.123", "00:00:00.001", "0.001"),
    ("high.mp4", "1.5", None, "0.5"),
    ("high.mp4", None, "0:01.01", "1.01"),
    ("high.mp4", "1.75", "9", "0.25"),
    ("main.mp4", "0.25", "0.75", "0.75"),
    ("main.mp4", "0:01.9", None, "0.1"),
    ("main.mp4", "0.3333", "0.3333", "0.3333"),  # not a whole number of samples
]

# FFmpeg refuses all of these as well.
BAD_TIMES = ["abc", "1.2.3", "1x", "1:2:3:4", "1:", "0:61", "1,5", "nan"]


def command(*args):
    return subprocess.check_output(args, timeout=300)


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", "-xerror", *args)


def bmpeg(*args, timeout=60):
    # FFmpeg must not be reachable from the program under test.
    return subprocess.run([binary, *args], env={**os.environ, "PATH": "/nonexistent"},
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)


def convert(*args, timeout=60):
    result = bmpeg(*args, timeout=timeout)
    assert result.returncode == 0, (args, result.returncode, result.stderr)
    assert Path(args[-1]).is_file(), (args, "no output file")


def refuse(*args, output=None):
    result = bmpeg(*args)
    assert result.returncode == 1, (args, "should be refused", result.returncode, result.stderr)
    assert b"bmpeg:" in result.stderr, (args, result.stderr)
    assert not result.stdout, (args, "printed output", result.stdout[:200])
    if output:
        assert not Path(output).exists(), (args, "left an output file")


def time_options(start, duration):
    return [*(["-ss", start] if start else []), *(["-t", duration] if duration else [])]


def seconds(text):
    total = Fraction(0)
    for part in (text or "0").split(":"):
        total = total * 60 + Fraction(part)
    return total


def pixels(path, *options, before=()):
    return ffmpeg(*before, "-i", path, *options, "-map", "0:v", "-fps_mode", "passthrough",
                  "-pix_fmt", "yuv420p", "-f", "rawvideo", "-")


def packets(path, selector):
    data = command("ffprobe", "-v", "error", "-select_streams", selector, "-show_entries",
                   "packet=pts_time,size,flags,data_hash", "-show_data_hash", "sha256", "-of", "json", path)
    return json.loads(data).get("packets", [])


def shown(path):
    return sorted(float(p["pts_time"]) for p in packets(path, "v"))


def same_pixels(actual, expected, size, label):
    if actual == expected:
        return
    count = min(len(actual), len(expected)) // size
    wrong = next((i for i in range(count) if actual[i*size:(i+1)*size] != expected[i*size:(i+1)*size]), None)
    raise AssertionError((label, f"{len(actual) / size:g} frames, expected {len(expected) / size:g}",
                          f"first wrong frame: {wrong}"))


def same_packets(source, target):
    """Same payloads in the same order at the same times, in both tracks."""
    for selector in ("v", "a"):
        before, after = packets(source, selector), packets(target, selector)
        assert before, (source, selector, "fixture has no packets")
        assert len(before) == len(after), (target, selector, len(after), "packets, expected", len(before))
        for i, (a, b) in enumerate(zip(before, after)):
            assert (a["size"], a["data_hash"]) == (b["size"], b["data_hash"]), (target, selector, i, "payload")
            assert abs(float(a["pts_time"]) - float(b["pts_time"])) <= .0011, (target, selector, i, a, b)
            assert ("K" in a["flags"]) == ("K" in b["flags"]), (target, selector, i, "keyframe flag")


def boxes(data):
    """Top-level MP4 boxes as (kind, start, end)."""
    at, out = 0, []
    while at < len(data):
        size, kind = struct.unpack_from(">I4s", data, at)
        assert 8 <= size <= len(data) - at, "fixture needs plain 32-bit box sizes"
        out.append((kind, at, at + size))
        at += size
    return out


# Fixtures. Nothing here runs bmpeg.

def video_fixtures():
    starts = set()
    for name, rate, frames, profile, sound_rate, channels in CLIPS:
        layout = {1: "mono", 2: "stereo"}[channels]
        ffmpeg("-f", "lavfi", "-i", f"testsrc2=size={WIDTH}x{HEIGHT}:rate={rate}",
               "-f", "lavfi", "-i", f"anullsrc=r={sound_rate}:cl={layout}:d=2",
               "-frames:v", str(frames), "-c:v", "libx264", "-profile:v", profile, "-pix_fmt", "yuv420p",
               "-x264-params", "threads=1:keyint=24:min-keyint=24:scenecut=0:bframes=3:b-adapt=0:ref=3",
               "-c:a", "aac", name)
        whole = pixels(name)
        pictures = [whole[i:i + FRAME] for i in range(0, len(whole), FRAME)]
        assert len(pictures) == len(set(pictures)) == frames, (name, "frames must all differ")
        times = [float(p["pts_time"]) for p in packets(name, "v")]
        assert times != sorted(times), (name, "needs reordered pictures")
        assert all(abs(t - i / rate) < .0001 for i, t in enumerate(sorted(times))), name
        types = command("ffprobe", "-v", "error", "-select_streams", "v", "-show_entries",
                        "frame=pict_type", "-of", "json", name)
        types = [f["pict_type"] for f in json.loads(types)["frames"]]
        starts |= {types[first] for source, _, _, first, _ in CUTS if source == name}

        for source, start, duration, first, count in CUTS:
            if source != name:
                continue
            label = (name, start, duration)
            expected = b"".join(pictures[first:first + count])
            options = time_options(start, duration)
            same_pixels(pixels(name, *options), expected, FRAME, label)
            same_pixels(pixels(name, before=options), expected, FRAME, (label, "options before -i"))
            begin = seconds(start)
            end = begin + seconds(duration) if duration else 10**9
            window = [i for i in range(frames) if begin <= i / rate < end]
            assert window == list(range(first, first + count)), (label, "ambiguous case", window)
    assert starts == {"I", "P", "B"}, ("cuts must start on every picture type", starts)


def sound_fixtures():
    formats = {clip[0]: clip[4:] for clip in CLIPS}
    for source, start, duration, length in SOUNDS:
        rate, channels = formats[source]
        data = ffmpeg("-i", source, *time_options(start, duration), "-map", "0:a", "-f", "s16le", "-")
        assert not any(data), (source, "must be silent")
        samples = len(data) // (2 * channels)
        # At the end of the track FFmpeg also returns the padding in the last AAC packet.
        spare = 1024 if not duration or seconds(start) + seconds(duration) > 2 else 1
        assert -1 <= samples - Fraction(length) * rate <= spare, (source, start, duration, samples)


def other_fixtures():
    ffmpeg("-i", "high.mp4", "-vn", "-c", "copy", "track.m4a")
    ffmpeg("-i", "high.mp4", "-vn", "-t", "1.5", "sound.wav")
    ffmpeg("-i", "main.mp4", "-vn", "-t", "0.5", "-sample_fmt", "s16", "sound.flac")
    ffmpeg("-i", "high.mp4", "-an", "-frames:v", "10", "raw.y4m")
    ffmpeg("-i", "high.mp4", "-an", "-frames:v", "10", "-c:v", "ffv1", "-level", "3", "-g", "1",
           "-slicecrc", "1", "archive.mkv")
    for text in BAD_TIMES:
        result = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", "high.mp4", "-ss", text,
                                 "-f", "null", "-"], capture_output=True, timeout=60)
        assert result.returncode, (text, "FFmpeg accepts this time")


def sparse_fixtures():
    """Pad a small MP4 past 256 MiB with a hole that takes no disk space."""
    data = Path("high.mp4").read_bytes()
    layout = {kind: (start, end) for kind, start, end in boxes(data)}
    media, index = layout[b"mdat"][0], layout[b"moov"]
    assert media < index[0], "fixture needs its index after the media"
    room = LIMIT + 16 * 1024 * 1024
    padding = struct.pack(">I4s", room, b"free")

    # Unused space after everything. All offsets stay the same.
    with open("tail.mp4", "wb") as f:
        f.write(data + padding)
        f.truncate(len(data) + room)

    # Unused space in front of the media, so the packets and the index lie past 256 MiB.
    moved = bytearray(data)
    tables, at = 0, index[0]
    while (at := moved.find(b"stco", at, index[1])) >= 0:
        count = struct.unpack_from(">I", moved, at + 8)[0]
        for i in range(count):
            place = at + 12 + i * 4
            struct.pack_into(">I", moved, place, struct.unpack_from(">I", moved, place)[0] + room)
        tables += 1
        at += 12 + count * 4
    assert tables == 2, (tables, "chunk tables, expected one per track")
    with open("front.mp4", "wb") as f:
        f.write(moved[:media] + padding)
        f.seek(media + room)
        f.write(moved[media:])

    for name in ("tail.mp4", "front.mp4"):
        info = os.stat(name)
        assert info.st_size > LIMIT and info.st_blocks * 512 < 32 * 1024 * 1024, (name, "is not sparse")
        same_packets("high.mp4", name)


# Tests.

def probe():
    common = ["index", "codec_name", "codec_type"]
    picture = ["width", "height", "pix_fmt", "r_frame_rate"]
    sound = ["sample_rate", "channels"]
    counted = ["nb_frames"]
    timed = ["start_time", "duration"]
    for source, expected in [
        ("high.mp4", [picture + counted + timed, sound + counted + timed]),
        ("main.mp4", [picture + counted + timed, sound + counted + timed]),
        ("track.m4a", [sound + counted + timed]),
        ("sound.wav", [sound + ["duration"]]),
        ("sound.flac", [sound + ["duration"]]),
        ("raw.y4m", [picture]),
        ("archive.mkv", [picture]),
    ]:
        before = Path(source).read_bytes()
        result = bmpeg("--probe", source)
        assert result.returncode == 0, (source, result.returncode, result.stderr)
        document = json.loads(result.stdout)
        assert Path(source).read_bytes() == before, (source, "changed by --probe")
        reference = json.loads(command("ffprobe", "-v", "error", "-show_streams", "-of", "json", source))
        assert isinstance(document, dict) and isinstance(document.get("streams"), list), (source, document)
        assert len(document["streams"]) == len(reference["streams"]) == len(expected), (source, document)
        for ours, theirs, fields in zip(document["streams"], reference["streams"], expected):
            for key in common + fields:
                assert key in theirs, (source, key, "missing from ffprobe, fix this test")
                assert key in ours, (source, key, "missing", ours)
                a, b = ours[key], theirs[key]
                if key in timed:
                    # AAC durations may or may not count the padding of the last packet.
                    slack = 1024 / int(theirs["sample_rate"]) if theirs["codec_name"] == "aac" else 0
                    same = abs(float(a) - float(b)) <= slack + .0011
                else:
                    # ffprobe writes some numbers as strings.
                    same = str(a) == str(b)
                assert same, (source, key, a, "expected", b)
    print("PASS --probe streams match ffprobe for MP4, M4A, WAV, FLAC, Y4M and MKV")


def cut_video():
    rates = {clip[0]: clip[1] for clip in CLIPS}
    sources = {name: pixels(name) for name in rates}

    def check(target, source, start, first, count):
        label = (target, source, start)
        same_pixels(pixels(target), sources[source][first * FRAME:(first + count) * FRAME], FRAME, label)
        # The cut starts the new clock, so a frame shown later than -ss does not begin at zero.
        wanted = [float(i / rates[source] - seconds(start)) for i in range(first, first + count)]
        times = shown(target)
        assert len(times) == count and max(abs(a - b) for a, b in zip(times, wanted)) <= .0011, (
            label, times[:3], "expected", wanted[:3])

    for i, (source, start, duration, first, count) in enumerate(CUTS):
        target = f"cut{i}.mp4"
        convert("-i", source, *time_options(start, duration), "-an", "-qp", "0", target)
        assert not packets(target, "a"), target
        check(target, source, start, first, count)

    source, start, duration, first, count = CUTS[1]
    convert(*time_options(start, duration), "-i", source, "-an", "-qp", "0", "before.mp4")
    check("before.mp4", source, start, first, count)

    # Break the first GOP. A later cut must start decoding at the next IDR.
    data = bytearray(Path("high.mp4").read_bytes())
    position = int(command("ffprobe", "-v", "error", "-select_streams", "v", "-read_intervals",
                           "%+#1", "-show_entries", "packet=pos", "-of", "csv=p=0", "high.mp4").strip())
    # Keep lengths valid so the demuxer can parse the container. Corrupt only
    # slice data, skipping e.g. encoder info preceding the first IDR.
    end = position + int(packets("high.mp4", "v")[0]["size"])
    while position + 5 <= end:
        length = int.from_bytes(data[position:position + 4], "big")
        assert 1 <= length <= end - position - 4
        if data[position + 4] & 31 == 5:
            data[position + 5:position + 4 + length] = bytes(length - 1)
            break
        position += 4 + length
    else:
        raise AssertionError("expected IDR in first packet")
    Path("bad-first.mp4").write_bytes(data)
    refuse("-i", "bad-first.mp4", "-an", "broken.mp4", output="broken.mp4")
    convert("-i", "bad-first.mp4", "-ss", "1.32", "-t", "0.2", "-an", "-qp", "0", "seek.mp4")
    check("seek.mp4", "high.mp4", "1.32", 33, 5)
    print("PASS late seek skips a damaged first GOP")

    # Sound has to be cut along with the picture. Allow for whole AAC packets at both ends.
    convert("-i", "high.mp4", "-ss", "0.2", "-t", "0.4", "-c:a", "aac", "-qp", "0", "both.mp4")
    check("both.mp4", "high.mp4", "0.2", 5, 10)
    pcm = ffmpeg("-i", "both.mp4", "-map", "0:a", "-f", "s16le", "-")
    samples = len(pcm) // 4
    assert abs(samples - 19200) <= 2048, ("both.mp4", samples, "samples, expected about 19200")
    print(f"PASS {len(CUTS) + 2} lossless -ss/-t cuts, every pixel and timestamp, starting on I, P and B pictures")


def cut_sound():
    formats = {clip[0]: clip[4:] for clip in CLIPS}
    for i, (source, start, duration, length) in enumerate(SOUNDS):
        rate, channels = formats[source]
        target = f"sound{i}.wav"
        convert("-i", source, *time_options(start, duration), "-vn", target)
        with wave.open(target, "rb") as f:
            assert f.getparams()[:3] == (channels, 2, rate), (target, f.getparams())
            count = f.getnframes()
            data = f.readframes(count)
        assert len(data) == count * channels * 2 and not any(data), (target, "damaged or not silent")
        wanted = Fraction(length) * rate
        slack = 0 if wanted.denominator == 1 else 1
        assert abs(count - wanted) <= slack, (source, start, duration, count, "samples, expected", float(wanted))
    print(f"PASS {len(SOUNDS)} WAV cuts, exact sample counts at 44.1 and 48 kHz")


def sparse_copy():
    for name in ("tail.mp4", "front.mp4"):
        streams = json.loads(bmpeg("--probe", name).stdout)["streams"]
        assert streams == json.loads(bmpeg("--probe", "high.mp4").stdout)["streams"]
        target = "copy-" + name
        convert("-i", name, "-c", "copy", target, timeout=120)
        same_packets("high.mp4", target)
        same_pixels(pixels(target), pixels("high.mp4"), FRAME, target)
        size, small = os.path.getsize(target), os.path.getsize("high.mp4")
        assert size < 2 * small, (target, size, "bytes, unused space was copied")
    print("PASS stream copy of sparse MP4s over 256 MiB, packets before and after the limit")


def large_copy():
    """More than 256 MiB of real packets, all of them different."""
    free = shutil.disk_usage(".").free
    assert free > 1.5e9, f"only {free / 1e9:.1f} GB free, not enough room for this test"
    width, height, rate, length = 1280, 720, 25, 6
    ffmpeg("-f", "lavfi", "-i", f"color=gray:size={width}x{height}:rate={rate},noise=alls=100:allf=t",
           "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", str(length), "-c:v", "libx264",
           "-preset", "ultrafast", "-profile:v", "baseline", "-pix_fmt", "yuv420p", "-qp", "4",
           "-g", str(rate), "-c:a", "aac", "large.mp4")
    video = packets("large.mp4", "v")
    assert sum(int(p["size"]) for p in video) > LIMIT, "fixture is too small"
    assert len({p["data_hash"] for p in video}) == len(video) == length * rate
    convert("-i", "large.mp4", "-c", "copy", "large-copy.mp4", timeout=300)
    same_packets("large.mp4", "large-copy.mp4")
    os.remove("large-copy.mp4")
    # The last two pictures, which sit past the old limit and depend on earlier ones.
    convert("-i", "large.mp4", "-ss", "5.92", "-an", "-qp", "0", "large-cut.mp4", timeout=300)
    expected = pixels("large.mp4", "-ss", "5.92")
    size = width * height * 3 // 2
    assert len(expected) == 2 * size
    same_pixels(pixels("large-cut.mp4"), expected, size, "large-cut.mp4")
    os.remove("large.mp4")
    print("PASS stream copy and a late cut with more than 256 MiB of real packets")


def errors():
    out = "bad.mp4"
    for text in BAD_TIMES + ["", "-1", "--1", "99999999999999999999"]:
        for key in ("-ss", "-t"):
            refuse("-i", "high.mp4", key, text, "-an", "-qp", "0", out, output=out)
    for args in [
        ("-t", "0"),                          # nothing to write
        ("-ss", "2.4"), ("-ss", "1:00:00"),   # at and past the end
        ("-ss", "1", "-ss", "1"), ("-t", "1", "-t", "1"),
        ("-ss",), ("-t",),                    # the output name becomes the value
    ]:
        refuse("-i", "high.mp4", "-an", *args, out, output=out)
    refuse("-i", "high.mp4", "-ss", "2", "-vn", "bad.wav", output="bad.wav")
    refuse("-i", "high.mp4", "-t", "0", "-vn", "bad.wav", output="bad.wav")

    Path("keep.mp4").write_bytes(b"existing")
    refuse("-i", "high.mp4", "-ss", "1", "-t", "0.2", "-an", "keep.mp4")
    assert Path("keep.mp4").read_bytes() == b"existing", "overwrote a file"

    Path("noise.mp4").write_bytes(b"this is not a media file")
    Path("empty.mp4").write_bytes(b"")
    Path("short.mp4").write_bytes(Path("high.mp4").read_bytes()[:-1])
    Path("folder.mp4").mkdir()
    for path in ["noise.mp4", "empty.mp4", "short.mp4", "folder.mp4", "missing.mp4"]:
        refuse("--probe", path)
    refuse("--probe")
    refuse("--probe", "high.mp4", "main.mp4")

    # A sparse file must still be checked. Its index points past the end of the file.
    size = os.path.getsize("front.mp4")
    Path("front.mp4").rename("cut-off.mp4")
    os.truncate("cut-off.mp4", size - 1)
    refuse("-i", "cut-off.mp4", "-c", "copy", out, output=out)
    print("PASS invalid times, empty cuts, repeated options, existing files and damaged inputs")


if len(sys.argv) != 2:
    sys.exit(__doc__)
binary = Path(sys.argv[1]).resolve()
large = os.environ.get("BMPEG_TEST_LARGE") == "1"
failed = []
with tempfile.TemporaryDirectory() as tmp:
    os.chdir(tmp)
    try:
        for make in (video_fixtures, sound_fixtures, other_fixtures, sparse_fixtures):
            make()
        print("PASS fixtures and expected results agree with FFmpeg", flush=True)
        if not binary.is_file():
            sys.exit(f"no bmpeg at {binary}")
        # errors() damages a shared fixture, so it goes last.
        for test in (probe, cut_video, cut_sound, sparse_copy, *([large_copy] if large else []), errors):
            try:
                test()
            except Exception:
                failed.append(test.__name__)
                print(f"FAIL {test.__name__}", flush=True)
                traceback.print_exc()
    finally:
        os.chdir("/")
if not large:
    print("SKIP large_copy, set BMPEG_TEST_LARGE=1 to run it")
if failed:
    sys.exit("failed: " + ", ".join(failed))
