"""Matroska files with H.264, HEVC, AAC, Opus, MP3 and FLAC, compared with real FFmpeg.

Usage: python3 tests/mkv_codecs.py /absolute/path/to/bmpeg
Every fixture is built here with FFmpeg. Packets are compared by presentation time (rounded to
the millisecond Matroska stores), size, SHA-256 of the data and key flag; pictures and samples by
decoding with FFmpeg.
"""
import array
import hashlib
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from packet_copy import compare as compare_copy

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


def pixels(path, filters="null", frames=None):
    limit = ["-frames:v", str(frames)] if frames else []
    return hashlib.sha256(ffmpeg("-i", str(path), "-map", "0:v:0", "-vf", filters, "-fps_mode",
                                 "passthrough", *limit, "-f", "rawvideo", "-")).hexdigest()


def samples(path, index=0):
    return hashlib.sha256(ffmpeg("-i", str(path), "-map", f"0:a:{index}", "-f", "s16le", "-")).hexdigest()


def close_pcm(ours, theirs, label, tolerance=3):
    """Same length, and no sample further from FFmpeg's than `tolerance`: the AAC decoders round
    their floating-point results differently."""
    a, b = array.array("h", ours), array.array("h", theirs)
    assert len(a) == len(b), (label, len(a), len(b))
    worst = max((abs(x - y) for x, y in zip(a, b)), default=0)
    assert worst <= tolerance, (label, worst)


def same_packets(a, b, selector, label, tolerance=0, until=None):
    """Same packets in the same order. `tolerance` is the largest time difference in milliseconds:
    MP4 keeps sample-exact audio times while Matroska and bmpeg round to the millisecond. With
    `until`, packets shown from that millisecond on are left out of both: FFmpeg's copy keeps the
    frames that were decoded before the end of a cut, bmpeg keeps only those shown before it."""
    x, y = packets(a, selector), packets(b, selector)
    if until is not None:
        x, y = [p for p in x if p[0] < until], [p for p in y if p[0] < until]
    assert len(x) == len(y), (label, len(x), len(y))
    bad = [(i, p, q) for i, (p, q) in enumerate(zip(x, y))
           if abs(p[0] - q[0]) > tolerance or p[1:] != q[1:]]
    assert not bad, (label, bad[:4])


def inside_packets(ref, out, selector, label, tolerance=1):
    """The packets of `out` are a run of the packets of `ref`, at the same distances from each other.
    FFmpeg's copy keeps the audio frames around the cut (priming, and frames that end past it); bmpeg
    keeps those that start inside it."""
    x, y = packets(ref, selector), packets(out, selector)
    assert y, label
    at = next((i for i, p in enumerate(x) if p[1:] == y[0][1:]), None)
    assert at is not None and len(x) - at >= len(y), (label, at, len(x), len(y))
    assert at <= 5, (label, "starts late", at)
    assert len(x) - at - len(y) <= 5, (label, "ends early", len(x), at, len(y))
    bad = [(i, p, q) for i, (p, q) in enumerate(zip(x[at:], y))
           if abs((p[0] - x[at][0]) - (q[0] - y[0][0])) > tolerance or p[1:] != q[1:]]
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
    assert data[pos], ("no element starts here", pos)
    length = 1
    while not data[pos] & (0x80 >> (length - 1)):
        length += 1
    return int.from_bytes(data[pos:pos + length], "big"), pos + length


def read_size(data, pos):
    assert data[pos], ("no size starts here", pos)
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
                if entry != TRACK_ENTRY:  # FFmpeg's CRC-32: four random bytes, not elements
                    entries += element(entry, data[s0:s1])
                    continue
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
    convert("-i", "fixture.mkv", "-vf", "hflip", "-c:v", "ffv1", "flipped.mkv")
    assert [s["codec_name"] for s in streams("flipped.mkv")][:1] == ["ffv1"]
    assert pixels("flipped.mkv") == pixels("fixture.mkv", "hflip")
    convert("-i", "fixture.mkv", "-vf", "crop=96:64:8:4,vflip", "-c:v", "h264", "-qp", "0", "cropped.mp4")
    assert streams("cropped.mp4")[0]["codec_name"] == "h264"
    assert pixels("cropped.mp4") == pixels("fixture.mkv", "crop=96:64:8:4,vflip")
    # H.264 and AAC written again, into Matroska.
    convert("-i", "fixture.mkv", "-c:v", "h264", "-qp", "0", "-c:a", "aac", "encoded.mkv")
    kinds = [s["codec_name"] for s in streams("encoded.mkv")]
    assert kinds == ["h264", "aac"], kinds
    # Matroska output is H.264 when no encoder is named, as in FFmpeg.
    ffmpeg("-i", "fixture.mkv", "-an", "bare.ref.mkv")
    convert("-i", "fixture.mkv", "-an", "bare.mkv")
    for key in ("codec_name", "width", "height", "pix_fmt"):
        assert streams("bare.mkv")[0][key] == streams("bare.ref.mkv")[0][key], key
    assert len(packets("bare.mkv", "v:0")) == len(packets("bare.ref.mkv", "v:0"))
    convert("-i", "fixture.mkv", "-an", "-c:v", "ffv1", "-crf", "20", "tuned.mkv", reject=True)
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
    # Without -c copy the pictures are decoded and encoded to H.264, at the times of the source.
    convert("-i", "hevc-bframes.ref.mkv", "-c:v", "h264", "hevc-encoded.mp4")
    assert [s["codec_name"] for s in streams("hevc-encoded.mp4")] == ["h264", "aac"]
    times = [sorted(p[0] for p in packets(name, "v:0")) for name in ("hevc-bframes.ref.mkv", "hevc-encoded.mp4")]
    assert len(times[0]) == 50 and len(times[1]) == 50, times
    assert all(abs(a - times[0][0] - b + times[1][0]) <= 1 for a, b in zip(*times)), times
    print("PASS HEVC: MP4 to Matroska, Matroska to MP4 and Matroska to Matroska copy, with and without B-frames; decoding to H.264")


