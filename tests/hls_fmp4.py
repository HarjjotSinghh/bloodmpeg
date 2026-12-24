"""HLS with fragmented MP4 or MPEG-TS segments, written and read, compared with real FFmpeg.

Usage: python3 tests/hls_fmp4.py /absolute/path/to/bmpeg [part of a test name]

FFmpeg makes the fixtures and the reference playlists, and reads what bmpeg wrote. bmpeg runs with
an empty PATH. Packets are compared by payload, time and key flag, playlists line by line.
"""
import functools
import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

X264 = "-c:v libx264 -preset ultrafast -pix_fmt yuv420p".split()
X265 = "-c:v libx265 -preset ultrafast -pix_fmt yuv420p -x265-params".split()
ENV = {**os.environ, "PATH": "/nonexistent"}


def command(*args, **more):
    return subprocess.check_output([str(a) for a in args], timeout=300, **more)


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", "-xerror", *args)


def bmpeg(*args, reject=""):
    result = subprocess.run([binary, *map(str, args)], env=ENV, stdin=subprocess.DEVNULL, capture_output=True, timeout=300)
    if reject:
        assert result.returncode == 1 and b"bmpeg:" in result.stderr, (args, result.returncode, result.stderr)
        assert reject.encode() in result.stderr, (reject, result.stderr)
    else:
        assert result.returncode == 0, (args, result.returncode, result.stderr[-2000:])


def packets(path):
    """Per stream: codec, and (pts, dts, size, key, hash) of every packet. Matroska holds no decode
    times, and ffprobe leaves out those it cannot work out: they are not a number here."""
    data = json.loads(command("ffprobe", "-v", "error", "-of", "json", "-show_data_hash", "sha256", "-show_entries",
                              "stream=index,codec_name:packet=stream_index,pts_time,dts_time,size,flags,data_hash", path))
    out = [(s["codec_name"], []) for s in data["streams"]]
    for p in data["packets"]:
        out[p["stream_index"]][1].append((float(p["pts_time"]), float(p.get("dts_time", "nan")), int(p["size"]), p["flags"][0], p["data_hash"]))
    return out


def units(path, codec):
    """Size and hash of what every picture holds, then of the parameter sets, whatever the length of
    the start codes and the place of the parameter sets inside a picture are."""
    out = []
    for rule in (("remove_types=7-9", "pass_types=7-8") if codec == "h264" else ("remove_types=32-35", "pass_types=32-34")):
        text = ffmpeg("-i", path, "-map", "0:v:0", "-c", "copy", "-bsf:v", f"filter_units={rule}", "-f", "framehash", "-").decode()
        out.append([line.split(",")[4:] for line in text.splitlines() if line and line[0] != "#"])
    return out


def same(ours, theirs, slack=0.0015):
    """The same packets at the same distances from the first picture. In transport stream segments the
    pictures are compared unit by unit."""
    kind = Path(ours).suffix
    plain = kind == ".ts" or kind == ".m3u8" and "EXT-X-MAP" not in Path(ours).read_text()
    a, b = packets(ours), packets(theirs)
    assert [s[0] for s in a] == [s[0] for s in b], ([s[0] for s in a], [s[0] for s in b])
    zero_a, zero_b = (min(p[0] for p in s[0][1]) for s in (a, b))
    for (name, x), (_, y) in zip(a, b):
        assert len(x) == len(y) and x, (name, len(x), len(y))
        for i, (p, q) in enumerate(zip(x, y)):
            assert (p[3] == q[3] if plain and name != "aac" else p[2:] == q[2:]), (name, i, p, q)
            assert abs((p[0] - zero_a) - (q[0] - zero_b)) <= slack, (name, i, p, q)
            assert math.isnan(p[1]) and math.isnan(q[1]) or abs((p[1] - zero_a) - (q[1] - zero_b)) <= slack, (name, i, p, q)
        if plain and name != "aac":
            assert units(ours, name) == units(theirs, name), name


def decoded(path, kind="v"):
    return hashlib.sha256(ffmpeg("-i", path, "-map", f"0:{kind}", "-fps_mode", "passthrough", "-f",
                                 "rawvideo" if kind == "v" else "s16le", "-")).hexdigest()


