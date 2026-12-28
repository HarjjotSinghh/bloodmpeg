"""Check network, subtitle, metadata and filter graph workflows of the installed CLI.

FFmpeg generates the fixtures and checks the results. All HTTP traffic stays on 127.0.0.1.
"""
import functools
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import traceback
from contextlib import contextmanager
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

FRAMES = 100
GRAPH = "[0:v]split[a][b];[b]hflip[c];[a][c]hstack[out]"


def command(*args):
    return subprocess.check_output(args, stdin=subprocess.DEVNULL, timeout=45)


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", "-xerror", *args)


def convert(*args, reject=False):
    env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
    result = subprocess.run([binary, *args], env={**env, "PATH": "/nonexistent"},
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=45)
    assert result.returncode == int(reject), (args, result.returncode, result.stderr)
    if reject:
        assert b"bmpeg:" in result.stderr, (args, result.stderr)


def probe(path):
    return json.loads(command("ffprobe", "-v", "error", "-of", "json", "-show_format",
                              "-show_streams", "-show_packets", path))


def pixels(path):
    return ffmpeg("-i", path, "-map", "0:v", "-fps_mode", "passthrough", "-pix_fmt", "yuv420p",
                  "-f", "rawvideo", "-")


def slices(path):
    """Return the coded picture NAL units, ignoring parameter sets, SEI and delimiters."""
    bitstream = ["-bsf:v", "h264_mp4toannexb"] if Path(path).suffix == ".mp4" else []
    data = ffmpeg("-i", path, "-map", "0:v", "-c", "copy", *bitstream, "-f", "h264", "-")
    units = [unit.rstrip(b"\0") for unit in re.split(b"\0\0\1", data)]
    return [unit for unit in units if unit and unit[0] & 31 in (1, 5)]


def copied(source, target, container):
    """Check that a stream copy kept every coded picture, its timing and its pixels."""
    before, after = probe(source), probe(target)
    assert container in after["format"]["format_name"].split(","), after["format"]
    assert [s["codec_name"] for s in after["streams"]] == ["h264"], after["streams"]
    times = []
    for info in (before, after):
        pts = [float(p["pts_time"]) for p in info["packets"]]
        times.append([t - min(pts) for t in pts])
    assert len(times[0]) == len(times[1]) == FRAMES, [len(t) for t in times]
    assert all(abs(a - b) < 0.0015 for a, b in zip(*times)), times
    expected = slices(source)
    assert len(expected) >= FRAMES and slices(target) == expected, "coded pictures changed"
    assert pixels(target) == pixels(source), "decoded pixels changed"


class Handler(SimpleHTTPRequestHandler):
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".mp4": "video/mp4",
                      ".m3u8": "application/vnd.apple.mpegurl", ".ts": "video/mp2t"}

    def do_GET(self):
        self.server.requested.append(self.path)
        # Both error responses carry real media, so ignoring the error would yield a file.
        if self.path in ("/missing.mp4", "/truncated.mp4"):
            data = Path(self.directory, "clip.mp4").read_bytes()
            truncated = self.path == "/truncated.mp4"
            self.send_response(200 if truncated else 404)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data[:len(data) // 2] if truncated else data)
        else:
            super().do_GET()

    def log_message(self, *args):
        pass


@contextmanager
def serve(directory):
    handler = functools.partial(Handler, directory=directory)
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        server.requested = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", server.requested
        finally:
            server.shutdown()


def fixtures():
    Path("www").mkdir()
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x96:rate=25", "-frames:v", str(FRAMES),
           "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "20", "-bf", "2",
           "-x264-params", "scenecut=0:open-gop=0", "-metadata", "title=Old title",
           "-movflags", "+faststart", "www/clip.mp4")
    ffmpeg("-i", "www/clip.mp4", "-c", "copy", "-f", "hls", "-hls_time", "0.8",
           "-hls_playlist_type", "vod", "-hls_segment_filename", "www/part%d.ts", "www/show.m3u8")
    assert len(list(Path("www").glob("part*.ts"))) == 5


def http_mp4():
    with serve("www") as (url, requested):
        convert("-i", f"{url}/clip.mp4", "-c", "copy", "http.mp4")
        assert "/clip.mp4" in requested, requested
    copied("www/clip.mp4", "http.mp4", "mp4")


