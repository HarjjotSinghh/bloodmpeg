"""MPEG-DASH, written and read, compared with real FFmpeg.

Usage: python3 tests/dash.py /absolute/path/to/bmpeg [part of a test name]

FFmpeg makes the fixtures and the reference manifests, and reads what bmpeg wrote. bmpeg runs with an
empty PATH. The HTTP server for the last tests listens on loopback only.
"""
import functools
import http.server
import re
import sys
import threading
import xml.etree.ElementTree as ET
from pathlib import Path

import hls_fmp4 as base
from hls_fmp4 import X264, bmpeg, command, decoded, ffmpeg, packets, same, source

NS = "{urn:mpeg:dash:schema:mpd:2011}"


def seconds(text):
    h, m, s = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?", text).groups()
    return int(h or 0) * 3600 + int(m or 0) * 60 + float(s or 0)


def described(path):
    """What a manifest says about each representation, with times in seconds."""
    root = ET.parse(path).getroot()
    out = []
    for group in root.iter(f"{NS}AdaptationSet"):
        for r in group.iter(f"{NS}Representation"):
            t = r.find(f"{NS}SegmentTemplate")
            if t is None:
                t = r.find(f"{NS}SegmentList")
            clock = int(t.get("timescale", 1))
            cuts = [int(s.get("d")) / clock for s in t.iter(f"{NS}S") for _ in range(int(s.get("r", 0)) + 1)]
            out.append(dict(kind=group.get("contentType"), set=group.get("id"), id=r.get("id"), codecs=r.get("codecs"), mime=r.get("mimeType"),
                            size=(r.get("width"), r.get("height")), rate=r.get("audioSamplingRate"), header=t.get("initialization"),
                            media=t.get("media"), start=t.get("startNumber"), cuts=cuts))
    return root, out


def alike(ours, theirs):
    """The same streams and names, the same cuts of the pictures, and as much sound."""
    (a_root, a), (b_root, b) = described(ours), described(theirs)
    assert a_root.get("type") == b_root.get("type") == "static" and a_root.get("profiles") == b_root.get("profiles")
    assert abs(seconds(a_root.get("mediaPresentationDuration")) - seconds(b_root.get("mediaPresentationDuration"))) < 0.11
    assert len(a) == len(b), (a, b)
    for x, y in zip(a, b):
        for key in x:
            if key == "cuts":
                if x["kind"] == "video":
                    assert len(x[key]) == len(y[key]) and all(abs(p - q) < 0.002 for p, q in zip(x[key], y[key])), (x, y)
                else:
                    assert abs(sum(x[key]) - sum(y[key])) < 0.05, (x, y)
            elif key != "codecs" or y[key]:  # FFmpeg names no codec for HEVC that it copies.
                assert x[key] == y[key], (key, x, y)


def pieces(mpd, stream=1, single=False):
    """The initialization segment and the segments of one stream as one file. FFmpeg's reader applies
    the edit list of the sound again at every segment and so loses frames, whoever wrote them."""
    folder = mpd.parent
    if single:
        return folder / f"a-stream{stream}.mp4"
    count = lambda p: int(re.findall(r"\d+", p.stem)[-1])
    files = [*folder.glob(f"init-stream{stream}.*"), *folder.glob(f"i-{stream}.*")]
    files += sorted([*folder.glob(f"chunk-stream{stream}-*"), *folder.glob(f"c-{stream}-*")], key=count)
    out = folder / f"joined{stream}.mp4"
    out.write_bytes(b"".join(p.read_bytes() for p in files))
    return out


def same_pieces(ours, theirs, stream=1, single=False):
    """The same packets of sound, and the same samples. Ours have no edit list, so the priming frame of
    the encoder is heard, 1024 samples of one channel."""
    a, b = pieces(ours, stream, single), pieces(theirs, stream, single)
    same(a, b)
    x, y = (ffmpeg("-i", p, "-map", "0:a", "-f", "s16le", "-") for p in (a, b))
    assert len(x) == len(y) + 2048 and x[2048:] == y, (len(x), len(y))