def same_sound(ours, theirs):
    """The same samples, with what the encoder put before the sound."""
    a, b = (ffmpeg("-i", p, "-map", "0:a", "-f", "s16le", "-") for p in (ours, theirs))
    assert a and a == b, (len(a), len(b))


def lines(playlist):
    """The lines of a playlist, with durations as numbers and without the version, which may differ."""
    out = []
    for line in playlist.read_text().splitlines():
        if line.startswith("#EXTINF:"):
            out.append(("EXTINF", round(float(line[8:].split(",")[0]), 3)))
        elif not line.startswith("#EXT-X-VERSION"):
            out.append(line)
    return out


@functools.cache
def source(tmp, kind="h264", ext="mp4"):
    path = tmp / f"{kind}.{ext}"
    if path.exists():
        return path
    video = [*X264, "-bf", "2", "-g", "25"] if kind == "h264" else [*X265, "log-level=error:keyint=25:bframes=2:open-gop=0"]
    tag = ["-tag:v", "hvc1"] if kind == "hevc" and ext == "mp4" else []
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25", "-f", "lavfi", "-i", "sine=440:sample_rate=48000",
           "-t", "9.4", *video, *tag, "-c:a", "aac", path)
    return path


def both(tmp, name, src, *flags):
    """Writes the playlist with both tools, each in a folder of its own."""
    out = []
    for tool, who in ((bmpeg, "ours"), (ffmpeg, "theirs")):
        folder = tmp / f"{name}-{who}"
        folder.mkdir()
        words = [str(f).replace("DIR", str(folder)) for f in flags]
        if tool is ffmpeg and src.suffix == ".ts" and "fmp4" in words:
            # FFmpeg needs to be told what bmpeg does unasked.
            words += ["-bsf:a", "aac_adtstoasc"]
        tool("-i", src, *words, folder / "out.m3u8")
        out.append(folder / "out.m3u8")
    return out


# ---------------------------------------------------------------- tests

def test_copy_as_fragmented_mp4(tmp):
    for kind in ("h264", "hevc"):
        for ext in ("mp4", "ts", "mkv"):
            ours, theirs = both(tmp, f"{kind}-{ext}", source(tmp, kind, ext), "-c", "copy", "-hls_time", "2",
                                "-hls_playlist_type", "vod", "-hls_segment_type", "fmp4", "-hls_segment_filename", "DIR/part%03d.m4s",
                                "-hls_flags", "independent_segments")
            same(ours, theirs)
            assert decoded(ours) == decoded(theirs)
            same_sound(ours, theirs)
            a, b = lines(ours), lines(theirs)
            assert [x for x in a if x[0] != "EXTINF" and "MAP" not in x] == [x for x in b if x[0] != "EXTINF" and "MAP" not in x], (a, b)
            x, y = ([v[1] for v in side if v[0] == "EXTINF"] for side in (a, b))
            assert len(x) == len(y) and all(abs(p - q) < 0.05 for p, q in zip(x, y)), (x, y)
            assert sum("EXT-X-MAP:URI=" in v for v in a if isinstance(v, str)) == 1


def test_copy_hevc_as_transport_stream(tmp):
    for ext in ("mp4", "ts", "mkv"):
        ours, theirs = both(tmp, ext, source(tmp, "hevc", ext), "-c", "copy", "-hls_time", "2", "-hls_playlist_type", "vod")
        same(ours, theirs)
        assert decoded(ours) == decoded(theirs)


def test_sliding_list_deletes_segments(tmp):
    for kind, ext in (("mpegts", "ts"), ("fmp4", "m4s")):
        ours, theirs = both(tmp, kind, source(tmp), "-c", "copy", "-hls_time", "1", "-hls_list_size", "3", "-hls_segment_type", kind,
                            "-hls_segment_filename", f"DIR/s%d.{ext}", "-hls_flags", "delete_segments")
        names = [[v for v in lines(p) if isinstance(v, str) and (not v.startswith("#") or "SEQUENCE" in v)] for p in (ours, theirs)]
        assert names[0] == names[1] and len(names[0]) == 4, names
        left = [p.name for p in ours.parent.glob(f"*.{ext}")]
        assert set(names[0][1:]) <= set(left) and len(left) < 10, left
        assert decoded(ours) == decoded(theirs)


