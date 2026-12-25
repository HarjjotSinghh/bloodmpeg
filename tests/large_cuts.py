"""Check lossless cuts (-ss, -t, -c copy) of MP4 and FFV1 Matroska files over 256 MiB against FFmpeg.

Usage: large_cuts.py BMPEG

FFmpeg makes a small clip and cuts it. bmpeg then cuts the same clip three ways: the plain file,
a copy that a hole of 288 MiB has pushed past the 256 MiB limit, and a copy that a hole of 4 GiB
and 16 MiB has pushed past 32-bit offsets. The holes are sparse, so they take no disk space and
bmpeg must never read them. Every packet, time and refusal must come out the same for all three
files, and the cuts must agree with FFmpeg's wherever the two are meant to agree. The NOTE lines
that the run prints list where bmpeg differs from FFmpeg on purpose. bmpeg runs with an empty
PATH, so it cannot call FFmpeg.

Set BMPEG_TEST_LARGE=1 to add a file with more than 256 MiB of real packets. It writes about
600 MB to the temporary directory and fails if less than 1.5 GB is free there.
"""
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

MIB = 1024 * 1024
LIMIT = 256 * MIB
# Every file in a group is the same clip with this much unused space in front of its media.
ROOMS = {"256MiB": LIMIT + 16 * MIB, "4GiB": 4096 * MIB + 16 * MIB}
# A cut may use far less memory than the file is long. The limit is half of the in-memory limit.
MEMORY_CEILING = 128 * MIB

WIDTH, HEIGHT = 160, 96
RATE = 25
FRAMES = 60
SOUND_RATE = 48000
SOUND_SECONDS = 2
PACKETS_PER_SECOND = SOUND_RATE / 1024

SOURCE = "src.mp4"
# Where bmpeg differs from FFmpeg on purpose, printed at the end.
NOTES = []


def note(text):
    if text not in NOTES:
        NOTES.append(text)


def command(*args):
    return subprocess.check_output([str(a) for a in args], timeout=300, stdin=subprocess.DEVNULL)


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", "-xerror", *args)


def bmpeg(*args, timeout=120):
    # FFmpeg must not be reachable from the program under test.
    return subprocess.run([str(binary), *map(str, args)], env={**os.environ, "PATH": "/nonexistent"},
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)


def accept(*args, **options):
    result = bmpeg(*args, **options)
    assert result.returncode == 0, (args, result.returncode, result.stderr.decode(errors="replace")[-1000:])
    assert Path(args[-1]).is_file(), (args, "no output file")
    return result


def measured(*args):
    """Runs bmpeg and returns its exit code, standard error and peak memory in bytes."""
    with tempfile.TemporaryFile() as errors:
        child = subprocess.Popen([str(binary), *map(str, args)], env={**os.environ, "PATH": "/nonexistent"},
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errors)
        _, status, usage = os.wait4(child.pid, 0)
        child.returncode = os.waitstatus_to_exitcode(status)
        errors.seek(0)
        # ru_maxrss counts bytes on macOS and kibibytes on Linux.
        scale = 1 if sys.platform == "darwin" else 1024
        return child.returncode, errors.read().decode(errors="replace"), usage.ru_maxrss * scale


def refusal(*args):
    """The error text of a refused run. Nothing may be printed or left on disk."""
    before = set(os.listdir())
    result = bmpeg(*args)
    text = result.stderr.decode(errors="replace")
    assert result.returncode == 1, (args, "should be refused", result.returncode, text[-500:])
    assert text.startswith("bmpeg: "), (args, text)
    assert not result.stdout, (args, "printed output", result.stdout[:200])
    assert set(os.listdir()) == before, (args, "left files behind", set(os.listdir()) - before)
    return text


# Reading what FFmpeg sees.

def ms(seconds):
    return round(float(seconds) * 1000)


def packets(path, selector):
    data = command("ffprobe", "-v", "error", "-select_streams", selector, "-show_entries",
                   "packet=pts_time,dts_time,size,flags,data_hash,pos", "-show_data_hash", "sha256",
                   "-of", "json", path)
    return json.loads(data).get("packets", [])


def timeline(found):
    """Payload and flags, with the times counted from the first packet."""
    pts, dts = ms(found[0]["pts_time"]), ms(found[0]["dts_time"])
    return [(int(p["size"]), p["data_hash"], ms(p["pts_time"]) - pts, ms(p["dts_time"]) - dts, "K" in p["flags"])
            for p in found]


