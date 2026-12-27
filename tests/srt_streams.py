"""SRT sender with FFmpeg as listener or caller. Usage: python3 -B tests/srt_streams.py /path/to/bmpeg"""
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from hls_fmp4 import ENV, decoded, ffmpeg, same
from net_streams import bound


def port():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def source(folder):
    path = folder / "source.ts"
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x96:rate=25",
           "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", "2",
           "-c:v", "libx264", "-preset", "ultrafast", "-g", "25", "-c:a", "aac", "-f", "mpegts", path)
    return path


def wait_bound(listener, n):
    end = time.monotonic() + 5
    while not bound(n, False):
        assert listener.poll() is None, listener.stderr.read()
        assert time.monotonic() < end, "SRT listener did not bind"
        time.sleep(0.02)


def listen(path, send, size):
    n = port()
    url = f"srt://127.0.0.1:{n}"
    output = path.with_name(f"received-{size}.ts")
    listener = subprocess.Popen(["ffmpeg", "-nostdin", "-v", "error", "-f", "mpegts",
                                 "-i", url + "?mode=listener&listen_timeout=5000000",
                                 "-map", "0:v", "-map", "0:a", "-c", "copy", output], stderr=subprocess.PIPE)
    try:
        wait_bound(listener, n)
        send(n, size)
        _, err = listener.communicate(timeout=12)
        # FFmpeg reports SRT shutdown as an I/O error at EOF. Require a
        # successful remux and compare every packet and every decoded frame.
        assert listener.returncode == 0, err
        same(output, path)
        assert decoded(output) == decoded(path)
        assert decoded(output, "a") == decoded(path, "a")
    finally:
        if listener.poll() is None:
            listener.kill()
            listener.communicate()


def serve(binary, path, size):
    """The file publisher binds first. FFmpeg connects and remuxes all its packets."""
    n = port()
    url = f"srt://127.0.0.1:{n}"
    output = path.with_name(f"served-{size}.ts")
    args = [binary, "-i", path, "-c", "copy", "-f", "mpegts",
            url + f"?mode=listener&listen_timeout=5000000&timeout=3000000&pkt_size={size}"]
    with subprocess.Popen(args, env=ENV, stderr=subprocess.PIPE) as publisher:
        try:
            wait_bound(publisher, n)
            peer = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "mpegts",
                                   "-i", url + "?mode=caller&connect_timeout=2000&timeout=4000000",
                                   "-map", "0:v", "-map", "0:a", "-c", "copy", output],
                                  capture_output=True, timeout=12)
            assert publisher.wait(timeout=6) == 0, publisher.stderr.read()
            assert peer.returncode == 0, peer.stderr
        finally:
            if publisher.poll() is None:
                publisher.kill()
    same(output, path)
    assert decoded(output) == decoded(path)
    assert decoded(output, "a") == decoded(path, "a")


def interrupted(binary, path, drop):
    # In the first case the listener closes cleanly after one video packet
    # while the paced sender still has data. In the second case all writes
    # can succeed but the negotiated delay exceeds the finish deadline.
    n = port()
    url = f"srt://127.0.0.1:{n}"
    latency = 120000 if drop else 2500000
    limit = ["-frames:v", "1"] if drop else []
    listener = subprocess.Popen([
        "ffmpeg", "-nostdin", "-v", "error", "-probesize", "4096", "-analyzeduration", "100000",
        "-f", "mpegts", "-i", url + f"?mode=listener&listen_timeout=5000000&rcvlatency={latency}",
        "-map", "0:v", *limit, "-c", "copy", "-f", "null", "-"], stderr=subprocess.PIPE)
    try:
        wait_bound(listener, n)
        pace = ["-re"] if drop else []
        result = subprocess.run([binary, *pace, "-i", path, "-c", "copy", "-f", "mpegts", url],
                                env=ENV, capture_output=True, timeout=12)
        assert result.returncode == 1, result
        if drop:
            _, err = listener.communicate(timeout=5)
            assert listener.returncode == 0, err
            assert b"peer disconnected" in result.stderr or b"cannot send SRT" in result.stderr, result
        else:
            assert b"SRT peer latency exceeds" in result.stderr, result
    finally:
        if listener.poll() is None:
            listener.kill()
            listener.communicate()


