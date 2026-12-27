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
import re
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

def test_playlist_markers(tmp):
    src = tmp / "markers.mp4"
    ffmpeg("-f", "lavfi", "-i", "testsrc2=s=96x64:r=10:d=3.6", *X264, "-g", "10", "-bf", "0", src)
    def tags(path):
        return [line.split(":", 1)[0] if line.startswith("#EXT-X-MAP:") else line
                for line in path.read_text().splitlines()
                if line.startswith(("#EXT-X-VERSION:", "#EXT-X-MEDIA-SEQUENCE:", "#EXT-X-DISCONTINUITY", "#EXT-X-MAP:", "#EXTINF:"))]

    for kind in ("mpegts", "fmp4"):
        for flag in ("discont_start", "round_durations", "discont_start+round_durations"):
            for size in (0, 2):
                ours, theirs = both(tmp, f"markers-{kind}-{flag}-{size}", src, "-c", "copy", "-hls_time", "1",
                                    "-hls_segment_type", kind, "-hls_flags", flag, "-start_number", "7",
                                    "-hls_list_size", size, "-hls_segment_filename", "DIR/s%d." + ("ts" if kind == "mpegts" else "m4s"))
                assert tags(ours) == tags(theirs), (tags(ours), tags(theirs))
                assert tags(ours).count("#EXT-X-DISCONTINUITY") == int(size == 0 and "discont_start" in flag)
                assert decoded(ours) == decoded(theirs)
    out = tmp / "invalid.m3u8"
    for flag in ("discont_start", "round_durations"):
        bmpeg("-i", src, "-c", "copy", "-hls_flags", flag + "+append_list", out, reject=flag)
        assert not out.exists()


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