def http_fragmented():
    """A fragmented MP4 from a server is read like a local one."""
    ffmpeg("-i", "www/clip.mp4", "-c", "copy", "-movflags", "frag_keyframe+empty_moov",
           "www/frag.mp4")
    assert b"moof" in Path("www/frag.mp4").read_bytes()
    with serve("www") as (url, requested):
        convert("-i", f"{url}/frag.mp4", "-c", "copy", "http_frag.mp4")
        assert "/frag.mp4" in requested, requested
    copied("www/clip.mp4", "http_frag.mp4", "mp4")


def http_hls():
    with serve("www") as (url, requested):
        convert("-i", f"{url}/show.m3u8", "-c", "copy", "http.ts")
        assert {"/show.m3u8", *(f"/part{i}.ts" for i in range(5))} <= set(requested), requested
    copied("www/clip.mp4", "http.ts", "mpegts")


def http_errors():
    before = sorted(Path().rglob("*"))
    with serve("www") as (url, requested), socket.socket() as closed:
        # Bound without listening, so connections are refused and nothing else takes the port.
        closed.bind(("127.0.0.1", 0))
        refused = f"http://127.0.0.1:{closed.getsockname()[1]}"
        for address, output in [
            (f"{url}/missing.mp4", "bad.mp4"), (f"{url}/truncated.mp4", "bad.mp4"),
            (f"{url}/missing.m3u8", "bad.ts"), (f"{refused}/clip.mp4", "bad.mp4"),
        ]:
            convert("-i", address, "-c", "copy", output, reject=True)
            left = sorted(set(Path().rglob("*")) - set(before))
            assert not left, (address, left)
        assert {"/missing.mp4", "/truncated.mp4", "/missing.m3u8"} <= set(requested), requested


def subtitles():
    Path("subs.srt").write_bytes((
        "1\n00:00:00,000 --> 00:00:01,250\nFirst line\nSecond line\n\n"
        "2\n00:00:01,500 --> 00:00:02,999\n<i>Caf\u00e9</i> \u65e5\u672c\u8a9e\n\n"
        "3\n01:02:03,004 --> 01:02:05,678\nPast one hour\n"
    ).replace("\n", "\r\n").encode())
    convert("-i", "subs.srt", "subs.vtt")
    assert re.match(rb"(\xef\xbb\xbf)?WEBVTT[^\r\n]*\r?\n\r?\n", Path("subs.vtt").read_bytes())
    expected, actual = (ffmpeg("-i", path, "-f", "srt", "-") for path in ("subs.srt", "subs.vtt"))
    assert expected.count(b"-->") == 3 and actual == expected, (actual, expected)


def metadata():
    tags = {"title": "Caf\u00e9 night = take 2", "artist": "Test Artist"}
    options = [arg for key, value in tags.items() for arg in ("-metadata", f"{key}={value}")]
    convert("-i", "www/clip.mp4", *options, "-c", "copy", "tagged.mp4")
    found = probe("tagged.mp4")["format"].get("tags", {})
    assert {key: found.get(key) for key in tags} == tags, found
    copied("www/clip.mp4", "tagged.mp4", "mp4")


def filter_graph():
    graph = ("-filter_complex", GRAPH, "-map", "[out]")
    convert("-i", "www/clip.mp4", *graph, "-qp", "0", "stacked.mp4")
    streams = probe("stacked.mp4")["streams"]
    assert [(s["codec_name"], s["width"], s["height"]) for s in streams] == [("h264", 320, 96)], streams
    expected = ffmpeg("-i", "www/clip.mp4", *graph, "-fps_mode", "passthrough",
                      "-pix_fmt", "yuv420p", "-f", "rawvideo", "-")
    assert len(expected) == FRAMES * 320 * 96 * 3 // 2
    assert pixels("stacked.mp4") == expected, "stacked pixels differ"


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: workflows.py BMPEG")
    binary = Path(sys.argv[1]).resolve(strict=True)
    tests = (http_mp4, http_fragmented, http_hls, http_errors, subtitles, metadata, filter_graph)
    failed = []
    with tempfile.TemporaryDirectory(prefix="bmpeg-workflows-") as directory:
        os.chdir(directory)
        try:
            fixtures()
            for test in tests:
                try:
                    test()
                    print("PASS", test.__name__, flush=True)
                except Exception:
                    failed.append(test.__name__)
                    print("FAIL", test.__name__, flush=True)
                    traceback.print_exc()
        finally:
            os.chdir("/")
    if failed:
        sys.exit(f"{len(failed)} of {len(tests)} workflow groups failed: {', '.join(failed)}")