def test_encode_as_fragmented_mp4(tmp):
    folder = tmp / "encode"
    folder.mkdir()
    bmpeg("-i", source(tmp), "-vf", "scale=160:120", "-hls_time", "2", "-hls_segment_type", "fmp4", "-hls_playlist_type", "vod", folder / "a.m3u8")
    # The same encoder settings as for transport stream segments, so the same pictures.
    bmpeg("-i", source(tmp), "-vf", "scale=160:120", "-hls_time", "2", folder / "b.m3u8")
    assert decoded(folder / "a.m3u8") == decoded(folder / "b.m3u8")
    text = (folder / "a.m3u8").read_text()
    assert "#EXT-X-MAP:URI=" in text and "#EXT-X-PLAYLIST-TYPE:VOD" in text and "#EXT-X-ENDLIST" in text
    video, sound = packets(folder / "a.m3u8")
    assert video[0] == "h264" and len(video[1]) == 235 and sound[0] == "aac" and len(sound[1]) > 420


def reads(tmp, name, playlist, *flags, kinds=("ts", "mp4", "mkv"), slack=0.0015):
    """Copies what a playlist holds with both tools, and compares packets and pictures."""
    for ext in kinds:
        ours, theirs = tmp / f"{name}-ours.{ext}", tmp / f"{name}-theirs.{ext}"
        bmpeg("-i", playlist, *flags, "-c", "copy", ours)
        ffmpeg("-i", playlist, *flags, "-c", "copy", theirs)
        same(ours, theirs, slack)
        assert decoded(ours) == decoded(theirs), (name, ext)


def playlist(tmp, name, src, *flags):
    folder = tmp / name
    folder.mkdir()
    ffmpeg("-i", src, "-c", "copy", "-hls_time", "2", *[str(f).replace("DIR", str(folder)) for f in flags], folder / "in.m3u8")
    return folder / "in.m3u8"


FMP4 = ["-hls_segment_type", "fmp4", "-hls_playlist_type", "vod"]


def test_read_fragmented_mp4(tmp):
    for kind in ("h264", "hevc"):
        tag = ["-tag:v", "hvc1"] if kind == "hevc" else []
        reads(tmp, kind, playlist(tmp, f"{kind}-in", source(tmp, kind), *FMP4, *tag))


def test_read_byte_ranges(tmp):
    for kind in ("fmp4", "mpegts"):
        given = playlist(tmp, kind, source(tmp), "-hls_segment_type", kind, "-hls_playlist_type", "vod", "-hls_flags", "single_file")
        assert "BYTERANGE" in given.read_text()
        reads(tmp, f"range-{kind}", given, kinds=("ts", "mp4"))


def test_read_late_start(tmp):
    for kind, ext in (("fmp4", "m4s"), ("mpegts", "ts")):
        given = playlist(tmp, kind, source(tmp), "-hls_segment_type", kind, "-hls_list_size", "3", "-hls_flags", "delete_segments",
                         "-hls_segment_filename", f"DIR/s%d.{ext}")
        assert "MEDIA-SEQUENCE:0" not in given.read_text()
        reads(tmp, f"late-{kind}", given, kinds=("mp4", "mkv"))


def test_read_cuts(tmp):
    for kind in ("fmp4", "mpegts"):
        given = playlist(tmp, kind, source(tmp), "-hls_segment_type", kind, "-hls_playlist_type", "vod")
        for ext in ("mp4", "mkv"):
            ours, theirs = tmp / f"{kind}-ours.{ext}", tmp / f"{kind}-theirs.{ext}"
            bmpeg("-i", given, "-ss", "2", "-t", "4", "-c", "copy", ours)
            # FFmpeg cuts by decode time: with B-frames, 2 s would drop the key picture shown at 2 s.
            ffmpeg("-i", given, "-ss", "1.9", "-t", "4.1", "-c", "copy", theirs)
            (x, sound), (y, more) = ([s[1] for s in packets(path)] for path in (ours, theirs))
            zero_x, zero_y = (min(p[0] for p in side) for side in (x, y))
            # At the end a few pictures may be on the other side for the same reason.
            assert len(x) == 100 and x[0][3] == "K" and 0 <= len(y) - len(x) <= 3, (ext, len(x), len(y))
            for p, q in zip(x, y):
                assert p[2:] == q[2:] and abs((p[0] - zero_x) - (q[0] - zero_y)) <= 0.0015, (ext, p, q)
            # FFmpeg's sound starts 0.1 s earlier. What both have is at the same distance from the pictures.
            first = min(range(len(more)), key=lambda i: abs((more[i][0] - zero_y) - (sound[0][0] - zero_x)))
            assert 180 <= len(sound) <= 192, len(sound)
            for p, q in zip(sound[:-3], more[first:], strict=False):
                assert p[4] == q[4] and abs((p[0] - zero_x) - (q[0] - zero_y)) <= 0.0015, (ext, p, q)
            assert len(more) - first >= len(sound) - 3, (first, len(more), len(sound))
            assert decoded(ours)


