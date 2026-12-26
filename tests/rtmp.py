"""RTMP over loopback. Run with python3 -B tests/rtmp.py /absolute/path/to/bmpeg."""
import contextlib
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile
import time
import traceback
from urllib.parse import urlsplit

from flv import packets, same_packets, tags

FF = ["ffmpeg", "-nostdin", "-v", "error"]
BM = [sys.argv[1]]
HOST = "127.0.0.1"


def run(args, timeout=20):
    result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
                            env={**os.environ, "PATH": ""} if args[0] == BM[0] else None)
    assert not result.returncode, (args, result.returncode, result.stderr[-1500:])
    return result.stdout


@contextlib.contextmanager
def process(args):
    p = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                         env={**os.environ, "PATH": ""} if args[0] == BM[0] else None)
    try:
        yield p
    finally:
        if p.poll() is None:
            p.kill()
        p.communicate(timeout=5)


@contextlib.contextmanager
def listener(before, after):
    with socket.socket() as s:
        s.bind((HOST, 0))
        addr = s.getsockname()
    url = f"rtmp://{HOST}:{addr[1]}/app/key"
    args = [*before, "-listen", "1", *after[:1], url, *after[1:]]
    with process(args) as p:
        # Never probe by connecting, as the server takes only one connection.
        for _ in range(500):
            if p.poll() is not None:
                raise AssertionError((args, p.communicate(timeout=2)))
            with socket.socket() as probe:
                try:
                    probe.bind(addr)
                except OSError:
                    break
            time.sleep(.02)
        else:
            raise AssertionError("no listener")
        yield url
        _, err = p.communicate(timeout=20)
        assert p.returncode == 0, (args, p.returncode, err)


def source(folder, hevc=False):
    path = folder / ("hevc.mp4" if hevc else "in.mp4")
    video = ["-c:v", "libx265", "-x265-params", "pools=1:log-level=error"] if hevc else ["-c:v", "libx264"]
    run([*FF, "-f", "lavfi", "-i", "testsrc2=size=160x96:rate=25:duration=2",
         "-f", "lavfi", "-i", "sine=frequency=321:sample_rate=48000:duration=2",
         *video, "-g", "25", "-bf", "2", "-c:a", "aac", path])
    return path


def decode(path, video):
    return run([*FF, "-i", path, "-map", "0:v" if video else "0:a",
                *(["-fps_mode", "passthrough"] if video else []),
                "-f", "rawvideo" if video else "s16le", "-"])