def pair(tmp, name, *args, copy=True):
    """The same command with both programs, in folders of their own."""
    out = []
    for run in (bmpeg, ffmpeg):
        folder = tmp / f"{name}-{run.__name__}"
        folder.mkdir()
        run(*args, folder / "a.mpd")
        out.append(folder / "a.mpd")
    return out


def test_write_copy(tmp):
    for kind in ("h264", "hevc"):
        ours, theirs = pair(tmp, kind, "-i", source(tmp, kind), "-c", "copy", "-f", "dash", "-seg_duration", "2")
        alike(ours, theirs)
        same(ours, theirs)
        assert decoded(ours) == decoded(theirs)
        same_pieces(ours, theirs)
        assert sorted(p.name for p in ours.parent.glob("init*")) == sorted(p.name for p in theirs.parent.glob("init*"))


def test_write_template(tmp):
    ours, theirs = pair(tmp, "t", "-i", source(tmp), "-c", "copy", "-seg_duration", "2", "-use_timeline", "0")
    alike(ours, theirs)
    text = ours.read_text()
    assert "SegmentTimeline" not in text and 'duration="2000000"' in text
    same(ours, theirs)


def test_write_single_file(tmp):
    ours, theirs = pair(tmp, "s", "-i", source(tmp), "-c", "copy", "-seg_duration", "2", "-single_file", "1")
    text = ours.read_text()
    assert "<SegmentList" in text and "a-stream0.mp4" in text and len(list(ours.parent.iterdir())) == 3
    # FFmpeg's reader fails on such a manifest with sound, its own too, so the files are compared.
    assert decoded(pieces(ours, 0, True)) == decoded(pieces(theirs, 0, True))
    same(pieces(ours, 0, True), pieces(theirs, 0, True))
    same_pieces(ours, theirs, 1, True)
    assert len(packets(ours.parent / "a-stream0.mp4")[0][1]) == 235


def test_write_names(tmp):
    names = ["-init_seg_name", "i-$RepresentationID$.$ext$", "-media_seg_name", "c-$RepresentationID$-$Time$-$Number%03d$.m4s"]
    ours, theirs = pair(tmp, "n", "-i", source(tmp), "-c", "copy", "-seg_duration", "2", *names)
    alike(ours, theirs)
    # FFmpeg cannot read its own sound here: the first name has a negative time that the list lacks.
    same(pieces(ours, 0), pieces(theirs, 0))
    same_pieces(ours, theirs)
    assert ffmpeg("-i", ours, "-map", "0:v", "-f", "null", "-") is not None
    assert (ours.parent / "i-0.m4s").exists() and list(ours.parent.glob("c-0-0-001.m4s"))


def test_write_window(tmp):
    ours, theirs = pair(tmp, "w", "-i", source(tmp), "-an", "-c", "copy", "-seg_duration", "1", "-window_size", "2", "-extra_window_size", "1")
    a, b = (sorted(p.name for p in m.parent.glob("chunk*")) for m in (ours, theirs))
    assert a == b, (a, b)
    assert described(ours)[1][0]["start"] == described(theirs)[1][0]["start"]


def test_encode(tmp):
    out = tmp / "e"
    out.mkdir()
    bmpeg("-i", source(tmp), "-c:v", "h264", "-g", "50", "-c:a", "aac", "-seg_duration", "2", "-f", "dash", out / "a.mpd")
    root, streams = described(out / "a.mpd")
    assert [s["kind"] for s in streams] == ["video", "audio"] and [round(c, 2) for c in streams[0]["cuts"]] == [2, 2, 2, 2, 1.4]
    assert len(packets(out / "a.mpd")[0][1]) == 235
    ffmpeg("-i", out / "a.mpd", "-f", "null", "-")


