"""MPEG-TS over UDP, RTP and TCP, sent and received, with real FFmpeg on the other side.

Usage: python3 tests/net_streams.py /absolute/path/to/bmpeg [part of a test name]

Every address is on loopback. bmpeg runs with an empty PATH.
"""
import random
import socket
import subprocess
import time
from pathlib import Path

import hls_fmp4 as base
from hls_fmp4 import ENV, bmpeg, decoded, ffmpeg, packets, same, source


def port(kind=socket.SOCK_DGRAM):
    """A free port with a free one above it, for RTCP."""
    while True:
        with socket.socket(socket.AF_INET, kind) as a, socket.socket(socket.AF_INET, kind) as b:
            a.bind(("127.0.0.1", 0))
            n = a.getsockname()[1]
            try:
                b.bind(("127.0.0.1", n + 1))
                return n
            except OSError:
                continue


def start(*args, program=None):
    return subprocess.Popen([program or base.binary, *map(str, args)], env=None if program else ENV, stdin=subprocess.DEVNULL, stderr=subprocess.PIPE)


def finish(process):
    _, err = process.communicate(timeout=120)
    assert process.returncode == 0, err[-1500:]


def stream(tmp):
    path = tmp / "s.ts"
    ffmpeg("-i", source(tmp), "-t", "4", "-c", "copy", path)
    return path


