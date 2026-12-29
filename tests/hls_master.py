"""Check HLS multivariant playlists, discontinuities, encryption, byte ranges and local playlists.

FFmpeg makes the fixtures and reads the same playlists as an oracle. All HTTP traffic stays on
127.0.0.1. Where bmpeg deliberately differs from FFmpeg, the check says what it holds instead.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import traceback
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PACKET = 188
SECONDS = 1  # The length of each segment.
PICTURES = 25
SEGMENTS = 3
HOST = "127.0.0.1"


def command(*args, timeout=90):
    return subprocess.check_output(args, stdin=subprocess.DEVNULL, timeout=timeout)


def ffmpeg(*args, strict=True):
    return command("ffmpeg", "-nostdin", "-v", "error", *(["-xerror"] if strict else []), *args)


def pixels(path, *options):
    return ffmpeg(*options, "-i", path, "-map", "0:v", "-fps_mode", "passthrough",
                  "-pix_fmt", "yuv420p", "-f", "rawvideo", "-")


def packets(path):
    """Return {codec type: [(pts, dts)]} in file order, from ffprobe."""
    info = json.loads(command("ffprobe", "-v", "error", "-of", "json", "-show_packets",
                              "-show_entries", "packet=stream_index,codec_type,pts_time,dts_time", path))
    out = {}
    for packet in info["packets"]:
        out.setdefault(packet["codec_type"], []).append(
            (float(packet["pts_time"]), float(packet["dts_time"])))
    return out


def without_counts(data):
    """Clear the continuity counters, the only bits that joining segments may change."""
    data = bytearray(data)
    data[3::PACKET] = bytes(b & 0xF0 for b in data[3::PACKET])
    return bytes(data)


def whole_packets(data):
    assert len(data) % PACKET == 0 and data[::PACKET] == b"G" * (len(data) // PACKET)


# ---------------------------------------------------------------------------------------------
# The server. `routes` replaces answers by path, `alias` maps a path prefix onto another.

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_GET(self):
        server = self.server
        path = self.path.split("?")[0]
        server.requested.append(path)
        route = server.routes.get(path)
        if route:
            status, headers, body = route
            return self.reply(status, headers, body)
        for prefix, target in server.alias.items():
            if path.startswith(prefix):
                path = target + path[len(prefix):]
        file = (Path("www") / path.lstrip("/")).resolve()
        if not file.is_file() or Path("www").resolve() not in file.parents:
            return self.reply(404, {}, b"missing")
        body = file.read_bytes()
        span = self.headers.get("Range")
        if span:
            first, _, last = span.removeprefix("bytes=").partition("-")
            first, last = int(first), min(int(last or len(body) - 1), len(body) - 1)
            if first >= len(body):
                return self.reply(416, {}, b"")
            return self.reply(206, {"Content-Range": f"bytes {first}-{last}/{len(body)}"},
                              body[first:last + 1])
        self.reply(200, {}, body)

    def reply(self, status, headers, body):
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *args):
        pass


@contextmanager
def serving():
    with ThreadingHTTPServer((HOST, 0), Handler) as server:
        server.requested, server.routes, server.alias = [], {}, {}
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield server
        finally:
            server.shutdown()


def url(server, path):
    return f"http://{HOST}:{server.server_port}{path}"


# ---------------------------------------------------------------------------------------------
# Running the two programs.

def environment():
    env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
    return {**env, "PATH": "/nonexistent"}


def bmpeg(source, output, *options, timeout=60):
    """Return (exit code, stderr text). The output file is removed first."""
    Path(output).unlink(missing_ok=True)
    done = subprocess.run([binary, "-i", source, *options, "-c", "copy", output], env=environment(),
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    return done.returncode, (done.stdout + done.stderr).decode("utf-8", "replace")


def bmpeg_ok(source, output, *options):
    code, text = bmpeg(source, output, *options)
    assert code == 0, (source, code, text)
    whole_packets(Path(output).read_bytes())


def refused(source, output, words, *options):
    """bmpeg has to stop with an error that has these words, and leave no output file."""
    code, text = bmpeg(source, output, *options)
    assert code != 0, (source, "was accepted", text)
    assert "bmpeg:" in text and words.lower() in text.lower(), (source, words, text)
    assert not Path(output).exists(), (source, "left an output file")


def ffmpeg_copy(source, output, strict=True):
    ffmpeg("-i", source, "-c", "copy", "-y", output, strict=strict)


def size_of(path):
    info = json.loads(command("ffprobe", "-v", "error", "-of", "json", "-select_streams", "v",
                              "-show_entries", "stream=width,height", path))
    return info["streams"][0]["width"], info["streams"][0]["height"]


def same_as_ffmpeg(server, path, tag, size=None, fetched=None):
    """bmpeg and FFmpeg read the playlist at `path`. Packets, times and pixels have to agree.

    FFmpeg opens every variant, so what it chose is read from its output. `size` is the picture size
    of the variant that both have to end up with, and `fetched` the segments that bmpeg may ask for."""
    ffmpeg_copy(url(server, path), f"{tag}-ff.ts")
    server.requested.clear()
    bmpeg_ok(url(server, path), f"{tag}-bm.ts")
    seen_bm = list(server.requested)
    if size is not None:
        assert size_of(f"{tag}-ff.ts") == size_of(f"{tag}-bm.ts") == size, (tag, size_of(f"{tag}-ff.ts"), size_of(f"{tag}-bm.ts"))
    if fetched is not None:
        assert {p for p in seen_bm if p.endswith(".ts")} == fetched, (tag, seen_bm)
    ff, bm = packets(f"{tag}-ff.ts"), packets(f"{tag}-bm.ts")
    assert {k: len(v) for k, v in ff.items()} == {k: len(v) for k, v in bm.items()}, (tag, ff.keys())
    for kind in ff:
        base_ff, base_bm = min(p for p, _ in ff[kind]), min(p for p, _ in bm[kind])
        for (a, _), (b, _) in zip(ff[kind], bm[kind]):
            assert abs((a - base_ff) - (b - base_bm)) < 0.0015, (tag, kind, a, b)
    assert pixels(f"{tag}-ff.ts") == pixels(f"{tag}-bm.ts"), f"{tag}: decoded pixels differ"
    return seen_bm


# ---------------------------------------------------------------------------------------------
# Fixtures.

def clip(name, source, size, offset=None):
    """Make a clip with video and audio, and cut it into HLS segments in www/NAME/."""
    ffmpeg("-f", "lavfi", "-i", f"{source}=size={size}:rate=25", "-f", "lavfi",
           "-i", "sine=frequency=440:sample_rate=44100", "-t", str(SEGMENTS * SECONDS),
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", str(PICTURES), "-bf", "2",
           "-x264-params", "scenecut=0:open-gop=0", "-c:a", "aac", "-b:a", "64k", f"{name}.mp4")
    cut(name, f"{name}.mp4", offset)


def cut(name, source, offset=None, *options, single=False):
    Path("www", name).mkdir(parents=True, exist_ok=True)
    shift = ["-output_ts_offset", str(offset)] if offset is not None else []
    pattern = f"www/{name}/index.ts" if single else f"www/{name}/p%d.ts"
    flags = ["-hls_flags", "single_file"] if single else []
    ffmpeg("-i", source, "-c", "copy", *shift, "-f", "hls", "-hls_time", str(SECONDS),
           "-hls_playlist_type", "vod", "-hls_segment_filename", pattern, *flags, *options,
           f"www/{name}/index.m3u8")


def segments(name):
    return sorted(Path("www", name).glob("p*.ts"), key=lambda p: int(p.stem[1:]))


def plain(name):
    return b"".join(p.read_bytes() for p in segments(name))


def write(path, text):
    Path("www", path).parent.mkdir(parents=True, exist_ok=True)
    Path("www", path).write_text(text)


def master(*variants, extra=""):
    """Variants are (attributes, uri). The first line of text is the header."""
    lines = ["#EXTM3U", "#EXT-X-VERSION:3", extra] if extra else ["#EXTM3U", "#EXT-X-VERSION:3"]
    for attributes, uri in variants:
        lines += [f"#EXT-X-STREAM-INF:{attributes}", uri]
    return "\n".join(lines) + "\n"


def media(entries, end=True, head=""):
    """Entries are file names, or (tag, file name) pairs for a tag that comes before the file."""
    lines = ["#EXTM3U", "#EXT-X-VERSION:3", f"#EXT-X-TARGETDURATION:{SECONDS}"]
    lines += [head] if head else []
    for entry in entries:
        tag, name = entry if isinstance(entry, tuple) else (None, entry)
        lines += ([tag] if tag else []) + [f"#EXTINF:{SECONDS:.6f},", name]
    return "\n".join(lines + ["#EXT-X-ENDLIST"] * end + [""])


def fixtures():
    Path("www").mkdir()
    clip("low", "testsrc2", "160x96")
    clip("mid", "testsrc2", "240x144")
    clip("high", "testsrc2", "320x192")
    clip("twin", "smptebars", "320x192")
    # Clips for joins: a and b both start at the same time, c a long way later, d a little later.
    clip("a", "testsrc2", "160x96")
    clip("b", "smptebars", "160x96")
    clip("c", "testsrc2", "160x96", offset=50)
    clip("d", "smptebars", "160x96", offset=6)
    for name in ("low", "mid", "high", "twin", "a", "b", "c", "d"):
        assert len(segments(name)) == SEGMENTS, name


# ---------------------------------------------------------------------------------------------
# Checks.

def variant_choice(server):
    # The best picture wins even with the lowest bandwidth, and it sits in the middle of the list.
    write("m.m3u8", master(("BANDWIDTH=5000000,RESOLUTION=160x96", "low/index.m3u8"),
                           ("BANDWIDTH=300000,RESOLUTION=320x192", "high/index.m3u8"),
                           ("BANDWIDTH=2000000,RESOLUTION=240x144", "mid/index.m3u8")))
    want = {f"/high/p{n}.ts" for n in range(SEGMENTS)}
    seen_bm = same_as_ffmpeg(server, "/m.m3u8", "choice", (320, 192), want)
    assert "/low/index.m3u8" not in seen_bm and "/mid/index.m3u8" not in seen_bm, seen_bm
    # Packets are the high clip's own, byte for byte, apart from the counters.
    assert without_counts(Path("choice-bm.ts").read_bytes()) == without_counts(plain("high"))
    # Equal pictures: the first one listed.
    write("tie.m3u8", master(("BANDWIDTH=100,RESOLUTION=320x192", "twin/index.m3u8"),
                             ("BANDWIDTH=900,RESOLUTION=320x192", "high/index.m3u8")))
    want = {f"/twin/p{n}.ts" for n in range(SEGMENTS)}
    same_as_ffmpeg(server, "/tie.m3u8", "tie", (320, 192), want)
    # Without sizes, FFmpeg reads the first variant it can, and bmpeg takes the highest bandwidth.
    # This is a documented difference, so only bmpeg's choice is checked.
    write("nosize.m3u8", master(("BANDWIDTH=100", "low/index.m3u8"), ("BANDWIDTH=900", "high/index.m3u8")))
    server.requested.clear()
    bmpeg_ok(url(server, "/nosize.m3u8"), "nosize.ts")
    assert without_counts(Path("nosize.ts").read_bytes()) == without_counts(plain("high"))
    # A variant without a size loses against one with a size.
    write("mixed.m3u8", master(("BANDWIDTH=9000", "high/index.m3u8"), ("BANDWIDTH=1,RESOLUTION=160x96", "low/index.m3u8")))
    bmpeg_ok(url(server, "/mixed.m3u8"), "mixed.ts")
    assert without_counts(Path("mixed.ts").read_bytes()) == without_counts(plain("low"))
    # Quoted attributes with commas and unknown tags are fine.
    write("odd.m3u8", "#EXTM3U\n#EXT-X-INDEPENDENT-SEGMENTS\n# note\n#EXT-X-SESSION-DATA:DATA-ID=\"x\",VALUE=\"a,b\"\r\n"
          "#EXT-X-STREAM-INF:BANDWIDTH=1,CODECS=\"avc1.64001e,mp4a.40.2\",RESOLUTION=160x96\r\n\r\nlow/index.m3u8\r\n")
    bmpeg_ok(url(server, "/odd.m3u8"), "odd.ts")
    assert without_counts(Path("odd.ts").read_bytes()) == without_counts(plain("low"))


def variant_paths(server):
    # Relative and absolute paths, a dot segment and a full URL on the same server all work.
    for tag, uri in (("abs", "/high/index.m3u8"), ("dots", "./x/../high/index.m3u8"),
                     ("full", url(server, "/high/index.m3u8"))):
        write(f"{tag}.m3u8", master(("BANDWIDTH=1,RESOLUTION=320x192", uri)))
        bmpeg_ok(url(server, f"/{tag}.m3u8"), f"{tag}.ts")
        assert without_counts(Path(f"{tag}.ts").read_bytes()) == without_counts(plain("high")), tag
    # A master in a folder names the variant relative to itself.
    write("sub/m.m3u8", master(("BANDWIDTH=1,RESOLUTION=320x192", "../high/index.m3u8")))
    same_as_ffmpeg(server, "/sub/m.m3u8", "sub")
    # Another host, another port, another scheme and a protocol-relative URL are not followed.
    for uri in ("http://localhost:1/high/index.m3u8", f"http://{HOST}:1/high/index.m3u8", "//example.com/x.m3u8",
                "ftp://example.com/x.m3u8", "file:///etc/passwd", "javascript:alert(1)", "http://u:p@h/x"):
        write("bad.m3u8", master(("BANDWIDTH=1,RESOLUTION=320x192", uri)))
        code, text = bmpeg(url(server, "/bad.m3u8"), "bad.ts")
        assert code != 0 and "bmpeg:" in text and not Path("bad.ts").exists(), (uri, code, text)
    # A segment that names another place is refused too.
    write("seg.m3u8", media(["http://localhost:1/p0.ts"]))
    refused(url(server, "/seg.m3u8"), "seg.ts", "origin")
    write("seg.m3u8", media(["file:///etc/passwd"]))
    refused(url(server, "/seg.m3u8"), "seg.ts", "scheme")


def master_refusals(server):
    # A variant that is itself a master, with the first one and one level down.
    write("deep.m3u8", master(("BANDWIDTH=1,RESOLUTION=2x2", "m.m3u8")))
    refused(url(server, "/deep.m3u8"), "deep.ts", "multivariant")
    # A variant that is not there.
    write("gone.m3u8", master(("BANDWIDTH=1,RESOLUTION=320x192", "gone/index.m3u8")))
    refused(url(server, "/gone.m3u8"), "gone.ts", "gone/index.m3u8")
    # A master without variants, a variant without a URI and a URI without a tag.
    write("none.m3u8", "#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-INDEPENDENT-SEGMENTS\n")
    refused(url(server, "/none.m3u8"), "none.ts", "playlist")
    write("nouri.m3u8", "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\n")
    refused(url(server, "/nouri.m3u8"), "nouri.ts", "no URI")
    write("stray.m3u8", "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nhigh/index.m3u8\nlow/index.m3u8\n")
    refused(url(server, "/stray.m3u8"), "stray.ts", "without a tag")
    # A master mixed with segments, and tags that change which stream to read.
    write("mix.m3u8", "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nhigh/index.m3u8\n#EXTINF:1,\na.ts\n")
    refused(url(server, "/mix.m3u8"), "mix.ts", "both")
    write("steer.m3u8", master(("BANDWIDTH=1,RESOLUTION=2x2", "high/index.m3u8"),
                               extra='#EXT-X-CONTENT-STEERING:SERVER-URI="https://example.com/s"'))
    refused(url(server, "/steer.m3u8"), "steer.ts", "CONTENT-STEERING")
    # Too many variants.
    write("many.m3u8", master(*[(f"BANDWIDTH={n},RESOLUTION=2x2", "high/index.m3u8") for n in range(257)]))
    refused(url(server, "/many.m3u8"), "many.ts", "256")
    # An audio rendition whose own playlist is not there: refused. One inside the video: fine.
    media_line = '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="en",DEFAULT=YES,AUTOSELECT=YES{}\n'
    stream = '#EXT-X-STREAM-INF:BANDWIDTH=1,RESOLUTION=320x192,AUDIO="aud"\nhigh/index.m3u8\n'
    write("aud.m3u8", "#EXTM3U\n" + media_line.format(',URI="nosound/index.m3u8"') + stream)
    refused(url(server, "/aud.m3u8"), "aud.ts", "nosound/index.m3u8")
    write("audmux.m3u8", "#EXTM3U\n" + media_line.format("") + stream)
    bmpeg_ok(url(server, "/audmux.m3u8"), "audmux.ts")
    assert without_counts(Path("audmux.ts").read_bytes()) == without_counts(plain("high"))
    # Subtitles are not audio.
    write("subs.m3u8", '#EXTM3U\n#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="aud",NAME="s",URI="s.m3u8"\n' + stream)
    bmpeg_ok(url(server, "/subs.m3u8"), "subs.ts")


def live_master(server):
    # A live variant behind a master: the variant playlist has no end, and a duration ends the copy.
    write("livev/index.m3u8", media([f"../high/p{n}.ts" for n in range(SEGMENTS)], end=False))
    write("live.m3u8", master(("BANDWIDTH=1,RESOLUTION=320x192", "livev/index.m3u8")))
    bmpeg_ok(url(server, "/live.m3u8"), "live.ts", "-t", "2")
    data = Path("live.ts").read_bytes()
    assert without_counts(data) == without_counts(b"".join(p.read_bytes() for p in segments("high")[:2])), len(data)


def timeline(path):
    return packets(path)


def join_clips(server, names, tag, ffmpeg_gap=None):
    """Join clips with a discontinuity before each but the first, and check the result."""
    entries = []
    for number, name in enumerate(names):
        for n in range(SEGMENTS):
            entries.append(("#EXT-X-DISCONTINUITY" if n == 0 and number else None, f"{name}/p{n}.ts"))
    write(f"{tag}.m3u8", media(entries))
    bmpeg_ok(url(server, f"/{tag}.m3u8"), f"{tag}-bm.ts")
    got = packets(f"{tag}-bm.ts")
    want = {}
    for name in names:
        for kind, items in packets(f"{name}.mp4").items():
            want.setdefault(kind, []).extend(items)
    assert {k: len(v) for k, v in got.items()} == {k: len(v) for k, v in want.items()}, (tag, got.keys())
    for kind, items in got.items():
        dts = [d for _, d in items]
        assert all(b > a for a, b in zip(dts, dts[1:])), (tag, kind, "dts is not increasing")
        ordered = sorted(p for p, _ in items)
        gaps = [b - a for a, b in zip(ordered, ordered[1:])]
        assert max(gaps) < 0.1, (tag, kind, max(gaps), "a gap in the timeline")
    # Every picture is the one of its own clip.
    expected = b"".join(pixels(f"{name}.mp4") for name in names)
    assert pixels(f"{tag}-bm.ts") == expected, f"{tag}: decoded pixels differ"
    # FFmpeg also keeps every packet.
    ffmpeg_copy(url(server, f"/{tag}.m3u8"), f"{tag}-ff.ts", strict=False)
    theirs = packets(f"{tag}-ff.ts")
    assert {k: len(v) for k, v in theirs.items()} == {k: len(v) for k, v in got.items()}, tag
    return got


def discontinuity(server):
    # Two clips that both start at the same time, so the second one restarts the clock.
    got = join_clips(server, ["a", "b"], "restart")
    first, second = got["video"][0][0], got["video"][SEGMENTS * PICTURES][0]
    assert second > first, (first, second)
    # A jump forward by almost a minute, and a short one.
    join_clips(server, ["a", "c"], "forward")
    join_clips(server, ["a", "d"], "short")
    join_clips(server, ["c", "a", "d", "b"], "four")
    # DISCONTINUITY-SEQUENCE is read, and a join without the tag is refused.
    write("dseq.m3u8", media([("#EXT-X-DISCONTINUITY", "b/p0.ts"), "b/p1.ts", "b/p2.ts"], head="#EXT-X-DISCONTINUITY-SEQUENCE:7"))
    bmpeg_ok(url(server, "/dseq.m3u8"), "dseq.ts")
    assert without_counts(Path("dseq.ts").read_bytes()) == without_counts(plain("b"))
    write("nodisc.m3u8", media([f"a/p{n}.ts" for n in range(SEGMENTS)] + [f"b/p{n}.ts" for n in range(SEGMENTS)]))
    # (Without the tag, a clock that jumps back is a damaged stream, and it is refused as before.)
    stopped(url(server, "/nodisc.m3u8"), "nodisc.ts", "discontinuous")
    # A number that is repeated, late or after a segment is refused.
    refused_text = (("seqlate", media(["a/p0.ts"], head="#EXT-X-DISCONTINUITY-SEQUENCE:1\n#EXT-X-DISCONTINUITY-SEQUENCE:2"), "DISCONTINUITY-SEQUENCE"),
                    ("seqbad", media(["a/p0.ts"], head="#EXT-X-DISCONTINUITY-SEQUENCE:x"), "DISCONTINUITY-SEQUENCE"),
                    ("tagval", media([("#EXT-X-DISCONTINUITY:1", "a/p0.ts")]), "DISCONTINUITY"))
    for tag, text, words in refused_text:
        write(f"{tag}.m3u8", text)
        refused(url(server, f"/{tag}.m3u8"), f"{tag}.ts", words)
    # The tag between EXTINF and its file is not a place for it.
    write("inside.m3u8", "#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\n#EXT-X-DISCONTINUITY\na/p0.ts\n#EXT-X-ENDLIST\n")
    refused(url(server, "/inside.m3u8"), "inside.ts", "DISCONTINUITY")


def redirects(server):
    write("v/m.m3u8", master(("BANDWIDTH=1,RESOLUTION=320x192", "../high/index.m3u8")))
    # A playlist, a variant and a segment that moved inside the server.
    server.routes["/old/m.m3u8"] = (302, {"Location": "/v/m.m3u8"}, b"")
    same_as_ffmpeg(server, "/old/m.m3u8", "moved-master")
    server.routes["/high/index.m3u8"] = (301, {"Location": "/moved/index.m3u8"}, b"")
    server.alias["/moved/"] = "/high/"
    # FFmpeg does not manage a moved variant playlist here, so only bmpeg is checked.
    # The segments are found next to the place where the playlist ended up.
    server.requested.clear()
    bmpeg_ok(url(server, "/v/m.m3u8"), "moved.ts")
    assert {p for p in server.requested if p.endswith(".ts")} == {f"/moved/p{n}.ts" for n in range(SEGMENTS)}, server.requested
    del server.routes["/high/index.m3u8"]
    server.alias.clear()
    # A segment that moved: the copy sits at a path that is not redirected.
    shutil.copy("www/high/p1.ts", "www/hop-p1.ts")
    server.routes["/high/p1.ts"] = (307, {"Location": "/hop-p1.ts"}, b"")
    bmpeg_ok(url(server, "/high/index.m3u8"), "moved-segment.ts")
    assert without_counts(Path("moved-segment.ts").read_bytes()) == without_counts(plain("high"))
    server.routes.clear()
    # To another host: FFmpeg follows, bmpeg refuses. Also a loop and a long chain.
    other = f"http://localhost:{server.server_port}/high/index.m3u8"
    server.routes["/x.m3u8"] = (302, {"Location": other}, b"")
    refused(url(server, "/x.m3u8"), "x.ts", "origin")
    server.routes["/loop.m3u8"] = (302, {"Location": "/loop.m3u8"}, b"")
    refused(url(server, "/loop.m3u8"), "loop.ts", "redirect")
    for n in range(8):
        server.routes[f"/chain{n}.m3u8"] = (302, {"Location": f"/chain{n + 1}.m3u8"}, b"")
    server.routes["/chain8.m3u8"] = (302, {"Location": "/high/index.m3u8"}, b"")
    refused(url(server, "/chain0.m3u8"), "chain.ts", "redirect")
    server.routes["/short.m3u8"] = (302, {"Location": "/high/index.m3u8"}, b"")
    bmpeg_ok(url(server, "/short.m3u8"), "short.ts")
    # A redirect without a place, and one to a scheme that is not HTTP.
    server.routes["/nowhere.m3u8"] = (302, {}, b"")
    refused(url(server, "/nowhere.m3u8"), "nowhere.ts", "bmpeg:")
    server.routes["/file.m3u8"] = (302, {"Location": "file:///etc/passwd"}, b"")
    refused(url(server, "/file.m3u8"), "file.ts", "bmpeg:")
    server.routes.clear()


def limits(server):
    # A playlist over the limit, and a segment over the limit.
    server.routes["/big.m3u8"] = (200, {}, b"#EXTM3U\n" + b"#" * (1024 * 1024 + 16) + b"\n")
    refused(url(server, "/big.m3u8"), "big.ts", "bmpeg:")
    server.routes["/high/p0.ts"] = (200, {}, bytes(64 * 1024 * 1024 + PACKET - (64 * 1024 * 1024) % PACKET))
    refused(url(server, "/high/index.m3u8"), "bigseg.ts", "bmpeg:")
    server.routes.clear()
    # Over the limit of segments, and a very long line and very many attributes.
    write("manyseg.m3u8", media(["high/p0.ts"] * 10001, end=True))
    refused(url(server, "/manyseg.m3u8"), "manyseg.ts", "bmpeg:")
    write("longline.m3u8", media(["a" * 3000 + ".ts"]))
    refused(url(server, "/longline.m3u8"), "longline.ts", "too long")
    attrs = ",".join(f"A{n}=1" for n in range(70))
    write("attrs.m3u8", f"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1,{attrs}\nhigh/index.m3u8\n")
    refused(url(server, "/attrs.m3u8"), "attrs.ts", "attributes")
    # A playlist that is not text, and one that is empty.
    server.routes["/bin.m3u8"] = (200, {}, bytes(range(256)))
    refused(url(server, "/bin.m3u8"), "bin.ts", "playlist")
    server.routes["/empty.m3u8"] = (200, {}, b"")
    refused(url(server, "/empty.m3u8"), "empty.ts", "playlist")
    server.routes.clear()


def key_file(directory, key, iv=None):
    Path("www", directory).mkdir(parents=True, exist_ok=True)
    Path("www", directory, "enc.key").write_bytes(key)
    info = Path("www", directory, "info.txt")
    info.write_text("enc.key\n" + f"www/{directory}/enc.key\n" + (iv or ""))
    return info


def encrypted(server):
    key = bytes(range(16, 32))
    info = key_file("aesiv", key, "000102030405060708090a0b0c0d0e0f")
    cut("aesiv", "high.mp4", None, "-hls_key_info_file", str(info))
    text = Path("www/aesiv/index.m3u8").read_text()
    assert "METHOD=AES-128" in text and "iv=0x000102030405060708090a0b0c0d0e0f" in text.lower() or "iv=0x000102030405060708090a0b0c0d0e0f" in text.lower(), text
    assert plain("aesiv") != plain("high")
    same_as_ffmpeg(server, "/aesiv/index.m3u8", "aesiv")
    assert without_counts(Path("aesiv-bm.ts").read_bytes()) == without_counts(plain("high"))
    # Through a master playlist, and the key is fetched once.
    write("aesiv-m.m3u8", master(("BANDWIDTH=1,RESOLUTION=320x192", "aesiv/index.m3u8")))
    server.requested.clear()
    bmpeg_ok(url(server, "/aesiv-m.m3u8"), "aesiv-via.ts")
    assert Path("aesiv-via.ts").read_bytes() == Path("aesiv-bm.ts").read_bytes()
    assert server.requested.count("/aesiv/enc.key") == 1, server.requested
    # No vector in the playlist: the media sequence number is the vector, 16 bytes, big endian.
    Path("www/aesseq").mkdir()
    Path("www/aesseq/enc.key").write_bytes(key)
    lines = ["#EXTM3U", "#EXT-X-VERSION:3", f"#EXT-X-TARGETDURATION:{SECONDS}", "#EXT-X-MEDIA-SEQUENCE:5",
             '#EXT-X-KEY:METHOD=AES-128,URI="enc.key"']
    for n, source in enumerate(segments("high")):
        vector = f"{5 + n:032x}"
        done = subprocess.run(["openssl", "enc", "-aes-128-cbc", "-K", key.hex(), "-iv", vector],
                              input=source.read_bytes(), capture_output=True, check=True)
        Path("www/aesseq", f"p{n}.ts").write_bytes(done.stdout)
        lines += [f"#EXTINF:{SECONDS:.6f},", f"p{n}.ts"]
    write("aesseq/index.m3u8", "\n".join(lines + ["#EXT-X-ENDLIST", ""]))
    same_as_ffmpeg(server, "/aesseq/index.m3u8", "aesseq")
    assert without_counts(Path("aesseq-bm.ts").read_bytes()) == without_counts(plain("high"))
    # A key that was switched off or changed in the middle: segments 0 and 1 plain, 2 encrypted.
    info = key_file("aesmix", key, "00000000000000000000000000000001")
    cut("aesmix", "high.mp4", None, "-hls_key_info_file", str(info))
    mixed = ["#EXTM3U", "#EXT-X-VERSION:3", f"#EXT-X-TARGETDURATION:{SECONDS}"]
    for n in range(SEGMENTS):
        if n == 2:
            mixed.append('#EXT-X-KEY:METHOD=AES-128,URI="enc.key",IV=0x00000000000000000000000000000001')
        mixed += [f"#EXTINF:{SECONDS:.6f},", f"../high/p{n}.ts" if n < 2 else f"p{n}.ts"]
    write("aesmix/mixed.m3u8", "\n".join(mixed + ["#EXT-X-ENDLIST", ""]))
    bmpeg_ok(url(server, "/aesmix/mixed.m3u8"), "aesmix.ts")
    assert without_counts(Path("aesmix.ts").read_bytes()) == without_counts(plain("high")), "mixed keys"
    # Refusals: a wrong key, a short key, no key, SAMPLE-AES, a missing URI, other key formats.
    base = Path("www/aesiv/index.m3u8").read_text()
    server.routes["/aesiv/enc.key"] = (200, {}, bytes(16))
    code, text = bmpeg(url(server, "/aesiv/index.m3u8"), "wrongkey.ts")
    assert code != 0 and not Path("wrongkey.ts").exists(), (code, text)
    server.routes["/aesiv/enc.key"] = (200, {}, bytes(15))
    refused(url(server, "/aesiv/index.m3u8"), "shortkey.ts", "key")
    server.routes["/aesiv/enc.key"] = (404, {}, b"")
    refused(url(server, "/aesiv/index.m3u8"), "nokey.ts", "enc.key")
    server.routes.clear()
    for tag, edit, words in (
            ("sample", lambda t: t.replace("METHOD=AES-128", "METHOD=SAMPLE-AES"), "SAMPLE-AES"),
            ("nouri", lambda t: re.sub(r'URI="[^"]*",?', "", t), "key"),
            ("format", lambda t: t.replace("METHOD=AES-128", 'KEYFORMAT="com.apple.streamingkeydelivery",METHOD=AES-128'), "key format"),
            ("badiv", lambda t: re.sub(r"IV=0x[0-9a-fA-F]+", "IV=0x12", t), "initialization vector"),
            ("method", lambda t: t.replace("METHOD=AES-128", "METHOD=AES-256"), "AES-256"),
            ("twice", lambda t: t.replace("METHOD=AES-128", "METHOD=AES-128,METHOD=NONE"), "attribute")):
        write(f"{tag}.m3u8", edit(base).replace("p0.ts", "aesiv/p0.ts").replace("p1.ts", "aesiv/p1.ts").replace("p2.ts", "aesiv/p2.ts")
              .replace('URI="enc.key"', 'URI="aesiv/enc.key"'))
        refused(url(server, f"/{tag}.m3u8"), f"{tag}.ts", words)
    # A segment that is cut in the middle of a block.
    short = Path("www/aesiv/p0.ts").read_bytes()
    server.routes["/aesiv/p0.ts"] = (200, {}, short[:-5])
    refused(url(server, "/aesiv/index.m3u8"), "cutblock.ts", "bmpeg:")
    server.routes.clear()


def byte_ranges(server):
    cut("range", "high.mp4", single=True)
    text = Path("www/range/index.m3u8").read_text()
    assert "#EXT-X-BYTERANGE:" in text, text
    same_as_ffmpeg(server, "/range/index.m3u8", "range")
    # The bytes are the whole file, in order.
    whole = Path("www/range/index.ts").read_bytes()
    assert without_counts(Path("range-bm.ts").read_bytes()) == without_counts(whole)
    # The offset may be left out when a range follows the one before.
    bare = re.sub(r"(#EXT-X-BYTERANGE:\d+)@\d+", r"\1", text)
    first = text.index("#EXT-X-BYTERANGE:")
    first_line = text[first:text.index("\n", first)]
    bare = bare.replace(re.sub(r"(#EXT-X-BYTERANGE:\d+)@\d+", r"\1", first_line), first_line, 1)
    write("range/bare.m3u8", bare)
    bmpeg_ok(url(server, "/range/bare.m3u8"), "bare.ts")
    assert Path("bare.ts").read_bytes() == Path("range-bm.ts").read_bytes()
    # Only the asked bytes are fetched.
    server.requested.clear()
    bmpeg_ok(url(server, "/range/index.m3u8"), "range2.ts")
    assert server.requested.count("/range/index.ts") == SEGMENTS, server.requested
    # Refusals: a first range without an offset, a bad number, a range past the end, a size of zero.
    entries = re.findall(r"#EXT-X-BYTERANGE:(\d+)@(\d+)", text)
    length, start = entries[0]
    head = "#EXTM3U\n#EXT-X-TARGETDURATION:1\n"
    for tag, tags, words in (
            ("firstbare", f"#EXT-X-BYTERANGE:{length}\n", "byte range"),
            ("rangebad", "#EXT-X-BYTERANGE:x@0\n", "byte range"),
            ("rangezero", "#EXT-X-BYTERANGE:0@0\n", "byte range"),
            ("rangeneg", "#EXT-X-BYTERANGE:5@-1\n", "byte range"),
            ("rangehuge", "#EXT-X-BYTERANGE:99999999999999999999@0\n", "byte range"),
            ("rangetwo", f"#EXT-X-BYTERANGE:{length}@0@1\n", "byte range")):
        write(f"range/{tag}.m3u8", f"{head}{tags}#EXTINF:1,\nindex.ts\n#EXT-X-ENDLIST\n")
        refused(url(server, f"/range/{tag}.m3u8"), f"{tag}.ts", words)
    past = len(whole) + 1000
    write("range/past.m3u8", f"{head}#EXT-X-BYTERANGE:{length}@{past}\n#EXTINF:1,\nindex.ts\n#EXT-X-ENDLIST\n")
    code, text = bmpeg(url(server, "/range/past.m3u8"), "past.ts")
    assert code != 0 and "bmpeg:" in text and not Path("past.ts").exists(), (code, text)
    # A range that is not whole packets.
    write("range/odd.m3u8", f"{head}#EXT-X-BYTERANGE:1000@0\n#EXTINF:1,\nindex.ts\n#EXT-X-ENDLIST\n")
    refused(url(server, "/range/odd.m3u8"), "odd.ts", "MPEG-TS")
    # A server that ignores the range sends everything back: refused, not misread.
    server.routes["/range/index.ts"] = (200, {}, whole)
    code, text = bmpeg(url(server, "/range/index.m3u8"), "ignored.ts")
    assert code != 0 and not Path("ignored.ts").exists(), (code, text)
    server.routes.clear()
    # A range with a key: both together.
    key = bytes(range(32, 48))
    info = key_file("rangeaes", key, "000102030405060708090a0b0c0d0e0f")
    cut("rangeaes", "high.mp4", None, "-hls_key_info_file", str(info), single=True)
    assert "BYTERANGE" in Path("www/rangeaes/index.m3u8").read_text()
    same_as_ffmpeg(server, "/rangeaes/index.m3u8", "rangeaes")


def local_files(server):
    here = Path("local").resolve()
    shutil.copytree("www/high", here / "plain")
    shutil.copytree("www/aesiv", here / "enc")
    (here / "m.m3u8").write_text(master(("BANDWIDTH=1,RESOLUTION=320x192", "plain/index.m3u8")))
    for path, tag in (("plain/index.m3u8", "local-plain"), ("m.m3u8", "local-master"), ("enc/index.m3u8", "local-enc")):
        bmpeg_ok(str(here / path), f"{tag}.ts")
        assert without_counts(Path(f"{tag}.ts").read_bytes()) == without_counts(plain("high")), tag
    # A relative path, and a playlist in the working folder.
    shutil.copy("www/high/index.m3u8", "list.m3u8")
    for n in range(SEGMENTS):
        shutil.copy(f"www/high/p{n}.ts", f"p{n}.ts")
    bmpeg_ok("list.m3u8", "local-rel.ts")
    assert without_counts(Path("local-rel.ts").read_bytes()) == without_counts(plain("high"))
    bmpeg_ok("local/plain/index.m3u8", "local-rel2.ts")
    # FFmpeg reads it the same way.
    ffmpeg_copy(str(here / "plain/index.m3u8"), "local-ff.ts")
    assert len(packets("local-ff.ts")["video"]) == len(packets("local-rel2.ts")["video"])
    # Names that leave the folder, name another place or are not safe.
    for tag, name in (("up", "../p0.ts"), ("deep", "plain/../../p0.ts"), ("root", "/etc/passwd"),
                      ("url", f"http://{HOST}:1/p0.ts"), ("scheme", "file:///etc/passwd"),
                      ("query", "p0.ts?x=1"), ("percent", "p%30.ts"), ("space", "p 0.ts"), ("backslash", "..\\p0.ts")):
        (here / f"{tag}.m3u8").write_text(media([name]))
        code, text = bmpeg(str(here / f"{tag}.m3u8"), f"{tag}.ts")
        assert code != 0 and "bmpeg:" in text and not Path(f"{tag}.ts").exists(), (tag, name, code, text)
    # A master that names a file one level up, or a missing file.
    (here / "upm.m3u8").write_text(master(("BANDWIDTH=1,RESOLUTION=2x2", "../list.m3u8")))
    refused(str(here / "upm.m3u8"), "upm.ts", "below")
    (here / "gonem.m3u8").write_text(master(("BANDWIDTH=1,RESOLUTION=2x2", "gone.m3u8")))
    refused(str(here / "gonem.m3u8"), "gonem.ts", "gone.m3u8")
    refused(str(here / "absent.m3u8"), "absent.ts", "absent.m3u8")
    (here / "empty.m3u8").write_bytes(b"")
    refused(str(here / "empty.m3u8"), "emptyl.ts", "playlist")


def stopped(source, output, words):
    """A failure in the middle of a copy: bmpeg stops with an error. What it wrote before stays whole."""
    code, text = bmpeg(source, output)
    assert code != 0 and "bmpeg:" in text and words.lower() in text.lower(), (source, words, code, text)
    if Path(output).exists():
        whole_packets(Path(output).read_bytes())


def damaged(server):
    # A segment that is cut, one that is not transport stream, and one that is missing.
    cutting = Path("www/high/p1.ts").read_bytes()
    server.routes["/high/p1.ts"] = (200, {}, cutting[:PACKET * 5 + 100])
    stopped(url(server, "/high/index.m3u8"), "cut.ts", "MPEG-TS")
    server.routes["/high/p1.ts"] = (200, {}, b"not a stream" * 100)
    stopped(url(server, "/high/index.m3u8"), "text.ts", "MPEG-TS")
    server.routes["/high/p1.ts"] = (404, {}, b"")
    stopped(url(server, "/high/index.m3u8"), "missing.ts", "p1.ts")
    server.routes["/high/p1.ts"] = (200, {}, b"")
    stopped(url(server, "/high/index.m3u8"), "zero.ts", "bmpeg:")
    server.routes.clear()
    # Playlists that this version does not read.
    good = Path("www/high/index.m3u8").read_text()
    for tag, extra, words in (("map", '#EXT-X-MAP:URI="init.mp4"', "init.mp4"),
                              ("parts", "#EXT-X-PART-INF:PART-TARGET=0.5", "PART-INF"),
                              ("define", '#EXT-X-DEFINE:NAME="a",VALUE="b"', "DEFINE"),
                              ("skip", "#EXT-X-SKIP:SKIPPED-SEGMENTS=3", "SKIP"),
                              ("gap", "#EXT-X-GAP", "GAP")):
        write(f"{tag}.m3u8", good.replace("#EXTINF", extra + "\n#EXTINF", 1).replace('"high/', '"').replace("p0.ts", "high/p0.ts")
              .replace("p1.ts", "high/p1.ts").replace("p2.ts", "high/p2.ts"))
        code, text = bmpeg(url(server, f"/{tag}.m3u8"), f"{tag}.ts")
        assert code != 0 and "bmpeg:" in text and not Path(f"{tag}.ts").exists(), (tag, code, text)
    # Tags that are not known are ignored (RFC 8216, section 6.3.1).
    write("daterange.m3u8", good.replace("#EXTINF", '#EXT-X-DATERANGE:ID="x",START-DATE="2026-01-01T00:00:00Z"\n#EXTINF', 1)
          .replace("p0.ts", "high/p0.ts").replace("p1.ts", "high/p1.ts").replace("p2.ts", "high/p2.ts"))
    bmpeg_ok(url(server, "/daterange.m3u8"), "daterange.ts")
    # Media sequence that goes down (RFC 8216, section 6.2.2) stays an error: here, one that is not first.
    write("down.m3u8", "#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXT-X-MEDIA-SEQUENCE:-1\n#EXTINF:1,\nhigh/p0.ts\n#EXT-X-ENDLIST\n")
    refused(url(server, "/down.m3u8"), "down.ts", "bmpeg:")
    # Not a playlist at all.
    write("html.m3u8", "<html><body>hello</body></html>")
    refused(url(server, "/html.m3u8"), "html.ts", "playlist")


TESTS = (variant_choice, variant_paths, master_refusals, live_master, discontinuity, redirects, limits,
         encrypted, byte_ranges, local_files, damaged)

if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("usage: hls_master.py BMPEG [TEST...]")
    binary = Path(sys.argv[1]).resolve(strict=True)
    failed = []
    with tempfile.TemporaryDirectory(prefix="bmpeg-hls-master-") as directory:
        os.chdir(directory)
        try:
            fixtures()
            with serving() as server:
                for test in [t for t in TESTS if len(sys.argv) < 3 or t.__name__ in sys.argv[2:]]:
                    server.routes.clear()
                    server.alias.clear()
                    try:
                        test(server)
                        print("PASS", test.__name__, flush=True)
                    except Exception:
                        failed.append(test.__name__)
                        print("FAIL", test.__name__, flush=True)
                        traceback.print_exc()
        finally:
            os.chdir("/")
    if failed:
        sys.exit(f"{len(failed)} of {len(TESTS)} HLS groups failed: {', '.join(failed)}")