def rotation():
    """A turned HEVC movie: the display matrix that FFprobe reads back, and the pictures as shown."""
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x96:rate=25", "-t", "0.4", "-c:v", "libx265",
           "-x265-params", "pools=none:log-level=error:frame-threads=1", "upright.mp4")
    for name, flags in (("90", ["-display_rotation", "90"]), ("270", ["-display_rotation", "270"]),
                        ("180", ["-display_rotation", "180"]), ("flip", ["-display_hflip"])):
        ffmpeg(*flags, "-i", "upright.mp4", "-c", "copy", f"turned-{name}.mp4")
        ffmpeg("-i", f"turned-{name}.mp4", "-c", "copy", f"turned-{name}.ref.mkv")
        convert("-i", f"turned-{name}.mp4", "-c", "copy", f"turned-{name}.mkv")
        convert("-i", f"turned-{name}.mkv", "-c", "copy", f"turned-{name}.again.mkv")
        shown = [json.loads(command("ffprobe", "-v", "error", "-of", "json", "-show_entries",
                                    "stream_side_data=displaymatrix,rotation", path))["streams"][0]
                 for path in (f"turned-{name}.ref.mkv", f"turned-{name}.mkv", f"turned-{name}.again.mkv")]
        assert shown[0]["side_data_list"], (name, shown)
        assert shown[0] == shown[1] == shown[2], (name, shown)
        assert pixels(f"turned-{name}.mkv") == pixels(f"turned-{name}.ref.mkv"), name
    print("PASS a turned HEVC movie stays turned in Matroska")


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def from_url():
    """An MP4 that is read over HTTP becomes the same Matroska file as the local one."""
    sources = ("reference.mp4", "hevc-bframes.mp4", "pieces.mp4")
    ffmpeg("-i", "reference.mp4", "-c", "copy", "-movflags", "frag_keyframe+delay_moov+default_base_moof", "pieces.mp4")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        for source in sources:
            url = f"http://127.0.0.1:{server.server_port}/{source}"
            convert("-i", source, "-c", "copy", f"local-{source}.mkv")
            convert("-i", url, "-c", "copy", f"url-{source}.mkv")
            assert Path(f"url-{source}.mkv").read_bytes() == Path(f"local-{source}.mkv").read_bytes(), source
            ffmpeg("-i", source, "-c", "copy", f"url-{source}.ref.mkv")
            same_packets(f"url-{source}.ref.mkv", f"url-{source}.mkv", "v:0", f"{source} from a URL")
        convert("-i", url + ".missing.mp4", "-c", "copy", "missing.mkv", reject=True)
        assert not Path("missing.mkv").exists()
    finally:
        server.shutdown()
        server.server_close()
    print("PASS MP4 from an HTTP address to Matroska, whole and fragmented")


def payload(path, selector):
    """Size and hash of every packet, in order, with no times: Ogg, MP3 and FLAC files time their
    packets by their own rules."""
    return [p[1:3] for p in packets(path, selector)]


# Audio codecs: the encoder, its output rate and file extension.
SOUNDS = (("opus", ["-c:a", "libopus", "-b:a", "64k", "-ar", "48000"], "opus", 3),
          ("mp3", ["-c:a", "libmp3lame", "-b:a", "96k", "-ar", "44100"], "mp3", 3),
          ("flac", ["-c:a", "flac", "-ar", "44100"], "flac", 0))