def container(path):
    data = command("ffprobe", "-v", "error", "-show_entries", "format=duration,start_time:format_tags",
                   "-of", "json", path)
    return json.loads(data)["format"]


def pixels(path):
    return ffmpeg("-i", path, "-map", "0:v:0", "-fps_mode", "passthrough", "-pix_fmt", "yuv420p",
                  "-f", "rawvideo", "-")


def time_options(start, length):
    return [*(["-ss", start] if start else []), *(["-t", length] if length else [])]


# MP4 fixtures. Nothing here runs bmpeg.

CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl"}


def boxes(data):
    """Top-level MP4 boxes as (kind, start, end)."""
    at, out = 0, []
    while at < len(data):
        size, kind = struct.unpack_from(">I4s", data, at)
        assert 8 <= size <= len(data) - at, "fixture needs plain 32-bit box sizes"
        out.append((kind, at, at + size))
        at += size
    return out


def shifted(data, start, end, room, wide):
    """The boxes from `start` to `end` with every chunk offset moved up by `room`."""
    out = bytearray()
    at = start
    while at < end:
        size, kind = struct.unpack_from(">I4s", data, at)
        body = data[at + 8:at + size]
        if kind in CONTAINERS:
            body = shifted(data, at + 8, at + size, room, wide)
        elif kind == b"stco":
            count = struct.unpack_from(">I", body, 4)[0]
            offsets = [o + room for o in struct.unpack_from(f">{count}I", body, 8)]
            if wide:
                kind = b"co64"
                body = b"\0\0\0\0" + struct.pack(">I", count) + struct.pack(f">{count}Q", *offsets)
            else:
                assert max(offsets) < 1 << 32
                body = body[:8] + struct.pack(f">{count}I", *offsets)
        elif kind == b"co64":
            raise AssertionError("fixture already has 64-bit offsets")
        out += struct.pack(">I4s", 8 + len(body), kind) + body
        at += size
    return bytes(out)


def widen(data, name, room, lie=0):
    """Writes an MP4 with `room` unused bytes in front of its media, as a hole.

    The index goes to the end of the file with every offset moved. `lie` moves the offsets further, past
    the end of the file.
    """
    layout = {kind: (start, end) for kind, start, end in boxes(data)}
    media, index = layout[b"mdat"][0], layout[b"moov"]
    assert layout[b"mdat"][1] <= index[0], "fixture needs its index after the media"
    wide = room + lie >= 1 << 32
    # A free box of 4 GiB or more needs the 64-bit size.
    gap = struct.pack(">I4sQ", 1, b"free", room) if room >= 1 << 32 else struct.pack(">I4s", room, b"free")
    with open(name, "wb") as f:
        f.write(data[:media] + gap)
        f.seek(media + room)
        f.write(data[media:index[0]])
        f.write(shifted(data, index[0], index[1], room + lie, wide))
    info = os.stat(name)
    assert info.st_size > room and info.st_blocks * 512 < 32 * MIB, (name, "is not sparse")


def make_source():
    ffmpeg("-f", "lavfi", "-i", f"testsrc2=size={WIDTH}x{HEIGHT}:rate={RATE}",
           "-f", "lavfi", "-i", f"anullsrc=r={SOUND_RATE}:cl=stereo:d={SOUND_SECONDS}",
           "-frames:v", str(FRAMES), "-c:v", "libx264", "-profile:v", "high", "-pix_fmt", "yuv420p",
           "-x264-params", "threads=1:keyint=24:min-keyint=24:scenecut=0:bframes=3:b-adapt=0:ref=3",
           "-c:a", "aac", SOURCE)
    video = packets(SOURCE, "v")
    assert len(video) == FRAMES
    assert [i for i, p in enumerate(video) if "K" in p["flags"]] == [0, 24, 48], "IDR frames are not where the cuts expect"
    times = [float(p["pts_time"]) for p in video]
    assert times != sorted(times), "the video needs reordered pictures"
    assert len(packets(SOURCE, "a")) > 90, "the clip needs sound"


def make_inputs():
    """The same clip as a plain file and as the two sparse files."""
    data = Path(SOURCE).read_bytes()
    inputs = {"small": SOURCE}
    for label, room in ROOMS.items():
        inputs[label] = f"wide-{label}.mp4"
        widen(data, inputs[label], room)
        # FFmpeg has to see the same clip, or the comparisons below would prove nothing.
        assert timeline(packets(inputs[label], "v")) == timeline(packets(SOURCE, "v")), label
        assert [p["data_hash"] for p in packets(inputs[label], "a")] == [p["data_hash"] for p in packets(SOURCE, "a")], label
    return inputs