def same_decoded(got, want, video, repeats=1):
    a = decode(got, video)
    b = decode(want, video) * repeats
    if a != b:
        unit = 160 * 96 * 3 // 2 if video else 2
        first = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
        raise AssertionError((got, want, "frames" if video else "samples", len(a) // unit, len(b) // unit,
                              "first difference", first // unit, packets(got)[:3], packets(want)[:3]))


def compare(got, want):
    for stream in ["v", "a"]:
        same_packets(packets(got, stream), packets(want, stream), stream, 1.01)
        same_decoded(got, want, stream == "v")


def publish(folder):
    for hevc in [False, True]:
        src = source(folder, hevc)
        want, got = src.with_suffix(".flv"), folder / f"got-{hevc}.flv"
        run([*FF, "-i", src, "-c", "copy", want])
        with listener(FF, ["-i", "-c", "copy", got]) as url:
            start = time.monotonic()
            run([*BM, *([] if hevc else ["-re"]), "-i", src, "-c", "copy", "-f", "flv", url])
            if not hevc:
                assert 1.5 < time.monotonic() - start < 20
        compare(got, want)


def encode(folder):
    src, got = source(folder), folder / "encoded.flv"
    with listener(FF, ["-i", "-c", "copy", got]) as url:
        run([*BM, "-i", src, "-c:v", "libx264", "-qp", "0", "-c:a", "aac",
             "-ar", "44100", "-f", "flv", url])
    same_decoded(got, src, True)
    assert tags(got)[1][1]["sample_rate"] == "44100"
    assert abs(len(decode(got, False)) // 2 - 88200) < 4096


def play(folder):
    src, want = source(folder), folder / "want.flv"
    run([*FF, "-i", src, "-c", "copy", want])
    for ext in ["flv", "mp4", "mkv", "ts"]:
        got = folder / f"got.{ext}"
        with listener([*FF, "-re", "-i", src, "-c", "copy", "-f", "flv"], []) as url:
            run([*BM, "-i", url, "-c", "copy", got])
        if ext == "flv":
            compare(got, want)
        else:
            same_decoded(got, want, True)
            same_decoded(got, want, False)


def listen(folder):
    src, want = source(folder), folder / "want.flv"
    run([*FF, "-i", src, "-c", "copy", want])
    got = folder / "got.flv"
    with listener([*BM, "-timeout", "5"], ["-i", "-c", "copy", got]) as url:
        run([*FF, "-i", src, "-c", "copy", "-f", "flv", url])
    compare(got, want)
    back = folder / "back.flv"
    with listener([*BM, "-i", src, "-c", "copy", "-f", "flv", "-timeout", "5"], []) as url:
        run([*FF, "-i", url, "-c", "copy", back])
    compare(back, want)


def exact(s, n):
    data = bytearray()
    while len(data) < n:
        more = s.recv(n - len(data))
        assert more, len(data)
        data.extend(more)
    return data


def hostile(folder):
    def message(kind, body):
        return b"\x03\0\0\0" + len(body).to_bytes(3, "big") + bytes([kind]) + bytes(4) + body

    for what, bad in [
        ("version", None), ("timed out", b""),
        ("chunk size", message(1, bytes(4))),
        ("chunk size", message(1, b"\x01\0\0\0")),
        ("8 MiB", b"\x03\0\0\0\xff\xff\xff\x14" + bytes(4)),
        ("AMF", message(20, b"\x02\0\x01a" + b"\x03\0\x01b" * 18)),
        ("_error", message(20, b"\x02\0\x06_error")),
        ("BadName", message(20, b"\x02\0\x08onStatus\x03\0\x04code\x02\0\x19NetStream.Publish.BadName\0\0\x09")),
    ]:
        with socket.socket() as sock:
            sock.bind((HOST, 0))
            sock.settimeout(5)
            sock.listen()
            url = f"rtmp://{HOST}:{sock.getsockname()[1]}/app/key"
            out = folder / "bad.mp4"
            with process([*BM, "-timeout", "1", "-i", url, "-c", "copy", out]) as p:
                with sock.accept()[0] as s:
                    s.settimeout(5)
                    hello = exact(s, 1537)
                    if bad is None:
                        s.sendall(b"\x06")
                    elif bad:
                        s.sendall(hello + hello[1:])
                        exact(s, 1536)
                        s.sendall(bad)
                    _, err = p.communicate(timeout=5)
                    assert p.returncode == 1 and what.encode() in err, (what, p.returncode, err)
            assert not out.exists()


def repeated(folder):
    src, got = source(folder), folder / "twice.flv"
    with listener(FF, ["-i", "-c", "copy", got]) as url:
        run([*BM, "-stream_loop", "1", "-i", src, "-c", "copy", "-f", "flv", url])
    same_decoded(got, src, True, 2)


def relay_cut(sender, receiver):
    # The receiver stops at -t. Keep the publisher connected until its
    # trailer is written, even if the receiver has already closed its end.
    # Do not forward EOF to the receiver. It must stop on the time limit.
    while True:
        ready, _, _ = select.select([receiver, sender], [], [], 5)
        assert ready, "RTMP cut stalled"
        if receiver in ready:
            try:
                data = receiver.recv(65536)
            except ConnectionResetError:
                break
            if not data:
                break
            sender.sendall(data)
        if sender in ready:
            data = sender.recv(65536)
            if not data:
                return
            try:
                receiver.sendall(data)
            except (BrokenPipeError, ConnectionResetError):
                break
    while sender.recv(65536):
        pass


def bounded(folder):
    src, got = source(folder), folder / "cut.mp4"
    with listener([*FF, "-i", src, "-c", "copy", "-f", "flv"], []) as url, socket.socket() as proxy:
        proxy.bind((HOST, 0))
        proxy.listen(1)
        proxy.settimeout(5)
        local = f"rtmp://{HOST}:{proxy.getsockname()[1]}/app/key"
        with process([*BM, "-i", local, "-t", "1", "-c", "copy", got]) as client:
            with proxy.accept()[0] as receiver, socket.create_connection((HOST, urlsplit(url).port), 5) as sender:
                receiver.settimeout(5)
                relay_cut(sender, receiver)
                _, err = client.communicate(timeout=5)
                assert client.returncode == 0, (client.returncode, err)
    assert 24 <= len(packets(got)) <= 28
    assert decode(got, True)[:160 * 96 * 3 // 2] == decode(src, True)[:160 * 96 * 3 // 2]


def refused(folder):
    for scheme in ["rtmps", "rtmpe", "rtmpt", "rtsps", "srt"]:
        url = f"{scheme}://{HOST}/app/key"
        for args in [["-i", url, "-c", "copy", folder / "bad.mp4"],
                     ["-i", folder / "missing.mp4", "-c", "copy", "-f", "flv", url]]:
            with process([*BM, *args]) as p:
                _, err = p.communicate(timeout=5)
                assert p.returncode == 1 and scheme.encode() in err, (args, p.returncode, err)


if __name__ == "__main__":
    cases = [publish, encode, repeated, play, bounded, listen, hostile, refused]
    failed = 0
    for test in cases:
        with tempfile.TemporaryDirectory() as d:
            print(test.__name__, flush=True)
            try:
                test(Path(d))
                assert not list(Path(d).glob("*.tmp.*"))
            except Exception:
                traceback.print_exc()
                failed += 1
    if failed:
        sys.exit(f"{len(cases) - failed} cases passed, {failed} failed")
    print(f"{len(cases)} cases passed")
