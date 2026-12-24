"""Check an FFV1 Matroska file above 256 MiB through the installed CLI.

Usage: python3 tests/large_mkv.py path/to/bmpeg

FFmpeg makes a small clip with several clusters. A Void element, left as a hole in a sparse file, then
pushes every cluster but the first past 256 MiB, so little disk space is used. bmpeg runs with an empty
PATH, so it cannot call FFmpeg.
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

if len(sys.argv) != 2:
    sys.exit("usage: large_mkv.py BMPEG")
binary = Path(sys.argv[1]).resolve()
if not os.access(binary, os.X_OK):
    sys.exit(f"not an executable: {binary}")

LIMIT = 256 * 1024 * 1024
WIDTH, HEIGHT, RATE, FRAMES = 160, 96, 25, 50
FRAME_BYTES = WIDTH * HEIGHT * 3 // 2

SEGMENT, CLUSTER = 0x18538067, 0x1F43B675
SEEK_HEAD, CUES, VOID, SIMPLE_BLOCK = 0x114D9B74, 0x1C53BB6B, 0xEC, 0xA3


def command(*args):
    result = subprocess.run([str(a) for a in args], stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=120)
    if result.returncode:
        raise RuntimeError(f"{' '.join(map(str, args))}\n{result.stderr.decode(errors='replace')[-2000:]}")
    return result.stdout


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", "-xerror", *args)


def pixels(path):
    return ffmpeg("-i", path, "-map", "0:v:0", "-fps_mode", "passthrough",
                  "-pix_fmt", "yuv420p", "-f", "rawvideo", "-")


def packets(path):
    """The time and content hash of each video packet."""
    document = json.loads(command("ffprobe", "-v", "error", "-select_streams", "v:0", "-show_packets",
                                  "-show_data_hash", "md5", "-of", "json", path))
    return [(round(float(p["pts_time"]) * 1000), p["data_hash"]) for p in document["packets"]]


def bmpeg(*args):
    return subprocess.run([str(binary), *map(str, args)], stdin=subprocess.DEVNULL,
                          env={**os.environ, "PATH": "/nonexistent"}, capture_output=True, timeout=300)


def accept(*args):
    result = bmpeg(*args)
    assert result.returncode == 0, (
        f"bmpeg {' '.join(map(str, args))} exited {result.returncode}: "
        f"{result.stderr.decode(errors='replace')[-1000:]}")
    return result.stdout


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
        yield kind, start, body, after
        start = after


def header(kind, size):
    """An element header whose size takes 8 bytes."""
    return kind.to_bytes((kind.bit_length() + 7) // 8, "big") + (1 << 56 | size).to_bytes(8, "big")


def enlarge(small, large):
    """Writes `small` with a sparse Void after its first cluster.

    Returns the offset of the last cluster's first SimpleBlock payload.
    """
    data = small.read_bytes()
    _, _, segment_at = element(data, 0, len(data))
    kind, start, end = element(data, segment_at, len(data))
    assert kind == SEGMENT and end == len(data), "unexpected fixture layout"
    # The offsets in SeekHead and Cues would be wrong after the move, and both are optional.
    kept = [c for c in children(data, start, end) if c[0] not in (SEEK_HEAD, CUES, VOID)]
    clusters = [i for i, c in enumerate(kept) if c[0] == CLUSTER]
    assert len(clusters) >= 3, f"the fixture has only {len(clusters)} clusters"
    split = clusters[0] + 1
    before = b"".join(data[at:after] for _, at, _, after in kept[:split])
    after_void = b"".join(data[at:after] for _, at, _, after in kept[split:])
    void = header(VOID, LIMIT)

    prefix = data[:segment_at] + header(SEGMENT, len(before) + len(void) + LIMIT + len(after_void)) + before + void
    with large.open("xb") as f:
        f.write(prefix)
        f.seek(LIMIT, os.SEEK_CUR)
        f.write(after_void)
    info = large.stat()
    assert info.st_size == len(prefix) + LIMIT + len(after_void) > LIMIT
    assert info.st_blocks * 512 < 32 * 1024 * 1024, "this file system did not keep the fixture sparse"

    _, at, body, after = kept[clusters[-1]]
    block = next(b for k, _, b, _ in children(data, body, after) if k == SIMPLE_BLOCK)
    moved = sum(c[3] - c[1] for c in kept[split:clusters[-1]]) + block - at
    return len(prefix) + LIMIT + moved


def check_probe(large):
    document = json.loads(accept("--probe", large))
    assert len(document["streams"]) == 1, document
    stream, container = document["streams"][0], document["format"]
    got = [stream[k] for k in ("codec_type", "codec_name", "width", "height", "avg_frame_rate", "nb_frames")]
    assert got == ["video", "ffv1", WIDTH, HEIGHT, f"{RATE}/1", str(FRAMES)], stream
    assert abs(float(stream["duration"]) - FRAMES / RATE) < 0.001, stream
    assert "matroska" in container["format_name"].split(","), container
    assert int(container["size"]) == large.stat().st_size, container


def check_copy(small, large, expected):
    target = Path("out.mkv")
    accept("-i", large, "-c", "copy", target)
    assert pixels(target) == expected, "stream copy changed the decoded frames"
    assert packets(target) == packets(small), "stream copy changed the packets or their times"
    target.unlink()


def check_cuts(large, expected):
    # The first cut crosses the Void, the second lies past it and the last two are open-ended.
    cuts = [(["-ss", "0.08", "-t", "0.6"], 2, 17), (["-ss", "1.2", "-t", "0.4"], 30, 40),
            (["-ss", "1.8"], 45, FRAMES), (["-t", "0.12"], 0, 3)]
    for i, (options, first, last) in enumerate(cuts):
        target = Path(f"cut{i}.y4m")
        accept("-i", large, *options, target)
        want = expected[first * FRAME_BYTES:last * FRAME_BYTES]
        got = pixels(target)
        assert got == want, f"{options}: {len(got) / FRAME_BYTES} frames differ from frames {first} to {last}"
        target.unlink()


def refuse(name, large):
    """Every operation must refuse the file for its content, not its size, and leave no output."""
    present = set(os.listdir())
    for args in (["--probe", large], ["-i", large, "-c", "copy", "bad.mkv"],
                 ["-i", large, "-ss", "1.2", "-t", "0.4", "bad.y4m"]):
        result = bmpeg(*args)
        text = result.stderr.decode(errors="replace")
        assert result.returncode == 1, f"{name}: {args} exited {result.returncode}: {text[-1000:]}"
        assert text.startswith("bmpeg: "), f"{name}: {args}: {text[-1000:]}"
        assert "256 MiB" not in text, f"{name}: {args} was refused for its size: {text}"
        assert not result.stdout, f"{name}: {args} wrote to standard output"
        assert set(os.listdir()) == present, f"{name}: {args} left a file behind"


def check_damage(large, block):
    """Damages the one large file in place and repairs it after each case."""
    size = large.stat().st_size
    with large.open("r+b", buffering=0) as f:
        def read(at, count):
            f.seek(at)
            data = f.read(count)
            assert len(data) == count
            return data

        def write(at, data):
            f.seek(at)
            assert f.write(data) == len(data)

        doctype = read(0, 64).index(b"matroska")
        assert block > LIMIT and read(block, 1) == b"\x81", "expected a block of track 1 past 256 MiB"
        flags = read(block + 3, 1)[0]
        patches = [("wrong document type", doctype, b"notvideo"),
                   ("unknown track past 256 MiB", block, b"\x85"),
                   ("laced block past 256 MiB", block + 3, bytes([flags | 0x02]))]
        for name, at, bad in patches:
            good = read(at, len(bad))
            write(at, bad)
            refuse(name, large)
            write(at, good)

        # Cut inside the last cluster, then inside the Void. Both files stay above 256 MiB.
        for name, keep in [("truncated cluster", block + 8), ("truncated Void", LIMIT + 1)]:
            assert LIMIT < keep < size
            tail = read(keep, size - keep)
            f.truncate(keep)
            refuse(name, large)
            write(keep, tail)
            assert large.stat().st_size == size


def main():
    small, large = Path("small.mkv"), Path("large.mkv")
    ffmpeg("-f", "lavfi", "-i", f"testsrc2=size={WIDTH}x{HEIGHT}:rate={RATE}", "-frames:v", str(FRAMES),
           "-an", "-c:v", "ffv1", "-level", "3", "-g", "1", "-slicecrc", "1", "-pix_fmt", "yuv420p",
           "-cluster_time_limit", "200", small)
    expected = pixels(small)
    assert len(expected) == FRAMES * FRAME_BYTES
    block = enlarge(small, large)
    assert pixels(large) == expected, "FFmpeg does not read the large fixture"

    check_probe(large)
    print("ok probe")
    check_copy(small, large, expected)
    print("ok stream copy")
    check_cuts(large, expected)
    print("ok cuts to Y4M")
    check_damage(large, block)
    print("ok damaged input refused")
    # The repairs above must have restored the file, or a refusal could have had another cause.
    check_probe(large)


with tempfile.TemporaryDirectory(prefix="bmpeg-large-mkv-") as folder:
    previous = os.getcwd()
    os.chdir(folder)
    try:
        main()
    finally:
        os.chdir(previous)
print("large MKV: all checks passed")
