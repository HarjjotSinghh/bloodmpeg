"""Stream copy between MPEG-TS, Matroska and MP4 for files of any size, compared with real FFmpeg.

Usage: python3 tests/large_ts.py /absolute/path/to/bmpeg [part of a test name]

FFmpeg makes the fixtures and the reference files with its own stream copy. bmpeg runs with an empty
PATH. For every stream the payloads (SHA-256), sizes, key flags, times and languages must be the same.
The large files hold more than 256 MiB of picture data, and the peak memory of bmpeg is measured.
"""
import functools
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

X264 = "-c:v libx264 -preset ultrafast -pix_fmt yuv420p".split()
X265 = "-c:v libx265 -preset ultrafast -pix_fmt yuv420p -x265-params".split()
ENV = {**os.environ, "PATH": "/nonexistent"}
# The peak resident memory that a copy may use, whatever the size of the file.
MEMORY = 160 << 20


def command(*args, **more):
    return subprocess.check_output([str(a) for a in args], timeout=600, **more)


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", "-xerror", *args)


def bmpeg(*args, reject="", stdin=None):
    """Runs the tool. `reject` is a word of the refusal, which must exit with 1 and leave no output."""
    result = subprocess.run([binary, *map(str, args)], env=ENV, stdin=stdin or subprocess.DEVNULL,
                            capture_output=True, timeout=600)
    if reject:
        assert result.returncode == 1 and b"bmpeg:" in result.stderr, (args, result.returncode, result.stderr)
        assert reject.encode() in result.stderr, (reject, result.stderr)
        assert not Path(args[-1]).exists(), args
        assert not list(Path(args[-1]).parent.glob("*.tmp.*")), args
    else:
        assert result.returncode == 0, (args, result.returncode, result.stderr[-2000:])
    return result.stdout


def peak(*args):
    """Runs the tool and returns its peak resident memory in bytes."""
    pid = os.posix_spawn(binary, [binary, *map(str, args)], ENV)
    _, status, used = os.wait4(pid, 0)
    assert os.waitstatus_to_exitcode(status) == 0, args
    # macOS counts bytes, Linux counts kibibytes.
    return used.ru_maxrss * (1 if sys.platform == "darwin" else 1024)


def streams(path):
    """Codec, and language where the container keeps one, of every stream, with its packets."""
    data = json.loads(command("ffprobe", "-v", "error", "-of", "json", "-show_data_hash", "sha256", "-show_entries",
                              "stream=index,codec_name,codec_type:stream_tags=language:"
                              "packet=stream_index,pts_time,dts_time,size,flags,data_hash", path))
    out = [((s["codec_name"], s.get("tags", {}).get("language", "und")), s["codec_type"], []) for s in data["streams"]]
    for p in data["packets"]:
        out[p["stream_index"]][2].append((float(p["pts_time"]), float(p.get("dts_time", "nan")), int(p["size"]),
                                          p["flags"][0], p["data_hash"]))
    return out


def units(path, codec):
    """Size and hash of what every picture holds, then of the parameter sets, whatever the length of
    the start codes and the place of the parameter sets inside a picture are."""
    out = []
    for rule in (("remove_types=7-9", "pass_types=7-8") if codec == "h264" else ("remove_types=32-35", "pass_types=32-34")):
        text = ffmpeg("-i", path, "-map", "0:v:0", "-c", "copy", "-bsf:v", f"filter_units={rule}", "-f", "framehash", "-").decode()
        out.append([line.split(",")[4:] for line in text.splitlines() if line and line[0] != "#"])
    return out


def same(ours, theirs, slack=0.0015, dts=True, trail=0):
    """The same streams with the same packets at the same times. `trail` packets may be missing or
    more at the end of a sound stream, where a cut falls inside a frame. In a transport stream the
    pictures are compared unit by unit."""
    a, b = streams(ours), streams(theirs)
    assert [s[0] for s in a] == [s[0] for s in b], ([s[0] for s in a], [s[0] for s in b])
    for (name, kind, x), (_, _, y) in zip(a, b):
        room = trail if kind == "audio" else 0
        assert abs(len(x) - len(y)) <= room and x, (name, len(x), len(y))
        for i, (p, q) in enumerate(zip(x, y)):
            plain = kind == "video" and Path(ours).suffix == ".ts"
            assert (p[3] == q[3] if plain else p[2:] == q[2:]) and abs(p[0] - q[0]) <= slack, (name, i, p, q)
            assert not dts or kind != "video" or abs(p[1] - q[1]) <= slack, (name, i, p, q)
        if kind == "video" and Path(ours).suffix == ".ts":
            assert units(ours, name[0]) == units(theirs, name[0]), name