def test_read_negative_offsets(tmp):
    """FFmpeg writes pictures that show before they are decoded as negative numbers in version 0 boxes."""
    seed, long, folder = tmp / "seed.mkv", tmp / "long.mkv", tmp / "negative"
    folder.mkdir()
    # Sound lasts a little longer than pictures, so the pictures of two rounds lie on top of each other.
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25", "-f", "lavfi", "-i", "sine=440:sample_rate=48000", "-t", "2", *X264, "-g", "25", "-c:a", "aac", seed)
    ffmpeg("-stream_loop", "3", "-i", seed, "-c", "copy", long)
    given = folder / "in.m3u8"
    ffmpeg("-i", long, "-c", "copy", "-hls_time", "2", "-hls_segment_type", "fmp4", "-hls_playlist_type", "vod", given)
    shifts = []
    for path in folder.glob("*.m4s"):
        data, at = path.read_bytes(), 0
        while (at := data.find(b"trun", at)) >= 0:
            flags = int.from_bytes(data[at + 5:at + 8], "big")
            width = 4 * sum(bool(flags & bit) for bit in (0x100, 0x200, 0x400, 0x800))
            first = at + 12 + 4 * bool(flags & 1) + 4 * bool(flags & 4)
            if data[at + 4] == 0 and flags & 0x800:
                shifts += [int.from_bytes(data[first + (k + 1) * width - 4:first + (k + 1) * width], "big") for k in range(int.from_bytes(data[at + 8:at + 12], "big"))]
            at += 4
    assert any(v >= 1 << 31 for v in shifts), "FFmpeg wrote no negative offset"
    reads(tmp, "negative-pictures", given, "-map", "0:v", kinds=("mp4", "mkv"))
    # The second segment says that its sound starts 5.3 ms before the sound of the first one ends. We
    # start it there. FFmpeg starts that one packet where the packet before it ends.
    reads(tmp, "negative", given, kinds=("mp4", "mkv"), slack=0.0065)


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

    # Another initialization section halfway that says the same is fine. One with other tracks is not.
    at = text.index("#EXTINF", text.index("#EXTINF") + 1)
    halfway = text[:at] + '#EXT-X-MAP:URI="other.mp4"\n' + text[at:]
    (first.parent / "other.mp4").write_bytes(init)
    (first.parent / "again.m3u8").write_text(halfway)
    bmpeg("-i", first.parent / "again.m3u8", "-c", "copy", tmp / "again.mp4")
    bmpeg("-i", first, "-c", "copy", tmp / "plain.mp4")
    same(tmp / "again.mp4", tmp / "plain.mp4")
    sound = playlist(tmp, "sound-only", source(tmp), *FMP4, "-vn")
    (first.parent / "other.mp4").write_bytes((sound.parent / "init.mp4").read_bytes())
    bad(halfway, "initialization section")
    bad(text.replace("init.mp4", "gone.mp4"), "gone.mp4")
    bad(text.replace("in1.m4s", "gone.m4s"), "gone.m4s")
    # Damaged sections and segments.
    (first.parent / "other.mp4").write_bytes(init[:len(init) // 2])
    bad(text.replace("init.mp4", "other.mp4"), "bmpeg")
    for damage in (good[:len(good) // 2], b"\xff" * 100, good[8:]):
        segment.write_bytes(damage)
        bad(text, "bmpeg")
    segment.write_bytes(good)


def spoken(tmp, name, codec, ext, *args):
    """A playlist of segments that are plain sound files."""
    folder = tmp / name
    folder.mkdir()
    ffmpeg("-i", source(tmp), "-vn", "-c:a", codec, *args, "-f", "segment", "-segment_time", "2", "-segment_list", folder / "in.m3u8",
           "-segment_list_type", "m3u8", folder / f"in%d.{ext}")
    return folder / "in.m3u8"


def test_read_packed_audio(tmp):
    for codec, ext, holds in (("aac", "aac", ("m4a", "ts", "mkv")), ("libmp3lame", "mp3", ("mp4", "ts", "mkv")), ("ac3", "ac3", ("mp4", "ts", "mkv"))):
        # FFmpeg keeps the Xing frames of later MP3 segments as sound, which ours leaves out.
        plain = ["-segment_format_options", "write_xing=0:id3v2_version=0"] if ext == "mp3" else []
        given = spoken(tmp, ext, codec, ext, *plain)
        whole = b"".join((given.parent / f"in{i}.{ext}").read_bytes() for i in range(len(list(given.parent.glob("in*"))) - 1))
        assert whole
        for out in holds:
            ours, theirs = tmp / f"{ext}-ours.{out}", tmp / f"{ext}-theirs.{out}"
            bmpeg("-i", given, "-c", "copy", ours)
            ffmpeg("-i", given, "-c", "copy", theirs)
            (name, x), (other, y) = packets(ours)[0], packets(theirs)[0]
            assert name == other and [p[2:] for p in x] == [p[2:] for p in y], (ext, out, len(x), len(y))
    # With the tags that FFmpeg writes by default, the same sound comes out.
    tagged = spoken(tmp, "tagged", "libmp3lame", "mp3")
    bmpeg("-i", tagged, "-c", "copy", tmp / "tagged.ts")
    a, b = packets(tmp / "tagged.ts")[0][1], packets(tmp / "mp3-ours.ts")[0][1]
    assert [p[2:] for p in a] == [p[2:] for p in b], (len(a), len(b))


def test_read_packed_audio_refusals(tmp):
    given = spoken(tmp, "bad", "aac", "aac")
    part = given.parent / "in1.aac"
    good = part.read_bytes()
    for damage in (b"", b"\xff" * 4000, b"ID3\x04\x00\x00\x7f\x7f\x7f\x7f" + good):
        part.write_bytes(damage)
        bmpeg("-i", given, "-c", "copy", tmp / "x.m4a", reject="bmpeg:")
        assert not (tmp / "x.m4a").exists(), damage[:20]
    # A frame that is cut off at the end is left out, as FFmpeg does.
    part.write_bytes(good[:-7])
    bmpeg("-i", given, "-c", "copy", tmp / "cut.ts")
    command("ffmpeg", "-nostdin", "-v", "quiet", "-i", given, "-c", "copy", tmp / "cut-theirs.ts")
    assert len(packets(tmp / "cut.ts")[0][1]) in (len(packets(tmp / "cut-theirs.ts")[0][1]), len(packets(tmp / "cut-theirs.ts")[0][1]) - 1)
    # A segment with another sampling rate cannot go on in the same track.
    ffmpeg("-f", "lavfi", "-i", "sine=440:sample_rate=22050:duration=2", "-c:a", "aac", "-f", "adts", "-y", part)
    bmpeg("-i", given, "-c", "copy", tmp / "x.m4a", reject="bmpeg:")


def test_read_renditions(tmp):
    """Two languages beside the pictures, chosen as FFmpeg numbers them."""
    for kind, ext in (("fmp4", "m4s"), ("mpegts", "ts")):
        folder = tmp / kind
        folder.mkdir()
        ffmpeg("-i", source(tmp), "-f", "lavfi", "-i", "sine=880:sample_rate=48000:duration=9.4", "-map", "0:v", "-map", "0:a", "-map", "1:a", "-c:v", "copy", "-c:a", "aac",
               "-hls_time", "2", "-hls_segment_type", kind, "-hls_playlist_type", "vod", "-master_pl_name", "master.m3u8",
               "-hls_segment_filename", folder / f"%v-%d.{ext}", *(["-hls_fmp4_init_filename", "%v-init.mp4"] if kind == "fmp4" else []),
               "-var_stream_map", "v:0,agroup:a,name:video a:0,agroup:a,name:one,language:eng,default:yes a:1,agroup:a,name:two,language:fra", folder / "%v.m3u8")
        master = folder / "master.m3u8"
        for name, flags in (("all", ["-map", "0:v", "-map", "0:a"]), ("second", ["-map", "0:v", "-map", "0:a:1"]), ("sound", ["-map", "0:a:1"])):
            ours, theirs = tmp / f"{kind}-{name}-ours.mkv", tmp / f"{kind}-{name}-theirs.mkv"
            bmpeg("-i", master, *flags, "-c", "copy", ours)
            # FFmpeg complains about pictures that nobody asked for, so its errors do not end the job here.
            command("ffmpeg", "-nostdin", "-v", "quiet", "-i", master, *flags, "-c", "copy", theirs)
            a, b = packets(ours), packets(theirs)
            assert [(s[0], [p[2:] for p in s[1]]) for s in a] == [(s[0], [p[2:] for p in s[1]]) for s in b], (kind, name)
        bmpeg("-i", master, "-map", "0:a:2", "-c", "copy", tmp / "x.mkv", reject="bmpeg:")


def test_read_new_initialization(tmp):
    """Two clips with sections of their own, joined with a discontinuity."""
    folder = tmp / "two"
    folder.mkdir()
    names = []
    for i, picture in enumerate(("testsrc2", "testsrc")):
        ffmpeg("-f", "lavfi", "-i", f"{picture}=size=320x240:rate=25", "-f", "lavfi", "-i", "sine=440:sample_rate=48000", "-t", "4", *X264, "-g", "25", "-c:a", "aac",
               "-hls_time", "2", *FMP4, "-hls_fmp4_init_filename", f"i{i}.mp4", "-hls_segment_filename", folder / f"s{i}-%d.m4s", folder / f"{i}.m3u8")
        names.append((folder / f"{i}.m3u8").read_text())
    head, tail = names[0].replace("#EXT-X-ENDLIST\n", ""), names[1][names[1].index("#EXT-X-MAP"):]
    (folder / "in.m3u8").write_text(head + "#EXT-X-DISCONTINUITY\n" + tail)
    ours = tmp / "joined.mp4"
    bmpeg("-i", folder / "in.m3u8", "-c", "copy", ours)
    pictures = packets(ours)[0][1]
    assert len(pictures) == 200 and all(p[1] < q[1] for p, q in zip(pictures, pictures[1:]))
    frames = lambda path: [x[-1] for x in (line.split(",") for line in ffmpeg("-i", path, "-map", "0:v", "-fps_mode", "passthrough", "-f", "framemd5", "-").decode().splitlines()) if x[0] == "0"]
    assert frames(ours) == frames(folder / "0.m3u8") + frames(folder / "1.m3u8")


def folders(tmp, name, src, *flags, output="out.m3u8", vary=()):
    """Runs both tools in folders of their own, with the output path as given."""
    out = []
    for tool, who in ((bmpeg, "ours"), (ffmpeg, "theirs")):
        folder = tmp / f"{name}-{who}"
        folder.mkdir()
        tool("-i", src, *[str(f).replace("DIR", str(folder)) for f in flags], *(vary if tool is ffmpeg else ()), folder / output)
        out.append(folder)
    return out


def short(name):
    """Our numbers have five digits by default, those of FFmpeg as many as they need. A dash keeps ours
    apart from a name that ends in a digit. Our initialization segments have the name of their
    playlist, those of FFmpeg the number of their variant."""
    name = re.sub(r"\bgrp_(0|low|en|3)-init\.mp4", lambda m: f"init_{('0', 'low', 'en', '3').index(m[1])}.mp4", name)
    return re.sub(r"-?(\d{5})\.(ts|m4s)$", lambda m: f"{int(m[1])}.{m[2]}", name.replace('"out-init.mp4"', '"init.mp4"'))


def plain(list_lines):
    """A playlist without the lines that we add and FFmpeg leaves out, and with short names."""
    out = [line if line[0] == "EXTINF" else short(line) for line in list_lines
           if line not in ("#EXT-X-INDEPENDENT-SEGMENTS", "#EXT-X-PLAYLIST-TYPE:EVENT")]
    first = next(i for i, line in enumerate(out) if line[0] == "EXTINF")
    return [line for i, line in enumerate(out) if i > first or line != "#EXT-X-DISCONTINUITY"]


def close_lists(ours, theirs, slack=0.05):
    """The same lines, with durations that are close."""
    a, b = plain(lines(ours)), plain(lines(theirs))
    assert [x for x in a if x[0] != "EXTINF"] == [x for x in b if x[0] != "EXTINF"], (a, b)
    x, y = ([v[1] for v in side if v[0] == "EXTINF"] for side in (a, b))
    assert len(x) == len(y) and all(abs(p - q) <= slack for p, q in zip(x, y)), (x, y)


def joined(folder, *names):
    """The files of one stream as a single file. FFmpeg's playlist readers alter the first times of
    sound, so packets are compared without them."""
    files = [folder / n for n in names] if names else [*sorted(folder.glob("*init.mp4")), *sorted(
        (p for p in folder.iterdir() if p.suffix in (".ts", ".m4s") and not p.name.startswith("init")), key=lambda p: int(re.findall(r"\d+", p.stem)[-1]))]
    out = folder / "joined.bin"
    out.write_bytes(b"".join(p.read_bytes() for p in files))
    return out


def sound_same(ours, theirs, slack=0.0015):
    """The same packets of sound, with ADTS headers left out, at the same distances from the first."""
    a, b = packets(ours), packets(theirs)
    assert [s[0] for s in a] == [s[0] for s in b], (a[0][0], b[0][0])
    for (_, x), (_, y) in zip(a, b):
        assert len(x) == len(y) and x, (len(x), len(y))
        for p, q in zip(x, y):
            assert p[2:] == q[2:] and abs((p[0] - x[0][0]) - (q[0] - y[0][0])) <= slack, (p, q)
    assert ffmpeg("-i", ours, "-f", "s16le", "-") == ffmpeg("-i", theirs, "-f", "s16le", "-")


def test_write_sound_only(tmp):
    for kind in ("mpegts", "fmp4"):
        ours, theirs = folders(tmp, kind, source(tmp), "-vn", "-c", "copy", "-hls_time", "2", "-hls_playlist_type", "vod", "-hls_segment_type", kind)
        close_lists(ours / "out.m3u8", theirs / "out.m3u8", 0.022)
        assert ffmpeg("-i", ours / "out.m3u8", "-f", "null", "-") is not None
        sound_same(joined(ours), joined(theirs))
        bmpeg("-i", source(tmp), "-vn", "-c:a", "aac", "-b:a", "96k", "-hls_time", "2", "-hls_segment_type", kind, tmp / f"{kind}.m3u8")
        (sound,) = packets(tmp / f"{kind}.m3u8")
        assert sound[0] == "aac" and len(sound[1]) > 420
    ours, theirs = folders(tmp, "ts", source(tmp), "-vn", "-c", "copy", output="out.ts")
    sound_same(ours / "out.ts", theirs / "out.ts")
    bmpeg("-i", source(tmp), "-vn", "-c:a", "aac", tmp / "sound.ts")
    assert [s[0] for s in packets(tmp / "sound.ts")] == ["aac"]
    for codec in ("mp2", "ac3"):
        bmpeg("-i", source(tmp), "-vn", "-c:a", codec, "-hls_time", "2", tmp / f"{codec}.m3u8")
        assert [s[0] for s in packets(tmp / f"{codec}.m3u8")] == [codec]


def test_write_single_file(tmp):
    for kind in ("mpegts", "fmp4"):
        ours, theirs = folders(tmp, kind, source(tmp), "-c", "copy", "-hls_time", "2", "-hls_list_size", "0", "-hls_segment_type", kind,
                               "-hls_flags", "single_file")
        assert sorted(p.name for p in ours.iterdir()) == sorted(p.name for p in theirs.iterdir())
        text = (ours / "out.m3u8").read_text()
        ranges = [line[17:].split("@") for line in text.splitlines() if line.startswith("#EXT-X-BYTERANGE:")]
        assert len(ranges) == 5 and "#EXT-X-ENDLIST" in text
        for (size, start), (_, after) in zip(ranges, ranges[1:]):
            assert int(start) + int(size) == int(after), ranges
        media = next(ours.glob("out.[tm]*[s4]"))
        assert sum(map(int, ranges[-1])) == media.stat().st_size
        same(ours / "out.m3u8", theirs / "out.m3u8")
        assert decoded(ours / "out.m3u8") == decoded(theirs / "out.m3u8")


def test_write_onto_a_list(tmp):
    made = []
    for tool, who in ((bmpeg, "ours"), (ffmpeg, "theirs")):
        folder = tmp / who
        folder.mkdir()
        for _ in range(2):
            tool("-i", source(tmp), "-c", "copy", "-hls_time", "2", "-hls_list_size", "0", "-hls_flags", "append_list", folder / "out.m3u8")
        made.append(folder)
    ours, theirs = made
    close_lists(ours / "out.m3u8", theirs / "out.m3u8")
    assert sorted(short(p.name) for p in ours.iterdir()) == sorted(p.name for p in theirs.iterdir())
    assert decoded(ours / "out.m3u8") == decoded(theirs / "out.m3u8")
    # A list that is not ours to continue stays as it is.
    for text in ("", "hello", "#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:99999999999999999999999\n#EXTINF:2,\nout0.ts\n",
                 "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nx.m3u8\n"):
        (tmp / "odd.m3u8").write_text(text)
        bmpeg("-i", source(tmp), "-c", "copy", "-hls_flags", "append_list", tmp / "odd.m3u8", reject="bmpeg")
        assert (tmp / "odd.m3u8").read_text() == text and not list(tmp.glob("odd*.ts"))


def test_write_encrypted(tmp):
    key = tmp / "secret.key"
    key.write_bytes(bytes(range(16)))
    for name, iv in (("iv", "000102030405060708090a0b0c0d0eff"), ("count", "")):
        info = tmp / f"{name}.info"
        info.write_text(f"secret.key\n{key}\n{iv}\n" if iv else f"secret.key\n{key}\n")
        ours, theirs = folders(tmp, name, source(tmp), "-c", "copy", "-hls_time", "2", "-hls_list_size", "0", "-hls_key_info_file", info)
        if not iv:
            # FFmpeg names the vector 0 for all segments. Ours follow the default of the specification,
            # which is the number of the segment, and so need no attribute.
            list_file = theirs / "out.m3u8"
            theirs_text = list_file.read_text()
            assert ",IV=0x" + "0" * 32 in theirs_text and "IV=" not in (ours / "out.m3u8").read_text()
            (theirs / "no-iv.m3u8").write_text(theirs_text.replace(",IV=0x" + "0" * 32, ""))
        close_lists(ours / "out.m3u8", theirs / ("out.m3u8" if iv else "no-iv.m3u8"))
        for folder in (ours, theirs):
            (folder / "secret.key").write_bytes(key.read_bytes())
        play = ["-allowed_extensions", "ALL", "-i"]
        for flag in ("v", "a"):
            a, b = (ffmpeg(*play, d / "out.m3u8", "-map", f"0:{flag}", "-f", "framemd5", "-") for d in (ours, theirs))
            assert [x.split(b",")[4:] for x in a.splitlines()] == [x.split(b",")[4:] for x in b.splitlines()]
        assert all(p.read_bytes()[:1880:188] != b"G" * 10 for p in ours.glob("*.ts"))
        bmpeg("-i", ours / "out.m3u8", "-c", "copy", tmp / f"{name}.mp4")
    for text in ("", "only-one-line\n", f"uri\n{tmp / 'gone.key'}\n", f"uri\n{source(tmp)}\n", f"uri\n{key}\nnothex\n", f'u"ri\n{key}\n'):
        (tmp / "bad.info").write_text(text)
        bmpeg("-i", source(tmp), "-c", "copy", "-hls_key_info_file", tmp / "bad.info", tmp / "bad.m3u8", reject="bmpeg")
        assert not (tmp / "bad.m3u8").exists() and not list(tmp.glob("bad*.ts")), text


def test_write_hevc_encoded(tmp):
    """HEVC comes into playlists by copying alone: the encoder does not write HLS."""
    bmpeg("-i", source(tmp), "-c:v", "libx265", tmp / "x.m3u8", reject="HEVC: output must be a bare stream, MP4, MOV, MKV or MPEG-TS, not hls")
    assert not list(tmp.glob("x*"))


def attributes(path):
    """The lines of a master playlist, without the bit rates, which follow from the sizes."""
    out, rates = [], []
    for line in path.read_text().splitlines():
        keep = []
        for part in line.split(","):
            if "BANDWIDTH=" in part:
                rates.append(int(part.split("=")[1]))
                part = part.split("=")[0]
            keep.append(part)
        out.append(",".join(keep))
    return out, rates


def test_write_master(tmp):
    """Variants, groups of sound, names and folders, from copied streams."""
    two = tmp / "two.mp4"
    ffmpeg("-i", source(tmp), "-f", "lavfi", "-i", "sine=880:sample_rate=48000", "-map", "0:v", "-map", "0:v", "-map", "0:a", "-map", "1:a", "-t", "6",
           "-c:v:0", "copy", *[f if f != "-c:v" else "-c:v:1" for f in X264], "-s:v:1", "160x120", "-g:v:1", "25", "-bf:v:1", "0", "-c:a", "aac", two)
    every = ["-map", "0:v:0", "-map", "0:v:1", "-map", "0:a:0", "-map", "0:a:1", "-c", "copy", "-hls_time", "2", "-hls_list_size", "0"]
    grouped = "v:0,agroup:aud v:1,agroup:aud,name:low a:0,agroup:aud,language:eng,name:en a:1,agroup:aud,language:fre"
    for name, kind, streams, output, master in (
            ("pairs", "mpegts", "v:0,a:0 v:1,a:1,name:low", "%v/out.m3u8", "master.m3u8"),
            ("groups", "mpegts", grouped, "grp_%v.m3u8", "all.m3u8"), ("parts", "fmp4", grouped, "grp_%v.m3u8", "all.m3u8"),
            ("plain", "mpegts", "", "one.m3u8", "all.m3u8")):
        maps = every if streams else ["-map", "0:v:1", "-map", "0:a:0", *every[8:]]
        ours, theirs = folders(tmp, name, two, *maps, "-hls_segment_type", kind, *(["-var_stream_map", streams] if streams else []),
                               "-master_pl_name", master, output=output)
        assert sorted(short(str(p.relative_to(ours))) for p in ours.rglob("*")) == sorted(str(p.relative_to(theirs)) for p in theirs.rglob("*")), name
        (a, x), (b, y) = attributes(ours / master), attributes(theirs / master)
        assert a == b, (name, a, b)
        if "agroup" in streams:
            # RFC 8216 wants the sound of the group in the rate of a variant. FFmpeg leaves it out.
            loudest = [max(x[4::2]), max(x[5::2])]
            x = [v - loudest[k % 2] for k, v in enumerate(x[:4])] + x[4:]
        # Beside pictures our transport streams have one frame of sound in a PES packet, those of
        # FFmpeg several, so they are larger, and the rates in the list say so.
        slack = 0.05 if kind == "fmp4" else 0.16
        assert len(x) == len(y) and all(abs(p - q) <= max(p, q) * slack for p, q in zip(x, y)), (name, x, y)
        for path in ours.rglob("*.m3u8"):
            if path.name != master:
                # FFmpeg ends the last segment with the last picture that is stored, not the last shown.
                close_lists(path, theirs / path.relative_to(ours), 0.1)
        # All streams at once: FFmpeg stumbles over the first packet of a fragmented variant that nobody
        # asks for, in its own files too.
        shown = [ffmpeg("-i", d / master, "-map", "0:v", "-map", "0:a", "-fps_mode", "passthrough", "-f", "framemd5", "-") for d in (ours, theirs)]
        for k in range(2 if streams else 1):
            a, b = ([q.split(b",")[4:] for q in text.splitlines() if q.startswith(b"%d," % k)] for text in shown)
            assert a == b and len(a) >= 150, (name, k, len(a), len(b))


def test_encode_several_rates(tmp):
    """A ladder from one input, as in the FFmpeg documentation."""
    bmpeg("-i", source(tmp), "-t", "4", "-filter_complex", "[0:v]split=2[a][b];[a]scale=240:180[big];[b]scale=120:90[small]",
          "-map", "[big]", "-map", "0:a", "-map", "[small]", "-map", "0:a", "-c:v", "libx264", "-b:v:0", "400k", "-b:v:1", "100k",
          "-c:a", "aac", "-b:a:0", "128k", "-b:a:1", "64k", "-hls_time", "2", "-hls_list_size", "0",
          "-var_stream_map", "v:0,a:0,name:high v:1,a:1,name:low", "-master_pl_name", "master.m3u8", tmp / "s_%v.m3u8")
    text, rates = attributes(tmp / "master.m3u8")
    assert "RESOLUTION=240x180" in text[2] and "RESOLUTION=120x90" in text[5] and rates[0] > rates[2], (text, rates)
    for name, size in (("high", 240 * 180), ("low", 120 * 90)):
        assert len(ffmpeg("-i", tmp / f"s_{name}.m3u8", "-map", "0:v", "-fps_mode", "passthrough", "-f", "rawvideo", "-")) == 100 * size * 3 // 2


def test_master_refusals(tmp):
    copy = ["-i", source(tmp), "-map", "0:v", "-map", "0:a", "-c", "copy", "-master_pl_name", "m.m3u8"]
    folder = tmp / "bad"
    folder.mkdir()
    for streams in ("", "v:0,a:7", "v:9", "v:0 v:0", "a:0,v:0,name:../../up", "v:0,name:a/b", "v:0,name:x a:0,name:x", "v:99999999999999999999",
                    "v:", "v", "x:0", 'v:0,agroup:a"b', "v:0,s:0", " ".join(["a:0"] * 1000)):
        bmpeg(*copy, "-var_stream_map", streams, folder / "%v.m3u8", reject="bmpeg")
        assert not list(folder.iterdir()), (streams, list(folder.iterdir()))
    bmpeg(*copy, "-var_stream_map", "v:0 a:0", folder / "same.m3u8", reject="%v")
    bmpeg(*copy[:-1], "../up.m3u8", folder / "a.m3u8", reject="bmpeg")
    bmpeg(*copy, folder / "a.mp4", reject="HLS")
    assert not list(folder.iterdir())


def test_refusals(tmp):
    out = tmp / "r.m3u8"
    copy = ["-i", source(tmp), "-c", "copy"]
    for flags, word in ((["-hls_segment_type", "webm"], "hls_segment_type"), (["-hls_segment_type", "fmp4", "-hls_flags", "append_list"], "hls_flags"),
                        (["-hls_playlist_type", "vod", "-hls_flags", "delete_segments"], "delete_segments"),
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