def roundtrip(binary, path):
    """Send to a second bmpeg process and verify both remuxes against the source."""
    n = port()
    url = f"srt://127.0.0.1:{n}"
    output = path.with_name("roundtrip.ts")
    receiver = subprocess.Popen([binary, "-i", url + "?mode=listener&timeout=3000000",
                                 "-c", "copy", output], env=ENV, stderr=subprocess.PIPE)
    try:
        wait_bound(receiver, n)
        sender = subprocess.run([binary, "-i", path, "-c", "copy", "-f", "mpegts",
                                 url + "?mode=caller&pkt_size=376"],
                                env=ENV, capture_output=True, timeout=10)
        assert sender.returncode == 0, sender
        _, error = receiver.communicate(timeout=6)
        assert receiver.returncode == 0, error
        same(output, path)
        for kind in ("v", "a"):
            assert decoded(output, kind) == decoded(path, kind), kind
    finally:
        if receiver.poll() is None:
            receiver.kill()
            receiver.communicate()


def verify(binary, folder):
    path = source(folder)

    def invoke(url):
        return subprocess.run([binary, "-i", path, "-c", "copy", "-f", "mpegts", url],
                              env=ENV, capture_output=True, timeout=10)

    url = f"srt://127.0.0.1:{port()}"
    for args in (["-i", url + "?mode=rendezvous", "-c", "copy", folder / "in.mp4"],
                 ["-i", path, "-c", "copy", "-f", "flv", url]):
        result = subprocess.run([binary, *args], env=ENV, capture_output=True, timeout=5)
        assert result.returncode == 1 and b"network: srt" in result.stderr, result
    assert not (folder / "in.mp4").exists()
    # Invalid combinations are still rejected before reading the source.
    invalid = subprocess.run([binary, "-i", folder / "absent.ts", "-c", "copy",
                              "-f", "mpegts", url + "?mode=listener&connect_timeout=100"],
                             env=ENV, capture_output=True, timeout=5)
    assert invalid.returncode == 1 and b"connect_timeout" in invalid.stderr, invalid
    for query in ("mode=listener&listen_timeout=0", "mode=rendezvous", "passphrase=hidden", "listen=1",
                  "pkt_size=187", "timeout=0", "connect_timeout=10001", "unknown=1"):
        result = invoke(f"srt://127.0.0.1:{port()}?{query}")
        assert result.returncode == 1 and b"network" in result.stderr, (query, result)
    start = time.monotonic()
    result = invoke(f"srt://127.0.0.1:{port()}?connect_timeout=250&timeout=500000")
    assert result.returncode == 1 and time.monotonic() - start < 5, result
    if b"SRT output unavailable" in result.stderr:
        assert not any(Path(f"/usr/lib/{arch}-linux-gnu/libsrt-gnutls.so.1.5").exists()
                       for arch in ("x86_64", "aarch64")), result
        print("SRT unavailable, graceful refusal passed")
        return
    assert b"cannot connect" in result.stderr, result

    start = time.monotonic()
    result = invoke(f"srt://127.0.0.1:{port()}?mode=listener&listen_timeout=250000")
    assert result.returncode == 1 and b"listener timed out" in result.stderr, result
    assert time.monotonic() - start < 5, result

    def send(n, size):
        query = "" if size == 1316 else f"?mode=caller&pkt_size={size}&connect_timeout=2000"
        result = invoke(f"srt://127.0.0.1:{n}" + query)
        assert result.returncode == 0, result

    for size in (1316, 376):
        listen(path, send, size)
        serve(binary, path, size)
    roundtrip(binary, path)
    interrupted(binary, path, drop=True)
    interrupted(binary, path, drop=False)
    print("SRT audio/video remux, loopback, missing and dropped peers, latency and invalid options passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        verify(os.path.abspath(sys.argv[1]), Path(directory))