# What a cut must give. Every case is checked on all three files.

# Name, -ss, -t, frames kept. The IDR frames are 24 (0.96 s) and 48 (1.92 s), and four frames in a
# row are reordered (I P B B B P B B B). The frames kept are the ones shown from -ss up to -ss plus -t.
MATCHING = [
    ("the whole file", None, None, 60),
    ("the start, to the next keyframe", None, "0.96", 24),
    ("keyframe to keyframe", "0.96", "0.96", 24),
    ("keyframe to the end", "0.96", None, 36),
    ("the last GOP", "1.92", None, 12),
    ("five frames after a keyframe", "0.96", "0.2", 5),
    ("an end between keyframes, after a P frame", "0.96", "0.5", 13),
    ("one keyframe", "0.96", "0.04", 1),
    ("the start, ending between keyframes", None, "0.5", 13),
]

# -ss, -t, text of the error. All of them make FFmpeg write a file, which has either more frames than
# were asked for or frames that cannot be shown. A start between keyframes is no longer one of them: bmpeg
# starts at the keyframe before it and hides the frames before the start with an edit list, as FFmpeg does.
REFUSED = [
    ("0.5", "0.4", "video copy cannot end at 900 ms because kept frames depend on later ones"),
    (None, "0.1", "video copy cannot end at 100 ms because kept frames depend on later ones"),
    ("0.96", "0.1", "video copy cannot end at 1060 ms because kept frames depend on later ones"),
    ("0.96", "0.4", "video copy cannot end at 1360 ms because kept frames depend on later ones"),
    ("1.92", "0.08", "video copy cannot end at 2000 ms because kept frames depend on later ones"),
    (None, "1.2", "video copy cannot end at 1200 ms because kept frames depend on later ones"),
    ("5", None, ""),
    (None, "0", ""),
]

# -ss, -t, packets written. The frames shown from -ss are kept, with the ones from the keyframe before
# it that come earlier, which an edit list hides. 24 frames per keyframe.
EDITED = [
    ("0.5", None, 60),
    ("0.48", None, 60),
    ("1.5", None, 36),
    ("0.5", "0.46", 24),
    ("1.0", "0.92", 48 - 24),
]


def cut_args(source, start, length, target, before=True, tags=()):
    """The command line. The times come before -i or after it, which gives the same file from an MP4 source."""
    options = time_options(start, length)
    return [*options, "-i", source, "-c", "copy", *tags, target] if before else \
        ["-i", source, *options, "-c", "copy", *tags, target]


_reference = {}


def reference(start, length, tags=()):
    """FFmpeg's cut of the small file."""
    key = (start, length, tuple(tags))
    if key not in _reference:
        target = f"ffmpeg-{len(_reference)}.mp4"
        ffmpeg(*(["-ss", start] if start else []), "-i", SOURCE, *(["-t", length] if length else []),
               "-c", "copy", *tags, target)
        _reference[key] = target
    return _reference[key]