def same_stamps(ours, source, slack=0.0015):
    """Every packet is as far from the first picture as in the source."""
    a, b = ([[p[0] for p in s[2]] for s in streams(path)] for path in (ours, source))
    assert [len(x) for x in a] == [len(x) for x in b]
    for x, y in zip(a, b):
        for i, (p, q) in enumerate(zip(x, y)):
            assert abs((p - min(a[0])) - (q - min(b[0]))) <= slack, (i, p, q)


def decoded(path, kind):
    return hashlib.sha256(ffmpeg("-i", path, "-map", f"0:{kind}", "-fps_mode", "passthrough", "-f",
                                 "rawvideo" if kind == "v" else "s16le", "-")).hexdigest()


@functools.cache
def source(tmp, kind="h264", ext="ts"):
    """Six seconds of video with B-frames and three sound tracks of different codecs."""
    path = tmp / f"{kind}.{ext}"
    if path.exists():
        return path
    video = [*X264, "-bf", "2", "-g", "25"] if kind == "h264" else [*X265, "log-level=error:keyint=25:bframes=2:open-gop=0"]
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25", "-f", "lavfi", "-i", "sine=440:sample_rate=48000",
           "-f", "lavfi", "-i", "sine=660:sample_rate=48000", "-f", "lavfi", "-i", "sine=880:sample_rate=48000",
           "-t", "6", "-map", "0", "-map", "1", "-map", "2", "-map", "3", *video, "-c:a:0", "aac", "-c:a:1", "mp2",
           "-c:a:2", "ac3", "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=deu",
           "-metadata:s:a:2", "language=fra", path)
    return path


def both(tmp, src, out, *flags, **checks):
    ours, theirs = tmp / f"ours-{out}", tmp / f"theirs-{out}"
    ours.unlink(missing_ok=True)
    bmpeg("-i", src, *flags, "-c", "copy", ours)
    ffmpeg("-y", "-i", src, *flags, "-c", "copy", theirs)
    same(ours, theirs, **checks)
    return ours, theirs


# ---------------------------------------------------------------- tests

def test_ts_to_mkv(tmp):
    for kind in ("h264", "hevc"):
        ours, theirs = both(tmp, source(tmp, kind), f"{kind}.mkv", "-map", "0", dts=False)
        assert decoded(ours, "v") == decoded(theirs, "v")
        both(tmp, source(tmp, kind), f"{kind}-default.mkv", dts=False)


def test_mkv_to_ts(tmp):
    for kind in ("h264", "hevc"):
        ours, theirs = both(tmp, source(tmp, kind, "mkv"), f"{kind}.ts", "-map", "0")
        assert decoded(ours, "v") == decoded(theirs, "v") and decoded(ours, "a:1") == decoded(theirs, "a:1")


def test_ts_to_ts(tmp):
    for kind in ("h264", "hevc"):
        both(tmp, source(tmp, kind), f"{kind}.ts", "-map", "0")
        both(tmp, source(tmp, kind), f"{kind}-one.ts", "-map", "0:v", "-map", "0:a:1")


def test_mp4_to_ts(tmp):
    for kind in ("h264", "hevc"):
        mp4 = tmp / f"{kind}-in.mp4"
        ffmpeg("-i", source(tmp, kind), "-c", "copy", mp4)
        both(tmp, mp4, f"{kind}-mp4.ts")


def test_ts_to_mp4(tmp):
    for kind in ("h264", "hevc"):
        ours, theirs = both(tmp, source(tmp, kind), f"{kind}.mp4", "-map", "0:v", "-map", "0:a:0", "-movflags", "+faststart")
        assert decoded(ours, "v") == decoded(theirs, "v") and decoded(ours, "a") == decoded(theirs, "a")
        head = ours.read_bytes()[:4096]
        assert b"moov" in head and b"mdat" not in head[:head.index(b"moov")]
    # MP2 and AC-3 beside the pictures.
    for i in (1, 2):
        ours, theirs = both(tmp, source(tmp), f"sound{i}.mp4", "-map", "0:v", "-map", f"0:a:{i}")
        assert decoded(ours, "a") == decoded(theirs, "a")