def bound(n, tcp):
    """Whether a socket on this machine receives on the port. The port is only looked up: binding it here could get in the way."""
    table = Path("/proc/net/tcp" if tcp else "/proc/net/udp")
    if table.exists():
        lines = [line.split() for line in table.read_text().splitlines()[1:]]
        return any(int(f[1].split(":")[1], 16) == n and (not tcp or f[3] == "0A") for f in lines)
    # macOS has no /proc.
    what = [f"-iTCP:{n}", "-sTCP:LISTEN"] if tcp else [f"-iUDP:{n}"]
    return subprocess.run(["lsof", "-nP", *what], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def heard(n, tcp=False):
    """Waits until somebody has bound the port."""
    end = time.time() + 20
    while time.time() < end:
        if bound(n, tcp):
            return
        time.sleep(0.02)
    raise AssertionError("nobody listens")


def test_receive_udp(tmp):
    ts = stream(tmp)
    for i, url in enumerate(("udp://127.0.0.1:{}", "udp://@:{}")):
        n = port()
        ours = start("-i", url.format(n) + "?timeout=2000000", "-c", "copy", tmp / f"o{i}.mp4")
        heard(n)
        ffmpeg("-re", "-i", ts, "-c", "copy", "-f", "mpegts", f"udp://127.0.0.1:{n}?pkt_size=1316")
        finish(ours)
        assert decoded(tmp / f"o{i}.mp4") == decoded(ts)
        assert [len(s[1]) for s in packets(tmp / f"o{i}.mp4")] == [len(s[1]) for s in packets(ts)]


def test_receive_rtp(tmp):
    ts, n = stream(tmp), port()
    ours = start("-i", f"rtp://127.0.0.1:{n}?timeout=2000000", "-c", "copy", tmp / "o.ts")
    heard(n)
    ffmpeg("-re", "-i", ts, "-c", "copy", "-f", "rtp_mpegts", f"rtp://127.0.0.1:{n}")
    finish(ours)
    # FFmpeg never sends the last packets, fewer than fill a datagram, nor the last PES packet of sound.
    got, want = packets(tmp / "o.ts"), packets(ts)
    assert [s[0] for s in got] == [s[0] for s in want]
    for (name, a), (_, b) in zip(got, want):
        keep, of = len(a) - 1, 4 if name == "aac" else 3
        assert keep > len(b) - 20 and [(p[0], p[of]) for p in a[:keep]] == [(p[0], p[of]) for p in b[:keep]], name
    a, b = (ffmpeg("-i", p, "-map", "0:v", "-frames:v", "90", "-fps_mode", "passthrough", "-f", "rawvideo", "-") for p in (tmp / "o.ts", ts))
    assert a == b and len(a) == 90 * 320 * 240 * 3 // 2


def test_receive_bounded(tmp):
    """`-t` ends a stream that does not end."""
    ts, n = stream(tmp), port()
    ours = start("-i", f"udp://127.0.0.1:{n}", "-t", "1", "-c:v", "h264", "-an", tmp / "o.mp4")
    heard(n)
    sender = start("-v", "error", "-re", "-stream_loop", "-1", "-i", ts, "-c", "copy", "-f", "mpegts", f"udp://127.0.0.1:{n}", program="ffmpeg")
    try:
        finish(ours)
    finally:
        sender.kill()
        sender.communicate()
    assert len(packets(tmp / "o.mp4")[0][1]) == 25


def test_receive_disorder(tmp):
    """RTP packets that arrive out of order and twice, among others that are not RTP."""
    ts, n = stream(tmp), port()
    data = ts.read_bytes()
    parts = [bytes([0x80, 33]) + ((65500 + i) % 65536).to_bytes(2, "big") + bytes(8) + data[at:at + 1316] for i, at in enumerate(range(0, len(data), 1316))]
    dice = random.Random(3)
    order = parts[:1]
    for i in range(1, len(parts), 8):
        block = parts[i:i + 8]
        dice.shuffle(block)
        order += block + block[:1]
    ours = start("-i", f"rtp://127.0.0.1:{n}?timeout=1000000", "-c", "copy", tmp / "o.ts")
    heard(n)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        for i, p in enumerate(order):
            s.sendto(p, ("127.0.0.1", n))
            if i % 10 == 0:
                s.sendto(dice.randbytes(40), ("127.0.0.1", n))
                s.sendto(b"", ("127.0.0.1", n))
                time.sleep(0.001)
    finish(ours)
    assert decoded(tmp / "o.ts") == decoded(ts)


def test_receive_tcp(tmp):
    for i, ext in enumerate(("ts", "mkv")):
        src = tmp / f"in{i}.{ext}"
        ffmpeg("-i", source(tmp), "-t", "3", "-c", "copy", src)
        n = port(socket.SOCK_STREAM)
        ours = start("-i", f"tcp://127.0.0.1:{n}?listen=1", "-c", "copy", tmp / f"o{i}.mp4")
        heard(n, True)
        ffmpeg("-i", src, "-c", "copy", "-f", "mpegts" if ext == "ts" else "matroska", f"tcp://127.0.0.1:{n}")
        finish(ours)
        assert decoded(tmp / f"o{i}.mp4") == decoded(src)


def test_split_tcp_header(tmp):
    """A TCP read may end in the middle of the Matroska or MP4 signature."""
    for ext, split in (("mkv", 1), ("mp4", 6)):
        src = tmp / f"in.{ext}"
        out = tmp / f"from-{ext}.mp4"
        ffmpeg("-i", source(tmp), "-t", "1", "-c", "copy", src)
        data = src.read_bytes()
        n = port(socket.SOCK_STREAM)
        ours = start("-i", f"tcp://127.0.0.1:{n}?listen=1&timeout=5000000", "-c", "copy", out)
        heard(n, True)
        with socket.create_connection(("127.0.0.1", n), timeout=5) as peer:
            peer.sendall(data[:split])
            time.sleep(0.1)
            peer.sendall(data[split:])
        finish(ours)
        assert decoded(out) == decoded(src), ext
        assert not list(tmp.glob("*.tmp.*"))


def test_send_udp(tmp):
    n = port()
    theirs = start("-v", "error", "-i", f"udp://127.0.0.1:{n}?timeout=3000000&fifo_size=100000", "-c", "copy", tmp / "f.ts", program="ffmpeg")
    heard(n)
    begun = time.time()
    bmpeg("-re", "-i", stream(tmp), "-c", "copy", "-f", "mpegts", f"udp://127.0.0.1:{n}?pkt_size=1316")
    assert 3 < time.time() - begun < 20
    theirs.communicate(timeout=60)
    assert decoded(tmp / "f.ts") == decoded(tmp / "s.ts")
    assert not list(tmp.glob("*.tmp.*"))


def test_send_rtp(tmp):
    n = port()
    theirs = start("-v", "error", "-i", f"rtp://127.0.0.1:{n}?timeout=3000000", "-t", "3", "-c", "copy", tmp / "f.ts", program="ffmpeg")
    heard(n)
    bmpeg("-re", "-i", source(tmp), "-t", "5", "-c:v", "h264", "-g", "25", "-c:a", "aac", "-f", "rtp_mpegts", f"rtp://127.0.0.1:{n}")
    theirs.communicate(timeout=60)
    got = packets(tmp / "f.ts")
    # FFmpeg opens the port again after its first look, and begins at the next key frame.
    assert [s[0] for s in got] == ["h264", "aac"] and len(got[0][1]) >= 40, [(s[0], len(s[1])) for s in got]


def test_send_tcp(tmp):
    n = port(socket.SOCK_STREAM)
    theirs = start("-v", "error", "-i", f"tcp://127.0.0.1:{n}?listen=1", "-c", "copy", tmp / "f.ts", program="ffmpeg")
    heard(n, True)
    bmpeg("-i", source(tmp), "-c", "copy", "-f", "mpegts", f"tcp://127.0.0.1:{n}")
    finish(theirs)
    assert decoded(tmp / "f.ts") == decoded(source(tmp))


def test_send_to_itself(tmp):
    n = port()
    ours = start("-i", f"udp://127.0.0.1:{n}?timeout=2000000", "-c", "copy", tmp / "o.ts")
    heard(n)
    bmpeg("-i", stream(tmp), "-c", "copy", "-f", "mpegts", f"udp://127.0.0.1:{n}")
    finish(ours)
    same(tmp / "o.ts", tmp / "s.ts")


def test_refusals(tmp):
    ts = stream(tmp)
    for url in ("udp://127.0.0.1", "udp://127.0.0.1:0", "udp://127.0.0.1:99999", "udp://127.0.0.1:5?pkt_size=1", "tcp://127.0.0.1:5?evil=1", "rtp://a b:5"):
        bmpeg("-i", url, "-c", "copy", tmp / "x.mp4", reject="network")
        bmpeg("-i", ts, "-c", "copy", "-f", "mpegts", url, reject="network")
    n = port(socket.SOCK_STREAM)
    bmpeg("-i", f"tcp://127.0.0.1:{n}", "-c", "copy", tmp / "x.mp4", reject="cannot connect")
    bmpeg("-i", f"udp://127.0.0.1:{port()}?timeout=300000", "-c", "copy", tmp / "x.mp4", reject="no data")
    bmpeg("-i", ts, "-c", "copy", f"udp://127.0.0.1:{n}", reject="-f mpegts")


def test_hostile_senders(tmp):
    """Noise, a stream that stops inside a packet, and a connection that closes at once."""
    good = stream(tmp).read_bytes()
    noise = random.Random(9).randbytes(50000)
    for data in (b"", b"\x1a\x45", b"\0\0\0\x20fty", noise, b"\x47" * 40000, good[:1000], noise[:1000] + b"ftyp" * 100):
        n = port(socket.SOCK_STREAM)
        ours = start("-i", f"tcp://127.0.0.1:{n}?listen=1", "-c", "copy", tmp / "x.mp4")
        heard(n, True)
        with socket.create_connection(("127.0.0.1", n)) as s:
            s.sendall(data)
        _, err = ours.communicate(timeout=60)
        assert ours.returncode == 1 and b"bmpeg:" in err, (data[:20], ours.returncode, err)
        assert not (tmp / "x.mp4").exists() and not list(tmp.glob("*.tmp.*"))


if __name__ == "__main__":
    base.TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    base.main()