def check_cut(label, target, start, length, count, source_label):
    """The cut `target` against FFmpeg's cut of the same range."""
    ours, theirs = packets(target, "v"), packets(reference(start, length), "v")
    case = (label, source_label)
    assert len(ours) == count, (case, len(ours), "frames, expected", count)
    expected = timeline(theirs)
    found = timeline(ours)
    # The frames are FFmpeg's frames, with the same payload, times and keyframe flags.
    assert found == expected[:count], (case, found[:4], expected[:4])
    extra = len(expected) - count
    if length is None:
        assert not extra, (case, extra, "frames more in FFmpeg's file")
    else:
        # FFmpeg ends on decode time, so it also keeps the frames that follow in decode order.
        later = [t[2] for t in expected[count:]]
        assert all(t >= ms(length) for t in later), (case, later, "frames FFmpeg keeps are shown before the end")
        if extra:
            note(f"-t: FFmpeg ends on decode time and keeps up to {extra} more frames, shown after the end; "
                 "bmpeg keeps the frames shown in the range and nothing else")

    # The duration is that of the video, and a cut to the end has FFmpeg's duration.
    ours_time, their_time = container(target), container(reference(start, length))
    assert abs(float(ours_time["duration"]) - count / RATE) <= .0011, (case, ours_time, count)
    if length is None:
        assert abs(float(ours_time["duration"]) - float(their_time["duration"])) <= .0011, (case, ours_time, their_time)
        assert ours_time["start_time"] == their_time["start_time"], (case, ours_time, their_time)

    # The sound is whole AAC packets from the same silence. bmpeg starts and ends on the cut times and
    # FFmpeg starts at the packet before -ss, which makes up for it with an edit list.
    first = float(start or 0)
    last = min(first + float(length), SOUND_SECONDS) if length else SOUND_SECONDS
    sound, their_sound = packets(target, "a"), packets(reference(start, length), "a")
    wanted = (last - first) * PACKETS_PER_SECOND
    assert abs(len(sound) - wanted) <= 2, (case, len(sound), "AAC packets, expected about", wanted)
    assert abs(len(sound) - len(their_sound)) <= 4, (case, len(sound), len(their_sound))
    hashes = {p["data_hash"] for p in packets(SOURCE, "a")}
    assert {p["data_hash"] for p in sound} <= hashes, (case, "sound is not the source's sound")
    if len(their_sound) != len(sound):
        note("sound: bmpeg cuts whole AAC packets inside the range, FFmpeg keeps the packet before -ss "
             f"and one after the end, so FFmpeg's file holds up to {max(len(their_sound) - len(sound), 0)} more")
    if ms(ours[0]["dts_time"]) != ms(theirs[0]["dts_time"]):
        note("start time: bmpeg and FFmpeg write the first decode time differently when the cut has no B frames")


def cuts_match_ffmpeg(inputs):
    for number, (label, start, length, count) in enumerate(MATCHING):
        outputs = {}
        for name, path in inputs.items():
            target = f"match-{number}-{name}.mp4"
            accept(*cut_args(path, start, length, target, before=name != "small"))
            check_cut(label, target, start, length, count, name)
            outputs[name] = Path(target).read_bytes()
        # The same bytes, however big the input and wherever its media lies.
        assert len(set(outputs.values())) == 1, (label, {k: len(v) for k, v in outputs.items()}, "outputs differ")
    print(f"PASS {len(MATCHING)} cuts of the plain file and both sparse files: same packets, times and flags as FFmpeg's, same bytes")


def edited_cuts(inputs):
    """-ss between keyframes: the copy starts at the keyframe before, the edit list hides what comes first."""
    for number, (start, length, count) in enumerate(EDITED):
        outputs = {}
        for name, path in inputs.items():
            target = f"edited-{number}-{name}.mp4"
            accept(*cut_args(path, start, length, target, before=name != "small"))
            assert len(packets(target, "v")) == count, (start, length, name, len(packets(target, "v")), count)
            outputs[name] = Path(target).read_bytes()
            ours, theirs = pixels(target), pixels(reference(start, length))
            assert theirs[:len(ours)] == ours and len(theirs) - len(ours) <= 3 * WIDTH * HEIGHT * 3 // 2, \
                (start, length, name, "pictures differ from FFmpeg's")
            if length is None:
                assert ours == theirs, (start, length, name)
        assert len(set(outputs.values())) == 1, (start, length, "outputs differ between the inputs")
    note("edit list: bmpeg keeps the keyframe before -ss and hides what shows before it, as FFmpeg does; "
         "the video starts up to one frame after zero where FFmpeg shows zero")
    print(f"PASS {len(EDITED)} cuts between keyframes: same pictures as FFmpeg's, same bytes on every input")


def cuts_with_tags(inputs):
    tags = ["-metadata", "title=Big file", "-metadata", "comment=Cut at a keyframe"]
    for start, length, count in [(None, None, 60), ("0.96", "0.96", 24), ("1.92", None, 12)]:
        outputs = {}
        for name, path in inputs.items():
            target = f"tagged-{name}-{start}-{length}.mp4"
            accept(*cut_args(path, start, length, target, before=name != "small", tags=tags))
            outputs[name] = Path(target).read_bytes()
            ours = container(target)["tags"]
            theirs = container(reference(start, length, tags))["tags"]
            assert (ours["title"], ours["comment"]) == ("Big file", "Cut at a keyframe"), (name, ours)
            assert (ours["title"], ours["comment"]) == (theirs["title"], theirs["comment"]), (name, ours, theirs)
            check_cut("tags", target, start, length, count, name)
        assert len(set(outputs.values())) == 1, (start, length, "tagged outputs differ")
    print("PASS cuts with -metadata tags: same tags as FFmpeg's, same bytes on every input")


