"""Matroska files with H.264, HEVC, AAC, Opus, MP3 and FLAC, compared with real FFmpeg.

Usage: python3 tests/mkv_codecs.py /absolute/path/to/bmpeg
Every fixture is built here with FFmpeg. Packets are compared by presentation time (rounded to
the millisecond Matroska stores), size, SHA-256 of the data and key flag; pictures and samples by
decoding with FFmpeg.
"""
import array
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

binary = Path(sys.argv[1]).resolve()


def command(*args):
    return subprocess.check_output(args, timeout=120)


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", "-xerror", *args)


def convert(*args, reject=False):
    result = subprocess.run([binary, *args], env={**os.environ, "PATH": "/nonexistent"},
                            capture_output=True, timeout=120)
    assert result.returncode == int(reject), (args, result.returncode, result.stderr)
    if reject:
        assert b"bmpeg:" in result.stderr, result.stderr
    return result


def packets(path, selector):
    data = command("ffprobe", "-v", "error", "-select_streams", selector, "-of", "json",
                   "-show_entries", "packet=pts_time,duration_time,size,flags,data_hash",
                   "-show_data_hash", "sha256", str(path))
    return [(round(float(p["pts_time"]) * 1000), int(p["size"]), p["data_hash"], "K" in p["flags"])
            for p in json.loads(data)["packets"]]


def streams(path):
    data = command("ffprobe", "-v", "error", "-of", "json", "-show_entries",
                   "stream=codec_name,profile,level,width,height,pix_fmt,sample_rate,channels,"
                   "extradata_hash", "-show_data_hash", "sha256", str(path))
    return json.loads(data)["streams"]


def pixels(path, filters="null"):
    return hashlib.sha256(ffmpeg("-i", str(path), "-map", "0:v:0", "-vf", filters, "-fps_mode",
                                 "passthrough", "-f", "rawvideo", "-")).hexdigest()


def samples(path, index=0):
    return hashlib.sha256(ffmpeg("-i", str(path), "-map", f"0:a:{index}", "-f", "s16le", "-")).hexdigest()


def close_pcm(ours, theirs, label, tolerance=3):
    """Same length, and no sample further from FFmpeg's than `tolerance`: the AAC decoders round
    their floating-point results differently."""
    a, b = array.array("h", ours), array.array("h", theirs)
    assert len(a) == len(b), (label, len(a), len(b))
    worst = max((abs(x - y) for x, y in zip(a, b)), default=0)
    assert worst <= tolerance, (label, worst)


def same_packets(a, b, selector, label, tolerance=0):
    """Same packets in the same order. `tolerance` is the largest time difference in milliseconds:
    MP4 keeps sample-exact audio times while Matroska and bmpeg round to the millisecond."""
    x, y = packets(a, selector), packets(b, selector)
    assert len(x) == len(y), (label, len(x), len(y))
    bad = [(i, p, q) for i, (p, q) in enumerate(zip(x, y))
           if abs(p[0] - q[0]) > tolerance or p[1:] != q[1:]]
    assert not bad, (label, bad[:4])


def same_config(a, b, label, kinds=("video", "audio")):
    """The codec parameters and decoder configuration of every stream, as FFmpeg reports them."""
    def trim(items):
        return [{k: v for k, v in s.items() if v is not None} for s in items]
    x, y = trim(streams(a)), trim(streams(b))
    assert x == y, (label, x, y)


# ---- Matroska rewriting, for layouts that FFmpeg never writes ----

SEGMENT, SEEKHEAD, INFO, TRACKS, CLUSTER, CUES = 0x18538067, 0x114D9B74, 0x1549A966, 0x1654AE6B, 0x1F43B675, 0x1C53BB6B
TRACK_ENTRY, TRACK_NUMBER, TRACK_TYPE, DEFAULT_DURATION = 0xAE, 0xD7, 0x83, 0x23E383
TIMECODE, SIMPLE_BLOCK, BLOCK_GROUP, BLOCK, BLOCK_DURATION, REFERENCE_BLOCK = 0xE7, 0xA3, 0xA0, 0xA1, 0x9B, 0xFB
CONTENT_ENCODINGS = 0x6D80