def test_encode_several_rates(tmp):
    args = ["-i", source(tmp), "-map", "0:v", "-map", "0:v", "-map", "0:a", "-c:v", "libx264", "-g", "50", "-b:v:0", "500k", "-b:v:1", "120k", "-s:v:1", "160x120",
            "-c:a", "aac", "-seg_duration", "2", "-adaptation_sets", "id=0,streams=v id=1,streams=a"]
    ours, theirs = pair(tmp, "r", *args)
    (_, a), (_, b) = described(ours), described(theirs)
    assert [(s["kind"], s["set"], s["id"], s["size"], len(s["cuts"]) if s["kind"] == "video" else 0) for s in a] == \
        [(s["kind"], s["set"], s["id"], s["size"], len(s["cuts"]) if s["kind"] == "video" else 0) for s in b], (a, b)
    streams = packets(ours)
    assert [len(s[1]) for s in streams[:2]] == [235, 235] and len(streams) == 3
    size = [sum(p[2] for p in s[1]) for s in streams[:2]]
    assert size[0] > size[1]
    # The sound of a file of its own starts with the pictures.
    assert abs(streams[0][1][0][0] - streams[2][1][0][0]) < 0.05


def test_write_sound_only(tmp):
    ours, theirs = pair(tmp, "a", "-i", source(tmp), "-vn", "-c", "copy", "-seg_duration", "2")
    alike(ours, theirs)
    same_pieces(ours, theirs, 0)


def made(tmp, name, *flags, src=None):
    folder = tmp / name
    folder.mkdir()
    ffmpeg("-i", src or source(tmp), "-c", "copy", "-f", "dash", "-seg_duration", "2", *flags, folder / "a.mpd")
    return folder / "a.mpd"


def test_read(tmp):
    for i, flags in enumerate(([], ["-use_timeline", "0"], ["-single_file", "1"])):
        mpd = made(tmp, f"m{i}", *flags)
        for ext in ("mp4", "mkv", "ts"):
            bmpeg("-i", mpd, "-c", "copy", tmp / f"o{i}.{ext}")
            assert decoded(tmp / f"o{i}.{ext}") == decoded(source(tmp)), (flags, ext)
            a, b = packets(tmp / f"o{i}.{ext}"), packets(source(tmp))
            assert [len(s[1]) for s in a] == [len(s[1]) for s in b], (flags, ext)
            # FFmpeg refuses its own manifests of the two other kinds.
            if not flags:
                ffmpeg("-i", mpd, "-c", "copy", tmp / f"f{i}.{ext}")
                assert [len(s[1]) for s in a] == [len(s[1]) for s in packets(tmp / f"f{i}.{ext}")], ext
        # Ours have the times of the source, with the priming of the encoder in front of 0.
        same(tmp / f"o{i}.mp4", source(tmp), 0.002)
        got, want = (ffmpeg("-i", p, "-map", "0:a", "-f", "s16le", "-") for p in (tmp / f"o{i}.mp4", source(tmp)))
        assert got.startswith(want) and len(got) - len(want) < 2048


def test_read_hevc(tmp):
    mpd = made(tmp, "h", src=source(tmp, "hevc"))
    bmpeg("-i", mpd, "-c", "copy", tmp / "o.mp4")
    assert decoded(tmp / "o.mp4") == decoded(source(tmp, "hevc"))


def two_rates(tmp):
    folder = tmp / "two"
    folder.mkdir()
    ffmpeg("-i", source(tmp), "-f", "lavfi", "-i", "sine=880:sample_rate=48000:duration=9.4", "-map", "0:v", "-map", "0:v", "-map", "0:a", "-map", "1:a", *X264, "-g", "50",
           "-s:v:0", "160x120", "-c:a", "aac", "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=fra", "-seg_duration", "2", folder / "a.mpd")
    return folder / "a.mpd"