def refused_cuts(inputs):
    for start, length, text in REFUSED:
        messages = {}
        for name, path in inputs.items():
            messages[name] = refusal(*cut_args(path, start, length, f"refused-{name}.mp4", before=name != "small"))
            assert text in messages[name], ((start, length), name, messages[name])
        assert len(set(messages.values())) == 1, ((start, length), messages, "the messages differ")
        if start != "5" and length != "0":
            # FFmpeg writes something for every one of these, so these are differences on purpose.
            assert packets(reference(start, length), "v"), (start, length)
    note("refused: bmpeg refuses -t that ends between frames the end depends on; "
         "FFmpeg keeps the frames the end depends on")
    print(f"PASS {len(REFUSED)} cuts that need a re-encode are refused with the same message on every input, and leave nothing")


def failed_cuts(inputs):
    for name, path in inputs.items():
        # An existing file is not replaced, with or without a good cut.
        Path("keep.mp4").write_bytes(b"existing")
        for start, length in [("0.96", "0.96"), ("0.5", "0.4"), (None, None)]:
            refusal(*cut_args(path, start, length, "keep.mp4", before=name != "small"))
            assert Path("keep.mp4").read_bytes() == b"existing", (name, start, length, "overwrote a file")
        Path("keep.mp4").unlink()
        # Bad tags are found before anything is written.
        for tag in ["nonsense", "unknown=1", "=value"]:
            refusal(*cut_args(path, "0.96", "0.96", "tags.mp4", before=name != "small", tags=["-metadata", tag]))
        # So are outputs that this copy cannot make.
        if name != "small":
            refusal(*cut_args(path, "0.96", "0.96", "out.avi"))
            # MPEG-TS can be made from a file of any size, with the pictures of the small file. The two
            # may start one AAC packet apart, so the files themselves are not compared.
            accept(*cut_args(path, "0.96", "0.96", "large.ts"))
            accept(*cut_args(SOURCE, "0.96", "0.96", "small.ts"))
            shown = pixels("large.ts")
            assert shown and shown == pixels("small.ts"), name
            for k in ("large.ts", "small.ts"): Path(k).unlink()
        assert path in set(os.listdir()), (path, "the input has gone")
    print("PASS failed cuts: existing outputs are kept, bad tags and unsupported outputs write nothing")


def outcome(path, start, length, name):
    target = f"outcome-{name}.mp4"
    result = bmpeg(*cut_args(path, start, length, target))
    data = Path(target).read_bytes() if Path(target).exists() else None
    if data is not None:
        Path(target).unlink()
    return result.returncode, result.stderr, data


def damaged_inputs():
    """The clip with its keyframe at 0.96 s no longer a keyframe, and with a broken packet in the middle."""
    data = Path(SOURCE).read_bytes()
    video = packets(SOURCE, "v")
    results = {}
    for kind, index in (("keyframe", 24), ("packet", 30)):
        bad = bytearray(data)
        at, end = int(video[index]["pos"]), int(video[index]["pos"]) + int(video[index]["size"])
        if kind == "keyframe":
            while at + 5 <= end:
                length = int.from_bytes(bad[at:at + 4], "big")
                if bad[at + 4] & 31 == 5:
                    bad[at + 4] = bad[at + 4] & ~31 | 1
                    break
                at += 4 + length
            else:
                raise AssertionError("expected an IDR NAL unit")
        else:
            bad[at:at + 4] = b"\xff\xff\xff\xff"
        names = {"small": f"bad-{kind}.mp4"}
        Path(names["small"]).write_bytes(bad)
        for label, room in ROOMS.items():
            names[label] = f"bad-{kind}-{label}.mp4"
            widen(bytes(bad), names[label], room)
        results[kind] = names
    return results