def test_cuts_at_key_frames(tmp):
    for kind in ("h264", "hevc"):
        for src, out in ((source(tmp, kind), "ts"), (source(tmp, kind), "mkv"), (source(tmp, kind, "mkv"), "ts"),
                         (source(tmp, kind, "mkv"), "mkv")):
            name = f"{kind}-{src.suffix[1:]}-cut.{out}"
            ours, theirs = tmp / f"ours-{name}", tmp / f"theirs-{name}"
            bmpeg("-i", src, "-ss", "2", "-t", "2", "-c", "copy", ours)
            # FFmpeg cuts by decode time: with B-frames, 2 s would drop the key picture shown at 2 s.
            ffmpeg("-i", src, "-ss", "1.9", "-t", "2.1", "-c", "copy", theirs)
            x, y = streams(ours)[0], streams(theirs)[0]
            # At the end a few pictures may be on the other side for the same reason.
            if out == "ts":
                shown, all_of = units(ours, kind)[0], units(theirs, kind)[0]
            else:
                shown, all_of = ([p[2:] for p in side[2]] for side in (x, y))
            assert x[2][0][3] == "K" and shown == all_of[:len(shown)] and len(all_of) - len(shown) <= 3, name
            assert decoded(ours, "v")
            late = ("-i", src, "-ss", "2.5", "-t", "1.5", "-c", "copy")
            if src.suffix == ".ts":
                bmpeg(*late, tmp / f"bad-{name}", reject="key")
                continue
            # From Matroska the copy starts at the next key picture, as in FFmpeg.
            bmpeg(*late, tmp / f"ours-late-{name}")
            ffmpeg(*late, tmp / f"theirs-late-{name}")
            sides = [tmp / f"{who}-late-{name}" for who in ("ours", "theirs")]
            x, y = ([p[2:] for p in streams(side)[0][2]] for side in sides)
            assert len(x) == len(y) and x[0][1] == "K", (name, len(x), len(y))
            assert units(sides[0], kind) == units(sides[1], kind) if out == "ts" else x == y, name
            assert decoded(tmp / f"ours-late-{name}", "v")


def test_stdin(tmp):
    for out in ("mkv", "mp4", "ts"):
        ours, theirs = tmp / f"stdin.{out}", tmp / f"file.{out}"
        with source(tmp).open("rb") as data:
            bmpeg("-f", "mpegts", "-i", "-", "-map", "0:v", "-map", "0:a:0", "-c", "copy", ours, stdin=data)
        ffmpeg("-i", source(tmp), "-map", "0:v", "-map", "0:a:0", "-c", "copy", theirs)
        same(ours, theirs, dts=out != "mkv")
    # Through a pipe at both ends, and a job that decodes.
    with source(tmp).open("rb") as data:
        piped = bmpeg("-f", "mpegts", "-i", "pipe:0", "-c", "copy", "-f", "mpegts", "-", stdin=data)
    (tmp / "piped.ts").write_bytes(piped)
    ffmpeg("-i", source(tmp), "-c", "copy", tmp / "unpiped.ts")
    same(tmp / "piped.ts", tmp / "unpiped.ts")
    with source(tmp).open("rb") as data:
        bmpeg("-f", "mpegts", "-i", "-", "-vf", "scale=160:120", tmp / "small.mp4", stdin=data)
    assert len(streams(tmp / "small.mp4")[0][2]) == 150
    bmpeg("-f", "mpegts", "-i", "-", "-c", "copy", tmp / "none.mkv", reject="bmpeg")
    assert not list(tmp.glob("*.tmp.*"))


def test_damage_is_refused(tmp):
    data = source(tmp).read_bytes()
    for name, body in (("empty", b""), ("noise", hashlib.shake_256(b"x").digest(188 * 500)), ("tables", data[:188 * 3])):
        bad = tmp / f"{name}.ts"
        bad.write_bytes(body)
        for out in ("mkv", "ts"):
            bmpeg("-i", bad, "-c", "copy", tmp / f"{name}-out.{out}", reject="bmpeg")
    # A changed byte may give other packets, but never a crash and never a file that is not finished.
    for i in range(60):
        at = int.from_bytes(hashlib.sha256(bytes([i])).digest()[:4], "big") % len(data)
        bad = tmp / "changed.ts"
        bad.write_bytes(data[:at] + bytes([data[at] ^ (1 << i % 8)]) + data[at + 1:])
        out = tmp / f"changed-{i}.mkv"
        result = subprocess.run([binary, "-i", bad, "-map", "0", "-c", "copy", out], env=ENV, capture_output=True, timeout=60)
        assert result.returncode in (0, 1), (at, result.returncode, result.stderr[-500:])
        assert out.exists() == (result.returncode == 0), at
        assert result.returncode == 0 or b"bmpeg:" in result.stderr, result.stderr