def test_read_chooses(tmp):
    mpd = two_rates(tmp)
    size = lambda p: command("ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "stream=width", "-of", "csv=p=0", p).split()[0]
    bmpeg("-i", mpd, "-c", "copy", tmp / "best.mp4")
    assert size(tmp / "best.mp4") == b"320"
    bmpeg("-i", mpd, "-map", "0:v:0", "-map", "0:a:1", "-c", "copy", tmp / "small.mp4")
    ffmpeg("-i", mpd, "-map", "0:v:0", "-map", "0:a:1", "-c", "copy", tmp / "f.mp4")
    assert size(tmp / "small.mp4") == b"160"
    same(tmp / "small.mp4", tmp / "f.mp4", 0.002)
    bmpeg("-i", mpd, "-map", "0:v:1", "-map", "0:a", "-c", "copy", tmp / "all.mp4")
    assert [s[0] for s in packets(tmp / "all.mp4")] == ["h264", "aac", "aac"]
    bmpeg("-i", mpd, "-vn", "-c", "copy", tmp / "s.m4a")
    assert [s[0] for s in packets(tmp / "s.m4a")] == ["aac"]
    bmpeg("-i", mpd, "-map", "0:v:5", "-c", "copy", tmp / "no.mp4", reject="does not have")


def test_read_and_encode(tmp):
    mpd = made(tmp, "e")
    bmpeg("-i", mpd, "-c:v", "h264", "-s", "160x120", "-c:a", "aac", tmp / "o.mp4")
    got = packets(tmp / "o.mp4")
    assert [s[0] for s in got] == ["h264", "aac"] and len(got[0][1]) == 235
    bmpeg("-i", mpd, "-vn", tmp / "o.wav")
    assert not list(tmp.glob("*.tmp.*"))


def test_read_index(tmp):
    """SegmentBase with a segment index, and a file without any."""
    folder = tmp / "b"
    folder.mkdir()
    ffmpeg("-i", source(tmp), "-an", "-c", "copy", "-movflags", "+frag_keyframe+empty_moov+default_base_moof+global_sidx", folder / "v.mp4")
    ffmpeg("-i", source(tmp), "-vn", "-c", "copy", "-frag_duration", "1000000", "-movflags", "+empty_moov+default_base_moof", folder / "a.mp4")
    data = (folder / "v.mp4").read_bytes()
    at = data.index(b"sidx") - 4
    end = at + int.from_bytes(data[at:at + 4], "big")
    text = f"""<?xml version="1.0"?>
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static" mediaPresentationDuration="PT9.4S"><Period>
<AdaptationSet mimeType="video/mp4"><Representation id="v" bandwidth="1" width="320" height="240"><BaseURL>v.mp4</BaseURL>
<SegmentBase indexRange="{at}-{end - 1}"><Initialization range="0-{at - 1}"/></SegmentBase></Representation></AdaptationSet>
<AdaptationSet mimeType="audio/mp4"><Representation id="a" bandwidth="1"><BaseURL>a.mp4</BaseURL></Representation></AdaptationSet>
</Period></MPD>"""
    (folder / "m.mpd").write_text(text)
    bmpeg("-i", folder / "m.mpd", "-c", "copy", tmp / "o.mp4")
    for (name, got), file in zip(packets(tmp / "o.mp4"), ("v.mp4", "a.mp4")):
        ((kind, want),) = packets(folder / file)
        assert name == kind and [p[2:] for p in got] == [p[2:] for p in want], name
        assert all(abs(p[0] - q[0]) < 0.002 for p, q in zip(got, want)), (name, got[0], want[0])
    (folder / "bad.mpd").write_text(text.replace(f"{at}-{end - 1}", f"{at + 4}-{end - 1}"))
    bmpeg("-i", folder / "bad.mpd", "-c", "copy", tmp / "x.mp4", reject="DASH")


@functools.cache
def serve(folder):
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a):
            super().__init__(*a, directory=folder)

        def log_message(self, *a):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}"


def test_read_http(tmp):
    mpd = made(tmp, "h")
    bmpeg("-i", f"{serve(tmp)}/h/a.mpd", "-c", "copy", tmp / "o.mp4")
    bmpeg("-i", mpd, "-c", "copy", tmp / "l.mp4")
    assert (tmp / "o.mp4").read_bytes() == (tmp / "l.mp4").read_bytes()