def damaged_cuts(_):
    bad = damaged_inputs()
    # A keyframe that is not a keyframe in the bitstream cannot start a cut, so the copy starts at the
    # real one before it and the edit list hides the frames up to 0.96 s, wherever the file lies.
    outcomes = {n: outcome(p, "0.96", "0.96", n) for n, p in bad["keyframe"].items()}
    assert len({(code, data) for code, _, data in outcomes.values()}) == 1, outcomes
    code, err, data = outcomes["4GiB"]
    assert code == 0 and data is not None, outcomes
    Path("damaged-start.mp4").write_bytes(data)
    assert len(packets("damaged-start.mp4", "v")) == 48, "the copy should start at the keyframe at 0 s"
    # The next keyframe still works, and so does the whole file.
    for start, length in [("1.92", None), (None, "0.96")]:
        found = {n: outcome(p, start, length, n) for n, p in bad["keyframe"].items()}
        assert all(v[0] == 0 and v[2] == found["small"][2] for v in found.values()), (start, length, found)
    # A broken packet inside the range must give the same result on every input. A refusal leaves nothing.
    # The small path names a byte of the file and the large path a frame, so only the cause is compared.
    found = {n: outcome(p, "0.96", None, n) for n, p in bad["packet"].items()}
    assert len({(code, data) for code, _, data in found.values()}) == 1, found
    code, err, data = found["4GiB"]
    assert (code == 0) == (data is not None), found
    if code != 0:
        assert all(b"NAL unit runs past its frame" in e for _, e, _ in found.values()), found
    print("PASS damaged files: a damaged keyframe starts the copy at the real one before it, and a damaged packet gives the same result "
          f"on every input ({'copied as it is' if code == 0 else 'refused with no output'})")
    if code == 0:
        note("a broken packet inside the cut is copied as it is, as FFmpeg does: bmpeg checks keyframes, not every packet")


def broken_indexes(_):
    data = Path(SOURCE).read_bytes()
    for label, room in ROOMS.items():
        # The packets lie past the end of the file.
        widen(data, f"past-end-{label}.mp4", room, lie=16 * MIB)
        # The index is cut off.
        widen(data, f"cut-off-{label}.mp4", room)
        os.truncate(f"cut-off-{label}.mp4", os.path.getsize(f"cut-off-{label}.mp4") - 1)
        for name in (f"past-end-{label}.mp4", f"cut-off-{label}.mp4"):
            for start, length in [(None, None), ("0.96", "0.96")]:
                refusal(*cut_args(name, start, length, "never.mp4"))
    print("PASS sparse files with a cut-off index or packets past the end are refused, and leave nothing")


def memory(inputs):
    """A cut of a file of 4 GiB must not read the file, and no cut may hold the file in memory."""
    tags = ["-metadata", "title=Memory"]
    for name, path in inputs.items():
        for start, length, count in [("0.96", "0.96", 24), (None, None, 60)]:
            code, text, peak = measured(*cut_args(path, start, length, "memory.mp4", tags=tags))
            assert code == 0, (name, text)
            Path("memory.mp4").unlink()
            note_peak = f"{name} {start or 0}+{length or 'end'}: {peak / MIB:.0f} MiB"
            assert peak <= MEMORY_CEILING, (note_peak, "is more than", MEMORY_CEILING / MIB, "MiB")
            print(f"  peak memory {note_peak}")
    print(f"PASS cuts and copies of files over 256 MiB and over 4 GiB stay under {MEMORY_CEILING // MIB} MiB")


def real_large(_):
    """More than 256 MiB of real packets, all of them different."""
    free = shutil.disk_usage(".").free
    assert free > 1.5e9, f"only {free / 1e9:.1f} GB free, not enough room for this test"
    width, height, rate, length = 1280, 720, 25, 6
    ffmpeg("-f", "lavfi", "-i", f"color=gray:size={width}x{height}:rate={rate},noise=alls=100:allf=t",
           "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", str(length), "-c:v", "libx264",
           "-preset", "ultrafast", "-profile:v", "baseline", "-pix_fmt", "yuv420p", "-qp", "4",
           "-g", str(rate), "-c:a", "aac", "real.mp4")
    video = packets("real.mp4", "v")
    assert sum(int(p["size"]) for p in video) > LIMIT, "fixture is too small"
    for start, cut, first, count in [("2", "2", 50, 50), ("5", None, 125, 25), (None, "0.96", 0, 24)]:
        code, text, peak = measured(*cut_args("real.mp4", start, cut, "real-cut.mp4"))
        assert code == 0, (start, cut, text)
        assert peak <= MEMORY_CEILING, (start, cut, peak / MIB, "MiB")
        ours = timeline(packets("real-cut.mp4", "v"))
        expected = timeline(video[first:first + count])
        assert ours == expected, (start, cut, ours[:2], expected[:2])
        ffmpeg("-ss", start or "0", "-i", "real.mp4", *(["-t", cut] if cut else []), "-c", "copy", "real-ff.mp4")
        assert timeline(packets("real-ff.mp4", "v"))[:count] == ours, (start, cut, "FFmpeg disagrees")
        for target in ("real-cut.mp4", "real-ff.mp4"):
            os.remove(target)
        print(f"  {start or 0}+{cut or 'end'}: {count} frames of a file of {os.path.getsize('real.mp4') // MIB} MiB, "
              f"peak memory {peak / MIB:.0f} MiB")
    os.remove("real.mp4")
    print("PASS cuts of a file with more than 256 MiB of real packets match FFmpeg and stay under the memory ceiling")