@functools.cache
def large(tmp, ext, first="mkv"):
    """More than 256 MiB of real packets: two seconds of noise at a high rate, forty times over."""
    seed = tmp / f"seed.{first}"
    if not seed.exists():
        ffmpeg("-f", "lavfi", "-i", "nullsrc=size=640x480:rate=25,geq=random(1)*255:128:128", "-f", "lavfi", "-i",
               "sine=440:sample_rate=48000", "-t", "2", *X264, "-qp", "6", "-g", "25", "-c:a", "aac", seed)
    path = tmp / f"large.{ext}"
    times = (290 << 20) // seed.stat().st_size + 1
    ffmpeg("-stream_loop", times, "-i", seed, "-c", "copy", path)
    assert path.stat().st_size > 256 << 20, path.stat().st_size
    return path


def test_large_files_use_bounded_memory(tmp):
    for src, out in (("ts", "mkv"), ("ts", "ts"), ("ts", "mp4"), ("mkv", "ts"), ("mkv", "mkv"), ("mkv", "mp4")):
        ours, theirs = tmp / f"big-ours.{out}", tmp / f"big-theirs.{out}"
        used = peak("-i", large(tmp, src), "-c", "copy", ours)
        print(f"  {src} to {out}: {large(tmp, src).stat().st_size >> 20} MiB with {used >> 20} MiB of memory")
        assert used < MEMORY, (src, out, used)
        ffmpeg("-i", large(tmp, src), "-c", "copy", theirs)
        # FFmpeg puts many sound frames under one stamp in a transport stream, so where the source
        # jumps (15.7 ms at every repetition) its frames follow late. These are held against the source.
        jumps = (src, out) == ("mkv", "ts")
        same(ours, theirs, slack=0.017 if jumps else 0.0015, dts=out != "mkv")
        if jumps:
            same_stamps(ours, large(tmp, src))
        ours.unlink()
        theirs.unlink()


def test_large_fragmented_playlist_uses_bounded_memory(tmp):
    folder = tmp / "hls"
    folder.mkdir()
    ffmpeg("-i", large(tmp, "mp4", "mp4"), "-c", "copy", "-hls_time", "2", "-hls_segment_type", "fmp4", "-hls_playlist_type", "vod", folder / "in.m3u8")
    # Linux counts the memory of this script at the start of a program as its own, so all sizes are
    # taken before the pictures are decoded into it.
    for out in ("mp4", "ts"):
        used = peak("-i", folder / "in.m3u8", "-c", "copy", tmp / f"hls-ours.{out}")
        print(f"  fragmented playlist to {out}: {used >> 20} MiB of memory")
        assert used < MEMORY, (out, used)
    for out in ("mp4", "ts"):
        ours, theirs = tmp / f"hls-ours.{out}", tmp / f"hls-theirs.{out}"
        ffmpeg("-i", folder / "in.m3u8", "-c", "copy", theirs)
        assert [len(s[2]) for s in streams(ours)] == [len(s[2]) for s in streams(theirs)]
        assert decoded(ours, "v") == decoded(theirs, "v")
        ours.unlink()
        theirs.unlink()


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_")]


def main():
    global binary
    binary = str(Path(sys.argv[1]).resolve())
    only = sys.argv[2] if len(sys.argv) > 2 else ""
    failed = 0
    chosen = [t for t in TESTS if only in t.__name__]
    for test in chosen:
        with tempfile.TemporaryDirectory() as t:
            try:
                test(Path(t))
                print("ok  ", test.__name__)
            except Exception:
                failed += 1
                print("FAIL", test.__name__)
                traceback.print_exc()
    print(f"{len(chosen) - failed} passed, {failed} failed")
    sys.exit(1 if failed or not chosen else 0)


if __name__ == "__main__":
    main()