def test_read_separate_audio(tmp):
    for kind in ("fmp4", "mpegts"):
        folder = tmp / kind
        folder.mkdir()
        ffmpeg("-i", source(tmp), "-map", "0:v", "-map", "0:a", "-c", "copy", "-hls_time", "2", "-hls_segment_type", kind,
               "-hls_playlist_type", "vod", "-master_pl_name", "master.m3u8", "-hls_segment_filename", folder / f"%v-%d.{'m4s' if kind == 'fmp4' else 'ts'}",
               *(["-hls_fmp4_init_filename", "%v-init.mp4"] if kind == "fmp4" else []),
               "-var_stream_map", "v:0,agroup:a,name:video a:0,agroup:a,name:sound,language:ger,default:yes", folder / "%v.m3u8")
        assert "TYPE=AUDIO" in (folder / "master.m3u8").read_text()
        reads(tmp, f"apart-{kind}", folder / "master.m3u8")
        out = tmp / f"{kind}-language.mkv"
        bmpeg("-i", folder / "master.m3u8", "-c", "copy", out)
        text = command("ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream_tags=language", "-of", "csv=p=0", out)
        assert text.strip() == b"ger", text


def test_read_refusals(tmp):
    first = playlist(tmp, "first", source(tmp), *FMP4)
    text = first.read_text()
    out = tmp / "bad.mp4"
    init = (first.parent / "init.mp4").read_bytes()
    segment = first.parent / "in0.m4s"
    good = segment.read_bytes()

    def bad(playlist_text, word):
        changed = first.parent / "changed.m3u8"
        changed.write_text(playlist_text)
        bmpeg("-i", changed, "-c", "copy", out, reject=word)
        assert not out.exists() and not list(tmp.glob("*.tmp.*")), word

    # Another initialization section halfway, and one that is gone.
    (first.parent / "other.mp4").write_bytes(init)
    at = text.index("#EXTINF", text.index("#EXTINF") + 1)
    bad(text[:at] + '#EXT-X-MAP:URI="other.mp4"\n' + text[at:], "initialization section")
    bad(text.replace("init.mp4", "gone.mp4"), "gone.mp4")
    bad(text.replace("in1.m4s", "gone.m4s"), "gone.m4s")
    # Damaged sections and segments.
    (first.parent / "other.mp4").write_bytes(init[:len(init) // 2])
    bad(text.replace("init.mp4", "other.mp4"), "bmpeg")
    for damage in (good[:len(good) // 2], b"\xff" * 100, good[8:]):
        segment.write_bytes(damage)
        bad(text, "bmpeg")
    segment.write_bytes(good)


def test_refusals(tmp):
    out = tmp / "r.m3u8"
    copy = ["-i", source(tmp), "-c", "copy"]
    for flags, word in ((["-hls_segment_type", "webm"], "hls_segment_type"), (["-hls_flags", "append_list"], "hls_flags"),
                        (["-hls_playlist_type", "vod", "-hls_flags", "delete_segments"], "VOD"),
                        (["-hls_segment_filename", str(tmp / "same.ts")], ""), (["-hls_segment_filename", str(tmp / "a%s.ts")], ""),
                        (["-hls_segment_filename", "/elsewhere/a%d.ts"], "")):
        bmpeg(*copy, *flags, out, reject=word or "bmpeg")
        assert not out.exists() and not list(tmp.glob("*.ts")), flags
    bmpeg("-i", source(tmp), "-c", "copy", "-hls_segment_type", "fmp4", tmp / "r.mp4", reject="HLS")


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
