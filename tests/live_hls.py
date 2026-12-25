"""Check stream copy from live HLS playlists over HTTP.

FFmpeg makes the segments and decodes the results. All HTTP traffic stays on 127.0.0.1.
The playlist only moves when a check moves it, so no result depends on the encoder's pace.
"""
import functools
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from contextlib import contextmanager
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SEGMENTS = 8
PICTURES = 20  # In each segment, at 25 a second.
SECONDS = PICTURES / 25
PACKET = 188
WAIT = 20


def command(*args):
    return subprocess.check_output(args, stdin=subprocess.DEVNULL, timeout=45)


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", "-xerror", *args)


def pixels(path, *options):
    return ffmpeg("-i", path, "-map", "0:v", *options, "-fps_mode", "passthrough",
                  "-pix_fmt", "yuv420p", "-f", "rawvideo", "-")


def times(path):
    """Return the presentation times of the video packets, counted from the first picture."""
    info = json.loads(command("ffprobe", "-v", "error", "-of", "json", "-select_streams", "v",
                              "-show_packets", path))
    pts = [float(packet["pts_time"]) for packet in info["packets"]]
    return [t - min(pts) for t in pts]


def segment(number):
    return Path("www", f"part{number}.ts").read_bytes()


def without_counts(data):
    """Clear the continuity counters, the only bits that joining segments may change."""
    data = bytearray(data)
    data[3::PACKET] = bytes(b & 0xF0 for b in data[3::PACKET])
    return bytes(data)


def joined(path, numbers):
    """Check that `path` holds exactly these whole segments, joined into one stream."""
    data = Path(path).read_bytes()
    expected = b"".join(map(segment, numbers))
    assert len(data) == len(expected), (path, len(data), len(expected))
    assert without_counts(data) == without_counts(expected), f"{path}: segment bytes changed"
    counts = {}
    for at in range(0, len(data), PACKET):
        assert data[at] == 0x47, (path, at)
        pid = (data[at + 1] & 31) << 8 | data[at + 2]
        if pid != 8191 and data[at + 3] & 16:
            count = data[at + 3] & 15
            assert pid not in counts or count == (counts[pid] + 1) % 16, (path, at, pid)
            counts[pid] = count
    pictures = len(numbers) * PICTURES
    before, after = times("clip.mp4")[:pictures], times(path)
    assert len(after) == pictures, (path, len(after), pictures)
    assert all(abs(a - b) < 0.0015 for a, b in zip(before, after)), (before, after)
    assert pixels(path) == pixels("clip.mp4", "-frames:v", str(pictures)), "decoded pixels changed"


class Handler(SimpleHTTPRequestHandler):
    def do_GET(self):
        self.server.requested.append(self.path)
        if self.path != "/live.m3u8":
            return super().do_GET()
        data = self.server.playlist
        self.send_response(200)
        self.send_header("Content-Type", "application/vnd.apple.mpegurl")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class Live:
    """One live playlist and one bmpeg process that reads it."""

    def __init__(self, server, output, options):
        self.server, self.output = server, Path(output)
        self.log = tempfile.TemporaryFile()
        env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
        self.process = subprocess.Popen(
            [binary, "-i", f"http://127.0.0.1:{server.server_port}/live.m3u8", *options,
             "-c", "copy", output],
            env={**env, "PATH": "/nonexistent"}, stdin=subprocess.DEVNULL,
            stdout=self.log, stderr=self.log)

    def errors(self):
        # Read by offset, because the child shares the file position.
        return os.pread(self.log.fileno(), 65536, 0)

    def size(self):
        return self.output.stat().st_size if self.output.exists() else 0

    def polls(self):
        return self.server.requested.count("/live.m3u8")

    def until(self, ready, what):
        """Wait for `ready` while the process keeps running."""
        deadline = time.monotonic() + WAIT
        while not ready():
            assert self.process.poll() is None, (what, self.process.returncode, self.errors())
            assert time.monotonic() < deadline, (what, self.size(), self.server.requested, self.errors())
            time.sleep(0.02)

    def holds(self, count):
        """Wait until the output file holds the first `count` segments, before the stream ends."""
        size = sum(len(segment(n)) for n in range(count))
        self.until(lambda: self.size() >= size, f"{count} segments in {self.output}")
        assert self.size() == size, (self.size(), size)
        assert self.process.poll() is None, f"stopped before the end: {self.errors()}"

    def finish(self, code=0):
        try:
            result = self.process.wait(WAIT)
        except subprocess.TimeoutExpired:
            raise AssertionError(("still running", self.server.requested, self.errors())) from None
        assert result == code, (result, code, self.errors())


def window(first, last, ended=False):
    """A playlist of segments `first` to `last`, whose media sequence is the segment number."""
    lines = ["#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-TARGETDURATION:1", f"#EXT-X-MEDIA-SEQUENCE:{first}"]
    for number in range(first, last + 1):
        lines += [f"#EXTINF:{SECONDS:.6f},", f"part{number}.ts"]
    return "\n".join(lines + ["#EXT-X-ENDLIST"] * ended + [""]).encode()


