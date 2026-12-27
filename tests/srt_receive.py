"""SRT caller input from an FFmpeg publisher. Run with python3 -B tests/srt_receive.py /path/to/bmpeg."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from hls_fmp4 import ENV, decoded, same
from srt_streams import port, source, wait_bound


def publish(path, size, url, on_start=None):
    # FFmpeg can close a live SRT output with messages still queued. Send
    # the original TS unchanged via its data muxer, then leave stdin open
    # briefly so the listener drains before closing. Only pad with TS null
    # packets, never drop a picture or audio packet from the comparison.
    data = path.read_bytes()
    assert len(data) % 188 == 0
    null = b"\x47\x1f\xff\x10" + b"\xff" * 184
    padding = (-len(data) % size + 2 * size) // 188
    sender = subprocess.Popen([
        "ffmpeg", "-nostdin", "-v", "error", "-probesize", "32", "-f", "data",
        "-raw_packet_size", str(size), "-i", "pipe:0", "-map", "0:0",
        "-c", "copy", "-flush_packets", "1", "-f", "data",
        url + f"&pkt_size={size}"],
        stdin=subprocess.PIPE, stderr=subprocess.PIPE)

    def feed():
        with sender.stdin as stream:
            stream.write(data + null * padding)
            stream.flush()
            time.sleep(0.5)

    with sender, ThreadPoolExecutor(max_workers=1) as pool:
        writer = pool.submit(feed)
        try:
            if on_start is not None:
                on_start(sender)
            assert sender.wait(timeout=8) == 0, sender.stderr.read()
            writer.result(timeout=3)
        finally:
            if sender.poll() is None:
                sender.kill()


def compare(output, path):
    # Compare every packet and relative timestamp, allowing 1.5 ms for
    # time-base rounding. Decoded audio and video must match exactly.
    same(output, path)
    for kind in ("v", "a"):
        assert decoded(output, kind) == decoded(path, kind), kind


def verify(binary, folder):
    def invoke(url, output):
        return subprocess.run([binary, "-i", url, "-c", "copy", output],
                              env=ENV, capture_output=True, timeout=10)

    missing = folder / "missing.ts"
    for query in ("mode=invalid", "mode=rendezvous", "passphrase=hidden",
                  "timeout=0", "connect_timeout=10001", "unknown=1"):
        result = invoke(f"srt://127.0.0.1:{port()}?{query}", missing)
        assert result.returncode == 1 and b"network" in result.stderr, result
        assert not missing.exists()
    start = time.monotonic()
    result = invoke(f"srt://127.0.0.1:{port()}?connect_timeout=250&timeout=500000", missing)
    assert result.returncode == 1 and time.monotonic() - start < 5, result
    assert not missing.exists()
    if b"SRT input unavailable" in result.stderr:
        assert not any(Path(f"/usr/lib/{arch}-linux-gnu/libsrt-gnutls.so.1.5").exists()
                       for arch in ("x86_64", "aarch64")), result
        print("SRT input unavailable, graceful refusal passed")
        return
    assert b"cannot connect" in result.stderr, result

    path = source(folder)
    for size in (1316, 376):
        n = port()
        url = f"srt://127.0.0.1:{n}"
        output = folder / f"received-{size}.ts"

        def receive(listener):
            wait_bound(listener, n)
            result = invoke(url + "?mode=caller&connect_timeout=2000&timeout=3000000", output)
            assert result.returncode == 0, result

        publish(path, size, url + "?mode=listener&listen_timeout=5000000", receive)
        compare(output, path)
    print("SRT caller input audio/video, absent listener and invalid options passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        verify(os.path.abspath(sys.argv[1]), Path(directory))
