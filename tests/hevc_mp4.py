"""Check that bmpeg copies HEVC into MP4 without decoding it, and compare the result with FFmpeg.

Usage: python3 tests/hevc_mp4.py /absolute/path/to/bmpeg

FFmpeg makes the fixtures (libx265 with and without B-frames, AAC audio, Main 10, a 30000/1001 rate)
and makes the reference files with its own stream copy. bmpeg runs with an empty PATH, so it cannot
call FFmpeg or any other program. Packet payloads, times, durations, key flags, the sample entry and
the decoded pixels of both outputs are compared. Damaged and unsupported input must be refused.
"""
import hashlib
import json
import os
import random
import subprocess
import sys
import tempfile
import traceback
from fractions import Fraction
from pathlib import Path

X265 = "pools=none:log-level=error:frame-threads=1"


def command(*args):
    return subprocess.check_output(args, stdin=subprocess.DEVNULL, timeout=120)


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", "-xerror", *args)


def bmpeg(*args, reject=False):
    """Run the tool with no PATH at all. A refusal must exit with 1 and a message, not crash."""
    env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
    result = subprocess.run([binary, *args], env={**env, "PATH": "/nonexistent"},
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
    if reject:
        assert result.returncode == 1, (args, result.returncode, result.stderr)
        assert b"bmpeg:" in result.stderr, (args, result.stderr)
        if os.environ.get("HEVC_MP4_VERBOSE"):
            print("  refused:", Path(args[1]).name, result.stderr.decode().strip())
    else:
        assert result.returncode == 0, (args, result.returncode, result.stderr)
    return result.stderr


# ---------------------------------------------------------------- reading files

def boxes(data, start=0, end=None):
    """Yield (type, payload_start, box_end) for the boxes in data[start:end]."""
    end = len(data) if end is None else end
    at = start
    while at + 8 <= end:
        size = int.from_bytes(data[at:at + 4], "big")
        kind = data[at + 4:at + 8]
        head = 8
        if size == 1:
            size, head = int.from_bytes(data[at + 8:at + 16], "big"), 16
        if size < head or at + size > end:
            return
        yield kind, at + head, at + size
        at += size


def find_path(data, *path):
    start, end = 0, len(data)
    for name in path:
        for kind, inner, stop in boxes(data, start, end):
            if kind == name:
                start, end = inner, stop
                break
        else:
            return None
    return start, end


def hevc_entry(path):
    """Return (tag, hvcC payload) of the HEVC sample entry of a file with one video track."""
    data = Path(path).read_bytes()
    stsd = find_path(data, b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stsd")
    assert stsd, f"{path} has no sample description"
    entry = stsd[0] + 8
    tag = data[entry + 4:entry + 8]
    assert tag in (b"hvc1", b"hev1"), (path, tag)
    for kind, inner, stop in boxes(data, entry + 8 + 78, stsd[1]):
        if kind == b"hvcC":
            return tag.decode(), data[inner:stop]
    raise AssertionError(f"{path} has no hvcC box")


def hvcc_arrays(config):
    """Return {nal type: [units]} from an hvcC payload."""
    found, at = {}, 23
    for _ in range(config[22]):
        kind, count = config[at] & 63, int.from_bytes(config[at + 1:at + 3], "big")
        at += 3
        for _ in range(count):
            size = int.from_bytes(config[at:at + 2], "big")
            found.setdefault(kind, []).append(config[at + 2:at + 2 + size])
            at += 2 + size
    assert at == len(config), "bytes left after the arrays"
    return found


def probe(path, stream="v:0"):
    info = json.loads(command("ffprobe", "-v", "error", "-of", "json", "-select_streams", stream,
                              "-show_streams", "-show_packets", str(path)))
    base = Fraction(info["streams"][0]["time_base"])
    packets = []
    for p in info["packets"]:
        packets.append({"pts": p["pts"] * base, "dts": p["dts"] * base, "duration": p["duration"] * base,
                        "size": int(p["size"]), "key": "K" in p["flags"]})
    return info["streams"][0], packets


def payloads(path, stream="0:v:0"):
    """Return one (size, md5) per packet, exactly as stored."""
    out = ffmpeg("-i", str(path), "-map", stream, "-c", "copy", "-f", "framemd5", "-").decode()
    rows = [line.split(",") for line in out.splitlines() if line and not line.startswith("#")]
    return [(int(r[4]), r[5].strip()) for r in rows]


def pixels(path):
    data = ffmpeg("-i", str(path), "-map", "0:v:0", "-fps_mode", "passthrough", "-f", "rawvideo", "-")
    return len(data), hashlib.md5(data).hexdigest()


# ---------------------------------------------------------------- fixtures

def make(work, name, *, bframes, audio, pix="yuv420p", rate="25", frames=40, keyint=12, tag=None, extra="", size="160x96"):
    path = work / name
    args = ["-f", "lavfi", "-i", f"testsrc2=size={size}:rate={rate}"]
    if audio:
        args += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100"]
    args += ["-frames:v", str(frames), "-c:v", "libx265", "-pix_fmt", pix,
             "-x265-params", f"{X265}:bframes={bframes}:keyint={keyint}{extra}"]
    if pix == "yuv420p10le":
        args += ["-profile:v", "main10"]
    if audio:
        args += ["-c:a", "aac", "-b:a", "64k", "-shortest"]
    if tag:
        args += ["-tag:v", tag]
    ffmpeg(*args, str(path))
    return path


def annexb(work, source, name):
    path = work / name
    ffmpeg("-i", str(source), "-map", "0:v:0", "-c", "copy", "-f", "hevc", str(path))
    return path


def nal_units(data):
    """Split an Annex B stream into NAL units, without start codes."""
    starts, at = [], 0
    while True:
        at = data.find(b"\0\0\1", at)
        if at < 0:
            break
        starts.append(at + 3)
        at += 3
    units = []
    for i, s in enumerate(starts):
        e = starts[i + 1] - 3 if i + 1 < len(starts) else len(data)
        units.append(data[s:e].rstrip(b"\0") if i + 1 < len(starts) else data[s:e])
    return units


def annexb_without(data, drop):
    return b"".join(b"\0\0\0\1" + u for u in nal_units(data) if ((u[0] >> 1) & 63) not in drop)


# ---------------------------------------------------------------- checks

def same_video(got, want, *, compare_pts=True, compare_pixels=True):
    """The packets of two files hold the same bytes, in the same order, at the same times."""
    assert payloads(got) == payloads(want), "packet payloads differ"
    _, a = probe(got)
    _, b = probe(want)
    assert len(a) == len(b), (len(a), len(b))
    assert [p["key"] for p in a] == [p["key"] for p in b], "key flags differ"
    assert [p["dts"] for p in a] == [p["dts"] for p in b], ("dts differ", [p["dts"] for p in a][:6], [p["dts"] for p in b][:6])
    assert [p["duration"] for p in a] == [p["duration"] for p in b], "durations differ"
    if compare_pts:
        assert [p["pts"] for p in a] == [p["pts"] for p in b], "pts differ"
    if compare_pixels:
        assert pixels(got) == pixels(want), "decoded pixels differ"


def check_mp4_copy(work, source, label, flags=("-c", "copy"), audio=True):
    out, ref = work / f"{label}.copy.mp4", work / f"{label}.ref.mp4"
    bmpeg("-i", str(source), *flags, str(out))
    ffmpeg("-i", str(source), *flags, str(ref))
    same_video(out, ref)
    # B-frame offsets, the key flags and the pictures are those of the source too.
    same_video(out, source)
    assert hevc_entry(out) == hevc_entry(ref) == hevc_entry(source), "sample entry or hvcC differs"
    has_audio = bool(command("ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
                             "stream=codec_name", "-of", "csv=p=0", str(out)).strip())
    assert has_audio == audio, (has_audio, audio)
    if audio:
        assert payloads(out, "0:a:0") == payloads(ref, "0:a:0") == payloads(source, "0:a:0"), "audio differs"
        _, a = probe(out, "a:0")
        _, b = probe(ref, "a:0")
        assert [(p["pts"], p["duration"]) for p in a] == [(p["pts"], p["duration"]) for p in b], "audio times differ"
    command("ffprobe", "-v", "error", str(out))


def close(a, b):
    """Times that differ by no more than two ticks of the 1200000 clock FFmpeg uses for raw streams.

    A raw stream's frame time is rounded to whole microseconds (33367 for 30000/1001), so it drifts from
    the exact rate by under half a tick for every frame, and one more tick is allowed for each frame.
    """
    return len(a) == len(b) and all(abs(x - y) <= Fraction(2 + i, 1200000) for i, (x, y) in enumerate(zip(a, b)))


def check_stream_copy(work, source, label):
    """Annex B into MP4: the packets are those FFmpeg makes for a raw stream, shown in the real order.

    FFmpeg numbers a raw stream in decode order (pts == dts) and guesses the delay of the first dts from
    the frames it has probed, which gave two frames at 25 fps and three at 30000/1001 for the same
    structure. bmpeg writes the delay the stream really has and the real display times, so those are
    compared with the MP4 the stream came from. Without reordering they are compared with FFmpeg.
    """
    stream = annexb(work, source, f"{label}.hevc")
    out, ref = work / f"{label}.raw.mp4", work / f"{label}.raw.ref.mp4"
    bmpeg("-i", str(stream), "-c", "copy", str(out))
    ffmpeg("-i", str(stream), "-c", "copy", str(ref))
    assert payloads(out) == payloads(ref), "packet payloads differ"
    _, mine = probe(out)
    _, theirs = probe(ref)
    _, original = probe(source)
    assert [p["key"] for p in mine] == [p["key"] for p in theirs] == [p["key"] for p in original], "key flags differ"
    assert close([p["duration"] for p in mine], [p["duration"] for p in theirs]), "durations differ from FFmpeg"
    assert close([p["dts"] for p in mine], [p["dts"] for p in original]), "dts differ from the source"
    assert close([p["pts"] for p in mine], [p["pts"] for p in original]), "pts differ from the source"
    if all(p["pts"] == p["dts"] for p in original):
        assert [p["dts"] for p in mine] == [p["dts"] for p in theirs], "dts differ from FFmpeg"
        assert [p["pts"] for p in mine] == [p["pts"] for p in theirs], "pts differ from FFmpeg"
    tag, config = hevc_entry(out)
    ref_tag, ref_config = hevc_entry(ref)
    assert tag == ref_tag == "hev1", (tag, ref_tag)
    assert config[:22] == ref_config[:22], (config[:22].hex(), ref_config[:22].hex())
    mine_sets, ref_sets = hvcc_arrays(config), hvcc_arrays(ref_config)
    for kind in (32, 33, 34):
        assert mine_sets[kind] == ref_sets[kind], f"parameter sets of type {kind} differ"
    assert pixels(out) == pixels(source)
    shape = [[probe(p)[0][k] for k in ("width", "height")] for p in (out, ref)]
    assert shape[0] == shape[1], ("picture sizes differ", shape)
    command("ffprobe", "-v", "error", str(out))
    return stream


def check_trailing_units(work, stream, source):
    """Units after the last picture do not make a picture, and do not stop the copy."""
    data = stream.read_bytes()
    sets = b"".join(b"\0\0\0\1" + u for u in nal_units(data) if u[0] >> 1 in (32, 33, 34))
    plain = work / "trailing.plain.mp4"
    bmpeg("-i", str(stream), "-c", "copy", str(plain))
    for name, tail in [("sets", sets), ("delimiter", b"\0\0\1\x46\1\x50"), ("sei", b"\0\0\1\x4e\1\5\1\0\x80")]:
        path, out = work / f"trailing_{name}.hevc", work / f"trailing_{name}.mp4"
        path.write_bytes(data + tail)
        bmpeg("-i", str(path), "-c", "copy", str(out))
        assert payloads(out)[:-1] == payloads(plain)[:-1], f"{name}: packets differ"
        assert probe(out)[1][-1]["pts"] == probe(plain)[1][-1]["pts"], f"{name}: times differ"
        assert len(payloads(out)) == len(payloads(plain)), f"{name}: another packet appeared"
        assert pixels(out) == pixels(source), f"{name}: pixels differ"


def check_vps_rate(work, stream):
    """The VPS says 30 pictures a second and the SPS 25. FFmpeg believes the VPS."""
    fast = work / "vps_fast.hevc"
    ffmpeg("-i", str(stream), "-c", "copy", "-bsf:v", "hevc_metadata=tick_rate=30:num_ticks_poc_diff_one=1", "-f", "hevc", str(fast))
    slow_sps = next(u for u in nal_units(stream.read_bytes()) if u[0] >> 1 == 33)
    units = [slow_sps if u[0] >> 1 == 33 else u for u in nal_units(fast.read_bytes())]
    path, out, ref = work / "vps_rate.hevc", work / "vps_rate.mp4", work / "vps_rate.ref.mp4"
    path.write_bytes(b"".join(b"\0\0\0\1" + u for u in units))
    bmpeg("-i", str(path), "-c", "copy", str(out))
    ffmpeg("-i", str(path), "-c", "copy", str(ref))
    mine, theirs = [p["duration"] for p in probe(out)[1]], [p["duration"] for p in probe(ref)[1]]
    assert close(mine, theirs), (mine[:3], theirs[:3])
    assert abs(theirs[0] - Fraction(1, 30)) < Fraction(1, 10000), "fixture does not have the rate in its VPS"


def check_mutations(work, source, count=60, seed=20261224):
    """Damaged files are copied or refused. They never crash the tool or leave an output behind."""
    dice = random.Random(seed)
    data = source.read_bytes()
    env = {"PATH": "/nonexistent"}
    path, out = work / f"mutated{source.suffix}", work / "mutated.out.mp4"
    # An MP4 file is damaged in its tables, which are at its end, and a raw stream anywhere.
    start = data.index(b"moov") if source.suffix == ".mp4" else 0
    refused = 0
    for n in range(count):
        broken = bytearray(data)
        for _ in range(dice.randint(1, 4)):
            broken[dice.randrange(start, len(broken))] = dice.randrange(256)
        if n % 5 == 0:
            del broken[dice.randrange(start, len(broken)):]
        path.write_bytes(broken)
        out.unlink(missing_ok=True)
        result = subprocess.run([binary, "-i", str(path), "-c", "copy", str(out)], env=env,
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        if result.returncode == 0:
            assert out.exists(), f"mutation {n}: no output"
            continue
        refused += 1
        assert result.returncode == 1 and b"bmpeg:" in result.stderr, (n, result.returncode, result.stderr[-300:])
        assert not out.exists(), f"mutation {n}: output exists after a refusal"
    assert 0 < refused < count, f"{refused} of {count} files refused, so one outcome was never seen"


def rotation(path):
    info = json.loads(command("ffprobe", "-v", "error", "-of", "json", "-select_streams", "v:0", "-show_streams", str(path)))
    return [s["rotation"] for s in info["streams"][0].get("side_data_list", []) if "rotation" in s]


def check_rotated(work, source):
    """A copy of turned video stays turned."""
    for kind in ("mp4", "mov"):
        turned = work / f"turned.{kind}"
        ffmpeg("-display_rotation", "90", "-i", str(source), "-c", "copy", str(turned))
        assert rotation(turned) == [90], "fixture is not turned"
        for name, flags in [("copy", ["-c", "copy"]), ("aac", ["-c:v", "copy", "-c:a", "aac"]), ("an", ["-c", "copy", "-an"])]:
            out = work / f"turned.{kind}.{name}.mp4"
            bmpeg("-i", str(turned), *flags, str(out))
            assert rotation(out) == [90], (kind, name, rotation(out))
            same_video(out, turned)


def ffprobe_ok(path):
    command("ffprobe", "-v", "error", str(path))


# ---------------------------------------------------------------- refusals

def patched(data, change):
    """Return data with the hvcC payload changed by change(bytearray), and every box around it resized."""
    stsd = find_path(data, b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stsd")
    box = data.find(b"hvcC", stsd[0]) - 4
    size = int.from_bytes(data[box:box + 4], "big")
    payload = bytearray(data[box + 8:box + size])
    change(payload)
    out = bytearray(data[:box] + (len(payload) + 8).to_bytes(4, "big") + b"hvcC" + bytes(payload) + data[box + size:])
    delta = len(payload) + 8 - size
    path = [b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stsd"]
    outer = [find_path(data, *path[:i + 1])[0] - 8 for i in range(len(path))]
    for start in outer + [stsd[0] + 8]:
        out[start:start + 4] = (int.from_bytes(out[start:start + 4], "big") + delta).to_bytes(4, "big")
    return bytes(out)


def refuse(work, name, source_bytes, *flags):
    path = work / f"{name}.mp4"
    path.write_bytes(source_bytes)
    out = work / f"{name}.out.mp4"
    bmpeg("-i", str(path), "-c", "copy", *flags, str(out), reject=True)
    assert not out.exists(), f"{name}: output exists after a refusal"


def check_refusals(work, mp4, hvc1, stream):
    good = mp4.read_bytes()
    plain = hvc1.read_bytes()

    def truncate_arrays(p):
        p[22] = 200

    def version(p):
        p[0] = 0

    def zero_length_size(p):
        p[21] = (p[21] & 0xFC)

    def cut(p):
        del p[40:]

    def cut_short(p):
        del p[10:]

    def empty_set(p):
        # A parameter set of length zero where the first array starts.
        p[24:26] = (0).to_bytes(2, "big")

    def huge_set(p):
        p[24:26] = (0xFFFF).to_bytes(2, "big")

    def no_sets(p):
        p[22] = 0
        del p[23:]

    def bad_chroma(p):
        p[16] = 0

    for name, source, change in [
        ("hvcc_array_count", good, truncate_arrays),
        ("hvcc_version", good, version),
        ("hvcc_length_size", good, zero_length_size),
        ("hvcc_cut", good, cut),
        ("hvcc_header_cut", good, cut_short),
        ("hvcc_empty_set", good, empty_set),
        ("hvcc_huge_set", good, huge_set),
        ("hvc1_without_sets", plain, no_sets),
    ]:
        refuse(work, name, patched(source, change))
    # An hvcC box that is gone altogether.
    refuse(work, "hvcc_missing", good.replace(b"hvcC", b"free", 1))
    # Files cut short anywhere.
    for fraction in (3, 2):
        refuse(work, f"cut_{fraction}", good[:len(good) // fraction])
    # Cuts would need a re-encode between key frames, so a copy refuses them.
    refuse(work, "cuts", good, "-ss", "0.2")

    data = stream.read_bytes()
    units = nal_units(data)
    first_slice = next(i for i, u in enumerate(units) if ((u[0] >> 1) & 63) < 32)

    def raw(name, blob, *flags):
        path = work / f"{name}.hevc"
        path.write_bytes(blob)
        out = work / f"{name}.out.mp4"
        bmpeg("-i", str(path), "-c", "copy", *flags, str(out), reject=True)
        assert not out.exists(), f"{name}: output exists after a refusal"

    raw("no_sets", annexb_without(data, {32, 33, 34}))
    raw("no_vps", annexb_without(data, {32}))
    raw("no_sps", annexb_without(data, {33}))
    raw("no_pps", annexb_without(data, {34}))
    raw("no_pictures", annexb_without(data, set(range(0, 32))))
    raw("starts_with_p", b"".join(b"\0\0\0\1" + u for i, u in enumerate(units) if i != first_slice))
    raw("empty", b"")
    raw("garbage", b"\0\0\0\1" + bytes(range(256)) * 4)
    raw("cuts", data, "-ss", "0.2")


# ---------------------------------------------------------------- main

def tests(work):
    plain = make(work, "plain.mp4", bframes=0, audio=False)
    ordered = make(work, "bframes.mp4", bframes=4, audio=True)
    ten = make(work, "ten.mp4", bframes=3, audio=True, pix="yuv420p10le", keyint=8, extra=":open-gop=1")
    ntsc = make(work, "ntsc.mp4", bframes=2, audio=False, rate="30000/1001")
    hvc1 = make(work, "hvc1.mp4", bframes=2, audio=True, tag="hvc1")
    hev1 = make(work, "hev1.mp4", bframes=2, audio=False, tag="hev1")
    # Cropping, colour and pixel shape in the SPS, and parameter sets before every key frame.
    rich = make(work, "rich.mp4", bframes=3, audio=False, size="150x90",
                extra=":colorprim=bt709:transfer=bt709:colormatrix=bt709:range=limited:sar=4:repeat-headers=1:aud=1")
    assert hevc_entry(hvc1)[0] == "hvc1" and hevc_entry(hev1)[0] == "hev1"
    assert any(p["pts"] != p["dts"] for p in probe(ordered)[1]), "fixture has no B-frames"

    yield "MP4 copy without B-frames", lambda: check_mp4_copy(work, plain, "plain", audio=False)
    yield "MP4 copy with B-frames and AAC", lambda: check_mp4_copy(work, ordered, "bframes")
    yield "MP4 copy with -c:v copy keeps the audio", lambda: check_mp4_copy(work, ordered, "cv", ("-c:v", "copy", "-c:a", "copy"))
    yield "MP4 copy with -an", lambda: check_mp4_copy(work, ordered, "an", ("-c", "copy", "-an"), audio=False)
    yield "MP4 copy of Main 10", lambda: check_mp4_copy(work, ten, "ten")
    yield "MP4 copy at 30000/1001", lambda: check_mp4_copy(work, ntsc, "ntsc", audio=False)
    yield "MP4 copy keeps hvc1", lambda: check_mp4_copy(work, hvc1, "hvc1")
    yield "MP4 copy keeps the rotation", lambda: check_rotated(work, ordered)
    yield "MP4 copy keeps hev1", lambda: check_mp4_copy(work, hev1, "hev1", audio=False)

    streams = {}

    def stream(label, source):
        streams[label] = check_stream_copy(work, source, label)

    yield "Annex B copy without B-frames", lambda: stream("s_plain", plain)
    yield "Annex B copy with B-frames", lambda: stream("s_bframes", ordered)
    yield "Annex B copy of Main 10", lambda: stream("s_ten", ten)
    yield "Annex B copy at 30000/1001", lambda: stream("s_ntsc", ntsc)

    def stream_with_audio():
        tone = work / "tone.m4a"
        ffmpeg("-f", "lavfi", "-i", "sine=frequency=330:sample_rate=44100", "-t", "1", "-c:a", "aac", str(tone))
        out = work / "with_audio.mp4"
        bmpeg("-i", str(streams["s_bframes"]), "-i", str(tone), "-c", "copy", str(out))
        assert payloads(out, "0:v:0") == payloads(work / "s_bframes.raw.mp4", "0:v:0")
        assert payloads(out, "0:a:0") == payloads(tone, "0:a:0")
        ffprobe_ok(out)

    yield "Annex B copy with a separate audio file", stream_with_audio
    yield "Annex B copy with cropping, colour and repeated headers", lambda: stream("s_rich", rich)
    yield "Annex B mutations", lambda: check_mutations(work, streams["s_bframes"])
    yield "MP4 mutations", lambda: check_mutations(work, ordered)
    yield "Annex B copy with units after the last picture", lambda: check_trailing_units(work, streams["s_bframes"], ordered)
    yield "Annex B copy with the rate in the VPS", lambda: check_vps_rate(work, streams["s_plain"])
    yield "refusals", lambda: check_refusals(work, ordered, hvc1, streams["s_bframes"])


def main():
    failures = 0
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        for name, run in tests(work):
            try:
                run()
                print(f"ok   {name}")
            except Exception:
                failures += 1
                print(f"FAIL {name}")
                traceback.print_exc()
    print(f"hevc_mp4: {failures} failed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    binary = sys.argv[1]
    assert os.path.isabs(binary), "pass the absolute path of the bmpeg binary"
    main()