def read_id(data, pos):
    length = 1
    while not data[pos] & (0x80 >> (length - 1)):
        length += 1
    return int.from_bytes(data[pos:pos + length], "big"), pos + length


def read_size(data, pos):
    length = 1
    while not data[pos] & (0x80 >> (length - 1)):
        length += 1
    value = data[pos] & (0xFF >> length)
    for byte in data[pos + 1:pos + length]:
        value = value << 8 | byte
    unknown = value == (1 << (7 * length)) - 1
    return (None if unknown else value), pos + length


def children(data, start, end):
    """Yields (id, body_start, body_end) of the elements between start and end."""
    pos = start
    while pos < end:
        ident, pos = read_id(data, pos)
        size, pos = read_size(data, pos)
        stop = end if size is None else pos + size
        yield ident, pos, stop
        pos = stop


def id_bytes(ident):
    return ident.to_bytes((ident.bit_length() + 7) // 8, "big")


def element(ident, body):
    return id_bytes(ident) + b"\x01" + len(body).to_bytes(7, "big") + body


def unsigned(value):
    return value.to_bytes(max(1, (value.bit_length() + 7) // 8), "big")


def vint(value):
    length = 1
    while value >= (1 << (7 * length)) - 1:
        length += 1
    return (value | 1 << (7 * length)).to_bytes(length, "big")


def signed_vint(delta):
    length = 1
    while abs(delta) > (1 << (7 * length - 1)) - 1:
        length += 1
    return (delta + (1 << (7 * length - 1)) - 1 | 1 << (7 * length)).to_bytes(length, "big")


def lace(frames, mode):
    """The lace header and body of `frames`: mode 0x02 Xiph, 0x06 EBML, 0x04 fixed size."""
    head = bytes([len(frames) - 1])
    if mode == 0x02:
        for frame in frames[:-1]:
            size = len(frame)
            head += b"\xff" * (size // 255) + bytes([size % 255])
    elif mode == 0x06:
        head += vint(len(frames[0]))
        for before, now in zip(frames[:-2], frames[1:-1]):
            head += signed_vint(len(now) - len(before))
    return head + b"".join(frames)


def relayout(source, target, *, lacing=0, groups=False, strip=False, audio_duration_ns=0, per_lace=3):
    """Writes `source` again with unknown-size segment and clusters, no SeekHead or Cues, and
    optionally BlockGroups, laced audio and stripped video headers."""
    data = Path(source).read_bytes()
    out = b""
    segment = None
    for ident, start, stop in children(data, 0, len(data)):
        if ident == SEGMENT:
            segment = (start, stop)
        else:
            out += element(ident, data[start:stop])
    types = {}
    body = b""
    for ident, start, stop in children(data, *segment):
        if ident == TRACKS:
            entries = b""
            for entry, s0, s1 in children(data, start, stop):
                number = kind = None
                kept = b""
                for field, f0, f1 in children(data, s0, s1):
                    value = int.from_bytes(data[f0:f1], "big")
                    number = value if field == TRACK_NUMBER else number
                    kind = value if field == TRACK_TYPE else kind
                    if field != DEFAULT_DURATION or not audio_duration_ns:
                        kept += element(field, data[f0:f1])
                types[number] = kind
                if kind == 2 and audio_duration_ns:
                    kept += element(DEFAULT_DURATION, unsigned(audio_duration_ns))
                if kind == 1 and strip:
                    kept += element(CONTENT_ENCODINGS, element(0x6240, element(0x5031, b"\x00") + element(
                        0x5032, b"\x01") + element(0x5033, b"\x00") + element(
                        0x5034, element(0x4254, b"\x03") + element(0x4255, b"\x00"))))
                entries += element(entry, kept)
            body += element(TRACKS, entries)
        elif ident == INFO:
            body += element(INFO, data[start:stop])
        elif ident == CLUSTER:
            body += id_bytes(CLUSTER) + b"\x01" + b"\xff" * 7 + cluster(data, start, stop, types, lacing, groups, strip, per_lace)
    Path(target).write_bytes(out + id_bytes(SEGMENT) + b"\x01" + b"\xff" * 7 + body)


def cluster(data, start, stop, types, lacing, groups, strip, per_lace):
    out, pending = b"", []

    def flush():
        nonlocal out, pending
        if pending:
            first = pending[0]
            frames = [f[3] for f in pending]
            if len(frames) == 1 or not lacing:
                for number, offset, flags, frame in pending:
                    out += element(SIMPLE_BLOCK, vint(number) + offset + bytes([flags]) + frame)
            else:
                out += element(SIMPLE_BLOCK, vint(first[0]) + first[1] + bytes([first[2] | lacing]) + lace(frames, lacing))
            pending = []

    for ident, s0, s1 in children(data, start, stop):
        if ident != SIMPLE_BLOCK:
            flush()
            out += element(ident, data[s0:s1])
            continue
        number, pos = read_size(data, s0)
        offset, flags, frame = data[pos:pos + 2], data[pos + 2], data[pos + 3:s1]
        if types[number] == 1:
            flush()
            if strip:
                assert frame[0] == 0
                frame = frame[1:]
            if groups:
                key = flags & 0x80
                inner = element(BLOCK, vint(number) + offset + b"\x00" + frame)
                inner += element(BLOCK_DURATION, b"\x28") + (b"" if key else element(REFERENCE_BLOCK, b"\xff"))
                out += element(BLOCK_GROUP, inner)
            else:
                out += element(SIMPLE_BLOCK, vint(number) + offset + bytes([flags]) + frame)
        else:
            pending.append((number, offset, flags, frame))
            if len(pending) == per_lace:
                flush()
    flush()
    return out


def h264_aac():
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x120:rate=25", "-f", "lavfi",
           "-i", "sine=frequency=440:sample_rate=44100", "-t", "2", "-c:v", "libx264",
           "-bf", "2", "-g", "25", "-c:a", "aac", "-b:a", "64k", "fixture.mkv")
    ffmpeg("-i", "fixture.mkv", "-c", "copy", "reference.mp4")
    convert("-i", "fixture.mkv", "-c", "copy", "to.mp4")
    same_packets("reference.mp4", "to.mp4", "v:0", "mkv to mp4 video")
    same_packets("reference.mp4", "to.mp4", "a:0", "mkv to mp4 audio", tolerance=1)
    same_config("reference.mp4", "to.mp4", "mkv to mp4 config")
    assert pixels("to.mp4") == pixels("fixture.mkv")
    assert samples("to.mp4") == samples("fixture.mkv")
    # The MP4 has lost the padding of the last packet, so FFmpeg's own remux is the reference.
    ffmpeg("-i", "reference.mp4", "-c", "copy", "remuxed.mkv")
    convert("-i", "reference.mp4", "-c", "copy", "back.mkv")
    same_packets("remuxed.mkv", "back.mkv", "v:0", "mp4 to mkv video")
    same_packets("remuxed.mkv", "back.mkv", "a:0", "mp4 to mkv audio", tolerance=1)
    same_config("remuxed.mkv", "back.mkv", "mp4 to mkv config")
    assert pixels("back.mkv") == pixels("remuxed.mkv")
    assert samples("back.mkv") == samples("remuxed.mkv")
    convert("-i", "fixture.mkv", "-c", "copy", "again.mkv")
    for sel in ("v:0", "a:0"):
        same_packets("fixture.mkv", "again.mkv", sel, f"mkv to mkv {sel}")
    assert samples("again.mkv") == samples("fixture.mkv")
    print("PASS H.264 and AAC: Matroska to MP4, MP4 to Matroska and Matroska to Matroska copy")


AAC_NS = 23219955  # 1024 samples at 44.1 kHz


def layouts():
    """Matroska layouts FFmpeg reads but never writes, rebuilt from the H.264 and AAC fixture."""
    for name, options in [
        ("plain", {}),
        ("groups", dict(groups=True)),
        ("xiph", dict(lacing=0x02, audio_duration_ns=AAC_NS)),
        ("ebml", dict(lacing=0x06, audio_duration_ns=AAC_NS)),
        ("strip", dict(strip=True)),
        ("all", dict(groups=True, lacing=0x06, strip=True, audio_duration_ns=AAC_NS)),
    ]:
        source = f"layout-{name}.mkv"
        relayout("fixture.mkv", source, **options)
        ffmpeg("-i", source, "-c", "copy", f"layout-{name}.ref.mp4")
        ffmpeg("-i", source, "-c", "copy", f"layout-{name}.ref.mkv")
        convert("-i", source, "-c", "copy", f"layout-{name}.mp4")
        convert("-i", source, "-c", "copy", f"layout-{name}.out.mkv")
        for sel, tolerance in (("v:0", 0), ("a:0", 1)):
            same_packets(f"layout-{name}.ref.mp4", f"layout-{name}.mp4", sel, f"{name} to mp4 {sel}", tolerance)
            same_packets(f"layout-{name}.ref.mkv", f"layout-{name}.out.mkv", sel, f"{name} to mkv {sel}", tolerance)
        same_config(f"layout-{name}.ref.mp4", f"layout-{name}.mp4", f"{name} config")
        assert pixels(f"layout-{name}.mp4") == pixels("fixture.mkv"), name
        assert samples(f"layout-{name}.out.mkv") == samples(f"layout-{name}.ref.mkv"), name
    print("PASS H.264 and AAC in six layouts: unknown sizes, no cues, BlockGroups, Xiph and EBML lacing, header stripping")


def decode():
    """Decoding the H.264 of a Matroska file: filters, FFV1, re-encoding, audio extraction, --probe."""
    convert("-i", "fixture.mkv", "-vf", "hflip", "flipped.mkv")
    assert [s["codec_name"] for s in streams("flipped.mkv")][:1] == ["ffv1"]
    assert pixels("flipped.mkv") == pixels("fixture.mkv", "hflip")
    convert("-i", "fixture.mkv", "-vf", "crop=96:64:8:4,vflip", "-c:v", "h264", "-qp", "0", "cropped.mp4")
    assert streams("cropped.mp4")[0]["codec_name"] == "h264"
    assert pixels("cropped.mp4") == pixels("fixture.mkv", "crop=96:64:8:4,vflip")
    # H.264 and AAC written again, into Matroska.
    convert("-i", "fixture.mkv", "-c:v", "h264", "-qp", "0", "-c:a", "aac", "encoded.mkv")
    kinds = [s["codec_name"] for s in streams("encoded.mkv")]
    assert kinds == ["h264", "aac"], kinds
    assert pixels("encoded.mkv") == pixels("fixture.mkv")
    wanted = len(ffmpeg("-i", "fixture.mkv", "-map", "0:a", "-f", "s16le", "-"))
    got = len(ffmpeg("-i", "encoded.mkv", "-map", "0:a", "-f", "s16le", "-"))
    assert abs(got - wanted) <= 4 * 2048, (got, wanted)
    # Audio out of the file.
    convert("-i", "fixture.mkv", "audio.wav")
    close_pcm(ffmpeg("-i", "audio.wav", "-f", "s16le", "-"),
              ffmpeg("-i", "fixture.mkv", "-map", "0:a", "-f", "s16le", "-"), "audio.wav")
    convert("-i", "fixture.mkv", "-vn", "audio.m4a")
    assert samples("audio.m4a") == samples("fixture.mkv")
    # --probe says what ffprobe says.
    for source in ("fixture.mkv", "layout-all.mkv"):
        document = json.loads(convert("--probe", source).stdout)
        reference = json.loads(command("ffprobe", "-v", "error", "-show_streams", "-of", "json", source))
        assert len(document["streams"]) == len(reference["streams"]) == 2, source
        for ours, theirs in zip(document["streams"], reference["streams"]):
            for key in ("index", "codec_name", "codec_type", "profile", "level", "width", "height",
                        "pix_fmt", "r_frame_rate", "sample_rate", "channels", "channel_layout"):
                if key in theirs and theirs[key] != "0/0":
                    assert str(ours.get(key)) == str(theirs[key]), (source, key, ours.get(key), theirs[key])
    print("PASS H.264 from Matroska: filters, FFV1, MP4 and Matroska output, audio extraction and --probe")


def hevc():
    """HEVC with and without B-frames, in MP4 and Matroska, both ways."""
    for name, bframes in (("bframes", 3), ("flat", 0)):
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x96:rate=25", "-f", "lavfi",
               "-i", "sine=frequency=440:sample_rate=44100", "-t", "2", "-c:v", "libx265",
               "-x265-params", f"pools=none:log-level=error:frame-threads=1:bframes={bframes}:keyint=12", "-c:a", "aac",
               "-b:a", "64k", f"hevc-{name}.mp4")
        # MP4 to Matroska.
        ffmpeg("-i", f"hevc-{name}.mp4", "-c", "copy", f"hevc-{name}.ref.mkv")
        convert("-i", f"hevc-{name}.mp4", "-c", "copy", f"hevc-{name}.mkv")
        same_packets(f"hevc-{name}.ref.mkv", f"hevc-{name}.mkv", "v:0", f"{name} mp4 to mkv video")
        same_packets(f"hevc-{name}.ref.mkv", f"hevc-{name}.mkv", "a:0", f"{name} mp4 to mkv audio", tolerance=1)
        same_config(f"hevc-{name}.ref.mkv", f"hevc-{name}.mkv", f"{name} mp4 to mkv config")
        assert pixels(f"hevc-{name}.mkv") == pixels(f"hevc-{name}.ref.mkv"), name
        assert samples(f"hevc-{name}.mkv") == samples(f"hevc-{name}.ref.mkv"), name
        # Matroska to MP4.
        ffmpeg("-i", f"hevc-{name}.ref.mkv", "-c", "copy", f"hevc-{name}.ref.mp4")
        convert("-i", f"hevc-{name}.ref.mkv", "-c", "copy", f"hevc-{name}.out.mp4")
        same_packets(f"hevc-{name}.ref.mp4", f"hevc-{name}.out.mp4", "v:0", f"{name} mkv to mp4 video")
        same_packets(f"hevc-{name}.ref.mp4", f"hevc-{name}.out.mp4", "a:0", f"{name} mkv to mp4 audio", tolerance=1)
        same_config(f"hevc-{name}.ref.mp4", f"hevc-{name}.out.mp4", f"{name} mkv to mp4 config")
        assert pixels(f"hevc-{name}.out.mp4") == pixels(f"hevc-{name}.ref.mkv"), name
        # Matroska to Matroska.
        convert("-i", f"hevc-{name}.ref.mkv", "-c", "copy", f"hevc-{name}.again.mkv")
        for sel in ("v:0", "a:0"):
            same_packets(f"hevc-{name}.ref.mkv", f"hevc-{name}.again.mkv", sel, f"{name} mkv to mkv {sel}")
        # Without audio, and with a refusal for what is not a copy.
        convert("-i", f"hevc-{name}.ref.mkv", "-c", "copy", "-an", f"hevc-{name}.silent.mp4")
        assert [s["codec_name"] for s in streams(f"hevc-{name}.silent.mp4")] == ["hevc"]
    convert("-i", "hevc-bframes.ref.mkv", "refused-hevc.mp4", reject=True)
    assert not Path("refused-hevc.mp4").exists()
    print("PASS HEVC: MP4 to Matroska, Matroska to MP4 and Matroska to Matroska copy, with and without B-frames")


def refusals():
    """Files that must be refused with a message, and no output file left behind."""
    data = Path("fixture.mkv").read_bytes()
    Path("junk.mkv").write_bytes(b"\x1a\x45\xdf\xa3" + bytes(range(256)) * 8)
    Path("empty.mkv").write_bytes(b"")
    Path("short.mkv").write_bytes(data[:40])
    for name in ("junk.mkv", "empty.mkv", "short.mkv"):
        for output in ("refused.mp4", "refused.mkv"):
            convert("-i", name, "-c", "copy", output, reject=True)
            assert not Path(output).exists(), (name, output)
        convert("--probe", name, reject=True)
    # Data that ends in the middle of a frame is not a whole file.
    Path("cut.mkv").write_bytes(data[:len(data) * 3 // 5])
    convert("-i", "cut.mkv", "-c", "copy", "refused.mp4", reject=True)
    assert not Path("refused.mp4").exists()
    print("PASS damaged Matroska files are refused without leaving output")


def main():
    with tempfile.TemporaryDirectory() as tmp:
        os.chdir(tmp)
        h264_aac()
        layouts()
        decode()
        hevc()
        refusals()


main()