# Matroska.

SEGMENT, CLUSTER = 0x18538067, 0x1F43B675
SEEK_HEAD, CUES, VOID = 0x114D9B74, 0x1C53BB6B, 0xEC
FFV1_FRAMES = 50
FRAME_MS = 1000 // RATE


def element(data, at, limit):
    """The id, payload start and end of the EBML element at `at`."""
    id_len = 9 - data[at].bit_length()
    size_len = 9 - data[at + id_len].bit_length()
    start = at + id_len + size_len
    size = int.from_bytes(data[at + id_len:start], "big") & ((1 << 7 * size_len) - 1)
    assert size != (1 << 7 * size_len) - 1, "the fixture has an element of unknown size"
    assert start + size <= limit, "the fixture has a broken element"
    return int.from_bytes(data[at:at + id_len], "big"), start, start + size


def children(data, start, end):
    while start < end:
        kind, body, after = element(data, start, end)
        yield kind, start, after
        start = after


def header(kind, size):
    """An element header whose size takes 8 bytes."""
    return kind.to_bytes((kind.bit_length() + 7) // 8, "big") + (1 << 56 | size).to_bytes(8, "big")


def enlarge(small, large, room):
    """Writes `small` with a sparse Void of `room` bytes after its first cluster."""
    data = Path(small).read_bytes()
    _, _, segment_at = element(data, 0, len(data))
    kind, start, end = element(data, segment_at, len(data))
    assert kind == 0x18538067 and end == len(data), "unexpected fixture layout"
    # The offsets in SeekHead and Cues would be wrong after the move, and both are optional.
    kept = [c for c in children(data, start, end) if c[0] not in (SEEK_HEAD, CUES, VOID)]
    clusters = [i for i, c in enumerate(kept) if c[0] == CLUSTER]
    assert len(clusters) >= 8, f"the fixture has only {len(clusters)} clusters"
    split = clusters[0] + 1
    before = b"".join(data[at:after] for _, at, after in kept[:split])
    after_void = b"".join(data[at:after] for _, at, after in kept[split:])
    void = header(VOID, room)
    prefix = data[:segment_at] + header(SEGMENT, len(before) + len(void) + room + len(after_void)) + before + void
    with open(large, "wb") as f:
        f.write(prefix)
        f.seek(room, os.SEEK_CUR)
        f.write(after_void)
    info = os.stat(large)
    assert info.st_size == len(prefix) + room + len(after_void)
    assert info.st_blocks * 512 < 32 * MIB, "this file system did not keep the fixture sparse"


def mkv_packets(path):
    """Time in milliseconds, payload and keyframe flag of each video packet."""
    data = command("ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                   "packet=pts_time,flags,data_hash", "-show_data_hash", "sha256", "-of", "json", path)
    return [(ms(p["pts_time"]), p["data_hash"], "K" in p["flags"]) for p in json.loads(data)["packets"]]


# Name, -ss, -t. A start between two frames keeps the first frame shown from there on.
MKV_CUTS = [
    ("the whole file", None, None),
    ("the start", None, "0.2"),
    ("across the hole", "0.4", "0.4"),
    ("past the hole", "1.2", "0.4"),
    ("to the end", "1.8", None),
    ("between two frames", "0.45", "0.3"),
]


def mkv_range(start, length):
    first = round(float(start or 0) * 1000)
    last = first + round(float(length) * 1000) if length else FFV1_FRAMES * FRAME_MS
    return first, last


def matroska(_):
    ffmpeg("-f", "lavfi", "-i", f"testsrc2=size={WIDTH}x{HEIGHT}:rate={RATE}", "-frames:v", str(FFV1_FRAMES),
           "-an", "-c:v", "ffv1", "-level", "3", "-g", "1", "-slicecrc", "1", "-pix_fmt", "yuv420p",
           "-cluster_time_limit", "200", "src.mkv")
    whole = mkv_packets("src.mkv")
    assert len(whole) == FFV1_FRAMES and all(k for _, _, k in whole)
    pictures = pixels("src.mkv")
    size = WIDTH * HEIGHT * 3 // 2
    assert len(pictures) == FFV1_FRAMES * size
    inputs = {"small": "src.mkv"}
    for label, room in ROOMS.items():
        inputs[label] = f"wide-{label}.mkv"
        enlarge("src.mkv", inputs[label], room)
        assert mkv_packets(inputs[label]) == whole, (label, "FFmpeg does not read the fixture")

    for label, start, length in MKV_CUTS:
        first, last = mkv_range(start, length)
        # The frames shown from the start up to the end, with the start as time zero.
        wanted = [(t - first, h, True) for t, h, _ in whole if first <= t < last]
        assert wanted, label
        ffmpeg("-ss", start or "0", "-i", "src.mkv", *(["-t", length] if length else []), "-c", "copy", "ffmpeg.mkv")
        theirs = mkv_packets("ffmpeg.mkv")
        os.remove("ffmpeg.mkv")
        # Before the input, -ss between two frames starts at the frame before it, which gets time zero.
        assert theirs == wanted or start == "0.45", (label, "FFmpeg disagrees", theirs[:3], wanted[:3])
        for name, path in inputs.items():
            target = f"mkv-{name}-{start}-{length}.mkv"
            before = name != "small"
            accept(*cut_args(path, start, length, target, before=before))
            expected = theirs if before else wanted
            assert mkv_packets(target) == expected, (label, name, mkv_packets(target)[:3], expected[:3])
            kept = {h for _, h, _ in expected}
            wanted_pixels = b"".join(pictures[i * size:(i + 1) * size] for i, (_, h, _) in enumerate(whole) if h in kept)
            assert pixels(target) == wanted_pixels, (label, name, "decodes to other pictures")
    # With -ss after the input and past the end there is nothing in the range, and nothing is left behind.
    # Before the input, FFmpeg starts at the last frame there is.
    ffmpeg("-ss", "5", "-i", "src.mkv", "-c", "copy", "ffmpeg.mkv")
    theirs = mkv_packets("ffmpeg.mkv")
    assert theirs == [(0, whole[-1][1], True)], theirs
    for name, path in inputs.items():
        text = refusal(*cut_args(path, "5", None, f"mkv-refused-{name}.mkv", before=False))
        assert "no video frames in the requested range" in text, (name, text)
        accept(*cut_args(path, "5", None, f"mkv-last-{name}.mkv", before=True))
        assert mkv_packets(f"mkv-last-{name}.mkv") == theirs, name
    code, text, peak = measured(*cut_args(inputs["4GiB"], "1.2", "0.4", "mkv-memory.mkv"))
    assert code == 0 and peak <= MEMORY_CEILING, (code, text, peak / MIB)
    print(f"PASS {len(MKV_CUTS)} cuts of FFV1 Matroska files over 256 MiB and over 4 GiB: same frames and times as FFmpeg's "
          f"(peak memory {peak / MIB:.0f} MiB)")


if len(sys.argv) != 2:
    sys.exit(__doc__)
binary = Path(sys.argv[1]).resolve()
if not os.access(binary, os.X_OK):
    sys.exit(f"not an executable: {binary}")
large = os.environ.get("BMPEG_TEST_LARGE") == "1"
failed = []
with tempfile.TemporaryDirectory(prefix="bmpeg-large-cuts-") as tmp:
    os.chdir(tmp)
    try:
        make_source()
        files = make_inputs()
        print("PASS fixtures: FFmpeg reads the sparse files as the same clip", flush=True)
        # Tests that damage nothing come first.
        for test in (cuts_match_ffmpeg, edited_cuts, cuts_with_tags, refused_cuts, failed_cuts, damaged_cuts,
                     broken_indexes, memory, matroska, *([real_large] if large else [])):
            try:
                test(files)
            except Exception:
                failed.append(test.__name__)
                print(f"FAIL {test.__name__}", flush=True)
                traceback.print_exc()
    finally:
        os.chdir("/")
for line in NOTES:
    print("NOTE", line)
if not large:
    print("SKIP real_large, set BMPEG_TEST_LARGE=1 to run it")
if failed:
    sys.exit("failed: " + ", ".join(failed))