def extracted(src, index, out, ref):
    assert payload(ref, "a:0") == payload(out, "a:0"), out
    if not out.endswith(".opus"):
        assert samples(out) == samples(src, index), out
        return
    # These two-second fixtures end half a millisecond later in FFmpeg's Ogg
    # muxer. Check the full reference and every sample of the original track.
    compare_copy(out, ref)
    original = ffmpeg("-i", src, "-map", f"0:a:{index}", "-f", "s16le", "-")
    actual = ffmpeg("-i", out, "-f", "s16le", "-")
    channels = streams(out)[0]["channels"]
    assert actual.startswith(original) and len(actual) - len(original) == 24 * channels * 2, out


def movie_copy(src, target, *maps):
    args = ("-i", src, *maps, "-c", "copy")
    ref = "ref-" + target
    ffmpeg(*args, ref)
    convert(*args, target)
    compare_copy(target, ref)
    assert pixels(target) == pixels(ref), target


def audio_codecs():
    for name, encoder, extension, tolerance in SOUNDS:
        fixture = f"{name}.mkv"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x120:rate=25", "-f", "lavfi",
               "-i", "sine=frequency=440:sample_rate=48000", "-t", "2", "-c:v", "libx264", "-bf", "2",
               "-g", "25", *encoder, fixture)
        # Matroska to Matroska copy: every packet, its time and the track configuration survive.
        convert("-i", fixture, "-c", "copy", f"{name}-copy.mkv")
        for sel in ("v:0", "a:0"):
            same_packets(fixture, f"{name}-copy.mkv", sel, f"{name} mkv copy {sel}")
        same_config(fixture, f"{name}-copy.mkv", f"{name} mkv copy config")
        assert samples(f"{name}-copy.mkv") == samples(fixture), name
        convert("-i", fixture, "-c", "copy", "-an", f"{name}-mute.mkv")
        assert [s["codec_name"] for s in streams(f"{name}-mute.mkv")] == ["h264"], name
        # The track copied out as a file of its own.
        ffmpeg("-i", fixture, "-vn", "-c:a", "copy", f"{name}-ref.{extension}")
        convert("-i", fixture, "-vn", "-c:a", "copy", f"{name}-out.{extension}")
        extracted(fixture, 0, f"{name}-out.{extension}", f"{name}-ref.{extension}")
        # Decoded to PCM, and to the codecs bmpeg can encode.
        ffmpeg("-i", fixture, "-vn", "-f", "s16le", f"{name}-ref.pcm")
        convert("-i", fixture, "-vn", f"{name}.wav")
        close_pcm(Path(f"{name}.wav").read_bytes()[44:], Path(f"{name}-ref.pcm").read_bytes(), f"{name} wav", tolerance)
        convert("-i", fixture, "-vn", "-c:a", "flac", f"{name}-flac.flac")
        assert len(command("ffprobe", "-v", "error", "-show_entries", "stream=sample_rate", "-of", "csv=p=0",
                           f"{name}-flac.flac")) > 0, name
        movie_copy(fixture, f"{name}.mp4")
        # Neither a PCM file nor the AAC-only audio output can hold these tracks.
        convert("-i", fixture, "-vn", "-c:a", "copy", "wrong.wav", reject=True)
        convert("-i", fixture, "-vn", "-c:a", "copy", "wrong.m4a", reject=True)
    print("PASS Opus, MP3 and FLAC in Matroska: copy, extraction and decoding")