def test_hostile_manifests(tmp):
    mpd = made(tmp, "h")
    text = mpd.read_text()
    chunk = "chunk-stream$RepresentationID$-$Number%05d$.m4s"
    assert chunk in text
    timeline = re.search(r"<S [^>]*/>", text).group(0)
    changes = {
        "up": (chunk, "../" + chunk), "root": (chunk, "/etc/" + chunk), "scheme": (chunk, "file:///" + chunk), "origin": (chunk, "http://127.0.0.2/" + chunk),
        "width": ("%05d", "%0999999999d"), "field": ("$Number%05d$", "$Secret$"), "open": ("$Number%05d$", "$Number"),
        "repeat": (timeline, '<S t="0" d="1" r="99999999999999999999"/>'), "many": (timeline, '<S t="0" d="1" r="999999999"/>'),
        "minus": (timeline, '<S t="0" d="1" r="-5"/>'), "still": (timeline, '<S t="0" d="0"/>'),
        "number": ('startNumber="1"', 'startNumber="18446744073709551615"'), "clock": (re.search(r'timescale="\d+"', text).group(0), 'timescale="0"'),
        "live": ('type="static"', 'type="dynamic"'), "cut": (text[len(text) // 2:], ""), "entity": ("<Period", "<!ENTITY a 'b'>&a;<Period"),
        "length": (re.search(r'mediaPresentationDuration="[^"]*"', text).group(0), 'mediaPresentationDuration="PT99999999999999999999H"'),
        "deep": ("<Period", "<a>" * 5000 + "<Period"), "periods": ("</Period>", "</Period><Period></Period>"),
        "lock": ("<Representation", '<ContentProtection schemeIdUri="urn:mpeg:dash:mp4protection:2011"/><Representation'),
    }
    for name, (old, new) in changes.items():
        assert old in text, name
        (mpd.parent / f"{name}.mpd").write_text(text.replace(old, new, 1))
        bmpeg("-i", mpd.parent / f"{name}.mpd", "-c", "copy", tmp / "x.mp4", reject="bmpeg:")
        assert not (tmp / "x.mp4").exists() and not list(tmp.glob("*.tmp.*")), name
    (mpd.parent / "big.mpd").write_text(text + " " * (5 << 20))
    bmpeg("-i", mpd.parent / "big.mpd", "-c", "copy", tmp / "x.mp4", reject="bmpeg:")
    # A segment that is missing or damaged.
    piece = mpd.parent / "chunk-stream0-00002.m4s"
    data = piece.read_bytes()
    for bad in (data[:200], b"", b"\xff" * 5000):
        piece.write_bytes(bad)
        bmpeg("-i", mpd, "-c", "copy", tmp / "x.mp4", reject="bmpeg:")
    piece.unlink()
    bmpeg("-i", mpd, "-c", "copy", tmp / "x.mp4", reject="bmpeg:")


def test_refused_outputs(tmp):
    copy = ["-i", source(tmp), "-c", "copy"]
    out = tmp / "r" / "a.mpd"
    out.parent.mkdir()
    for flags in (["-seg_duration", "0"], ["-media_seg_name", "../$Number$.m4s"], ["-media_seg_name", "same.m4s"], ["-media_seg_name", "a$Number$.m4s"],
                  ["-init_seg_name", "/x/$RepresentationID$"], ["-adaptation_sets", "id=0,streams=9"], ["-adaptation_sets", "id=0,streams=v"],
                  ["-dash_segment_type", "webm"], ["-streaming", "1"]):
        bmpeg(*copy, *flags, out, reject="bmpeg:")
        assert not list(out.parent.iterdir()), flags
    bmpeg(*copy, "-seg_duration", "2", tmp / "a.mp4", reject="DASH")
    bmpeg(*copy, out)
    bmpeg(*copy, out, reject="exists")
    bmpeg("-y", *copy, out)


if __name__ == "__main__":
    base.TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    base.main()