@contextmanager
def live(playlist, output, *options):
    handler = functools.partial(Handler, directory="www")
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        server.requested, server.playlist = [], playlist
        threading.Thread(target=server.serve_forever, daemon=True).start()
        reader = None
        try:
            reader = Live(server, output, options)
            yield reader
        finally:
            if reader:
                if reader.process.poll() is None:
                    reader.process.kill()
                    reader.process.wait()
                reader.log.close()
            server.shutdown()


def fetched(reader):
    return [path for path in reader.server.requested if path != "/live.m3u8"]


def fixtures():
    Path("www").mkdir()
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x96:rate=25", "-frames:v", str(SEGMENTS * PICTURES),
           "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", str(PICTURES), "-bf", "2",
           "-x264-params", "scenecut=0:open-gop=0", "clip.mp4")
    ffmpeg("-i", "clip.mp4", "-c", "copy", "-f", "hls", "-hls_time", str(SECONDS),
           "-hls_playlist_type", "vod", "-hls_segment_filename", "www/part%d.ts", "made.m3u8")
    assert len(list(Path("www").glob("part*.ts"))) == SEGMENTS
    for number in range(SEGMENTS):
        assert len(times(f"www/part{number}.ts")) == PICTURES, number


def sliding_window():
    # Three segments, so a reader that starts three from the live edge starts at the first.
    with live(window(0, 2), "sliding.ts") as reader:
        reader.holds(3)
        # An unchanged playlist adds nothing.
        polls = reader.polls()
        reader.until(lambda: reader.polls() >= polls + 3, "playlist reloads")
        reader.holds(3)
        # Two old segments and one new one.
        reader.server.playlist = window(1, 3)
        reader.holds(4)
        # One old segment and two new ones.
        reader.server.playlist = window(3, 5)
        reader.holds(6)
        # No shared segment, but the next number follows, so nothing is missing.
        reader.server.playlist = window(6, 6)
        reader.holds(7)
        assert b"#EXT-X-ENDLIST" not in reader.server.playlist
        # The media sequence never goes down (RFC 8216, section 6.2.2), so segment 6 comes first.
        reader.server.playlist = window(6, 7, ended=True)
        reader.finish()
        assert fetched(reader) == [f"/part{n}.ts" for n in range(SEGMENTS)], reader.server.requested
    joined("sliding.ts", range(SEGMENTS))


def gap_refusal():
    with live(window(0, 2), "gap.ts") as reader:
        reader.holds(3)
        # Segment 3 left the window before the reader saw it.
        reader.server.playlist = window(4, 6)
        reader.finish(1)
        assert b"bmpeg:" in reader.errors(), reader.errors()
    # Whether the part before the gap stays is not fixed here. Nothing after the gap may follow it.
    if Path("gap.ts").exists():
        joined("gap.ts", range(3))


def duration_stop():
    # The playlist never ends. A time inside a segment keeps that whole segment, and a time
    # on a boundary takes no further one.
    for name, seconds, count in (("inside.ts", SECONDS * 1.5, 2), ("boundary.ts", SECONDS * 2, 2)):
        with live(window(0, 2), name, "-t", f"{seconds:g}") as reader:
            reader.finish()
        joined(name, range(count))


def duration_across_reload():
    with live(window(0, 2), "reload.ts", "-t", f"{SECONDS * 3.5:g}") as reader:
        reader.holds(3)
        reader.server.playlist = window(2, 5)
        reader.finish()
    joined("reload.ts", range(4))


def growing_fragments():
    """A live playlist of fragmented MP4, with an initialization section, that grows into one MP4 file."""
    Path("www/f").mkdir()
    ffmpeg("-i", "clip.mp4", "-c", "copy", "-hls_time", str(SECONDS), "-hls_segment_type", "fmp4", "-hls_playlist_type", "vod",
           "-hls_segment_filename", "www/f/part%d.m4s", "www/f/made.m3u8")

    def grown(last, ended=False):
        text = window(0, last, ended).decode().replace("part", "f/part").replace(".ts", ".m4s")
        return text.replace("#EXTINF", '#EXT-X-MAP:URI="f/init.mp4"\n#EXTINF', 1).encode()
    with live(grown(2), "grown.mp4") as reader:
        for last in range(3, SEGMENTS):
            reader.until(lambda: f"/f/part{last - 1}.m4s" in reader.server.requested, f"segment {last - 1}")
            reader.server.playlist = grown(last, last == SEGMENTS - 1)
        reader.finish()
        assert reader.server.requested.count("/f/init.mp4") == 1, reader.server.requested
    before, after = times("clip.mp4"), times("grown.mp4")
    assert len(before) == len(after) and all(abs(a - b) < 0.0015 for a, b in zip(before, after))
    assert pixels("grown.mp4") == pixels("clip.mp4")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: live_hls.py BMPEG")
    binary = Path(sys.argv[1]).resolve(strict=True)
    tests = (sliding_window, gap_refusal, duration_stop, duration_across_reload, growing_fragments)
    failed = []
    with tempfile.TemporaryDirectory(prefix="bmpeg-live-hls-") as directory:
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
        sys.exit(f"{len(failed)} of {len(tests)} live HLS groups failed: {', '.join(failed)}")