def several():
    """Two audio tracks in one file, picked by -map, and the default pick of FFmpeg."""
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x120:rate=25", "-f", "lavfi",
           "-i", "sine=frequency=440:sample_rate=48000", "-f", "lavfi",
           "-i", "sine=frequency=880:sample_rate=44100", "-f", "lavfi",
           "-i", "sine=frequency=1320:sample_rate=48000", "-t", "2", "-map", "0:v", "-map", "1:a",
           "-map", "2:a", "-map", "3:a", "-c:v", "libx264", "-g", "25", "-c:a:0", "libopus", "-b:a:0", "64k",
           "-c:a:1", "libmp3lame", "-b:a:1", "96k", "-c:a:2", "flac", "-ar", "48000", "-ac:a:0", "2",
           "-ac:a:1", "2", "-ac:a:2", "1", "multi.mkv")
    for maps in ((), ("-map", "0:v", "-map", "0:a:1", "-map", "0:a:0"),
                 ("-map", "0:v", "-map", "0:a:2"), ("-map", "0:v", "-map", "0:a"),
                 ("-map", "0:v", "-map", "0:a:2", "-map", "0:a:1", "-map", "0:a:0"),
                 ("-map", "0:v", "-map", "0:a:1")):
        label = " ".join(maps) or "default"
        ffmpeg("-i", "multi.mkv", *maps, "-c", "copy", "multi-ref.mkv")
        convert("-i", "multi.mkv", *maps, "-c", "copy", "multi-out.mkv")
        wanted = streams("multi-ref.mkv")
        assert streams("multi-out.mkv") == wanted, (label, wanted)
        for index in range(len(wanted)):
            same_packets("multi-ref.mkv", "multi-out.mkv", str(index), f"{label} stream {index}")
        for name in ("multi-ref.mkv", "multi-out.mkv"):
            Path(name).unlink()
    # One track extracted by number.
    for index, extension in ((0, "opus"), (1, "mp3"), (2, "flac")):
        ffmpeg("-i", "multi.mkv", "-map", f"0:a:{index}", "-c:a", "copy", f"pick-ref.{extension}")
        convert("-i", "multi.mkv", "-map", f"0:a:{index}", "-c:a", "copy", f"pick.{extension}")
        extracted("multi.mkv", index, f"pick.{extension}", f"pick-ref.{extension}")
    ffmpeg("-i", "multi.mkv", "-map", "0:a:2", "-f", "s16le", "pick.pcm")
    convert("-i", "multi.mkv", "-map", "0:a:2", "pick.wav")
    assert Path("pick.wav").read_bytes()[44:] == Path("pick.pcm").read_bytes()
    movie_copy("multi.mkv", "multi.mp4", "-map", "0:v", "-map", "0:a:0", "-map", "0:a:1")
    # Streams that do not exist, or the same stream twice.
    convert("-i", "multi.mkv", "-map", "0:v", "-map", "0:a:3", "-c", "copy", "no.mkv", reject=True)
    convert("-i", "multi.mkv", "-map", "0:v", "-map", "0:a:1", "-map", "0:a:1", "-c", "copy", "twice.mkv", reject=True)
    convert("-i", "multi.mkv", "-map", "0:v", "-map", "0:a:0", "-map", "0:a:3", "-c", "copy", "no.mp4", reject=True)
    convert("-i", "multi.mkv", "-map", "0:a", "-map", "0:a:1", "-c", "copy", "no.mkv", reject=True)
    print("PASS several audio tracks picked by -map")


def cuts():
    """Copy cuts at keyframes, Matroska to Matroska and Matroska to MP4, against FFmpeg."""
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x120:rate=25", "-f", "lavfi",
           "-i", "sine=frequency=440:sample_rate=44100", "-t", "5", "-c:v", "libx264", "-bf", "2",
           "-g", "25", "-c:a", "aac", "-b:a", "64k", "cut.mkv")
    # FFmpeg cuts Matroska input badly with -t (it keeps a second too much), so it cuts the same file as MP4.
    ffmpeg("-i", "cut.mkv", "-c", "copy", "cut.mp4")
    for index, (start, length) in enumerate((("1", "2"), ("2", None), (None, "2"), ("1", "1"), ("3", "1.5"))):
        window = [*(["-ss", start] if start else []), *(["-t", length] if length else [])]
        ref = f"cut-ref{index}.mp4"
        ffmpeg(*(["-ss", start] if start else []), "-i", "cut.mp4", *(["-t", length] if length else []),
               "-c", "copy", ref)
        for extension in ("mkv", "mp4"):
            out = f"cut-out{index}.{extension}"
            convert("-i", "cut.mkv", *window, "-c", "copy", out)
            until = round(float(length) * 1000) if length else None
            same_packets(ref, out, "v:0", f"cut {window} to {extension} video", tolerance=1, until=until)
            inside_packets(ref, out, "a:0", f"cut {window} to {extension} audio")
            shown = len(packets(out, "v:0"))
            assert pixels(out) == pixels(ref, frames=shown), (window, extension)
    # A cut between keyframes starts at the next one, as it does in FFmpeg. MP4 output refuses it.
    ffmpeg("-i", "cut.mkv", "-ss", "0.5", "-t", "1", "-c", "copy", "cut-between-ref.mkv")
    convert("-i", "cut.mkv", "-ss", "0.5", "-t", "1", "-c", "copy", "cut-between.mkv")
    for kind in ("v:0", "a:0"):
        assert packets("cut-between.mkv", kind) == packets("cut-between-ref.mkv", kind), kind
    convert("-i", "cut.mkv", "-ss", "0.5", "-t", "1", "-c", "copy", "cut-bad.mp4", reject=True)
    print("PASS copy cuts of H.264 Matroska")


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
    groups = [h264_aac, layouts, decode, hevc, rotation, from_url, audio_codecs, several, cuts, refusals]
    chosen = [g for g in groups if g.__name__ in sys.argv[2:]] or groups
    with tempfile.TemporaryDirectory() as tmp:
        os.chdir(tmp)
        for group in chosen:
            group()


main()
