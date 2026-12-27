"""Unencrypted listener input. Run with python3 -B tests/srt_listener.py /path/to/bmpeg."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from hls_fmp4 import ENV
from srt_receive import compare, publish
from srt_streams import port, source, wait_bound


def verify(binary, folder):
    def command(n, query, output):
        url = f"srt://127.0.0.1:{n}?mode=listener&{query}"
        return [binary, "-i", url, "-c", "copy", output]

    missing = folder / "missing.ts"
    for query in ("passphrase=secret", "connect_timeout=5", "listen_timeout=0"):
        result = subprocess.run(command(port(), query, missing), env=ENV, capture_output=True, timeout=5)
        assert result.returncode == 1 and b"network" in result.stderr and not missing.exists(), result
    start = time.monotonic()
    result = subprocess.run(command(port(), "listen_timeout=250000", missing),
                            env=ENV, capture_output=True, timeout=5)
    assert result.returncode == 1 and not missing.exists(), result
    if b"SRT input unavailable" in result.stderr:
        assert not any(Path(f"/usr/lib/{arch}-linux-gnu/libsrt-gnutls.so.1.5").exists()
                       for arch in ("x86_64", "aarch64")), result
        print("SRT input unavailable, graceful refusal passed")
        return
    assert b"listener timed out" in result.stderr and time.monotonic() - start < 5, result
    path = source(folder)
    for size in (1316, 376):
        n = port()
        output = folder / f"listener-{size}.ts"
        args = command(n, "listen_timeout=5000000&timeout=3000000", output)
        with subprocess.Popen(args, env=ENV, stderr=subprocess.PIPE) as listener:
            try:
                wait_bound(listener, n)
                publish(path, size, f"srt://127.0.0.1:{n}?mode=caller&connect_timeout=2000")
                assert listener.wait(timeout=6) == 0, listener.stderr.read()
            finally:
                if listener.poll() is None:
                    listener.kill()
        compare(output, path)
    print("SRT listener audio/video, no-client timeout and invalid options passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        verify(os.path.abspath(sys.argv[1]), Path(directory))
