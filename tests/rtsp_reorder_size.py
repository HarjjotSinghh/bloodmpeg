"""Run python3 -B tests/rtsp_reorder_size.py /absolute/path/to/bmpeg."""
from contextlib import ExitStack
from pathlib import Path
import tempfile

from rtmp import BM, FF, HOST, process
from rtsp import disorder, fixture, framed, reply, request, streams, udp_setup
from rtsp_media_types import compare, invalid, reference
from rtsp_prefer_tcp import PREFER, exchange, listener, refuse

KEY = "-reorder_queue_size"
UDP = [(0, "udp", 200), (1, "udp", 200)]
FALLBACK = [(0, "tcp", 461), *UDP]


def advance(mux, channel, distance):
    """After four ordered packets, deliver one packet early on just one track."""
    wire = list(mux)
    slots = [i for i, (t, c, _) in enumerate(wire) if c == channel and t < 1.4]
    assert 0 < distance < len(slots) - 4
    span = slots[4:5 + distance]
    for dst, src in zip(span, span[-1:] + span[:-1]):
        wire[dst] = mux[src]
    return wire


def negotiate(sock, reader, stack, url, body, mode):
    """Select the original audio track, optionally after rejecting TCP."""
    req = request(reader, "OPTIONS", url)
    reply(sock, req, "Public: OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN\r\n")
    req = request(reader, "DESCRIBE", url)
    reply(sock, req, f"Content-Type: application/sdp\r\nContent-Base: {url}\r\n", body)
    req = request(reader, "SETUP", url + "track1")
    if mode == "fallback":
        assert "interleaved=0-1" in req["transport"]
        refuse(sock, req, 461)
        req = request(reader, "SETUP", url + "track1")
    peers = {}
    if mode == "tcp":
        assert "interleaved=0-1" in req["transport"]
        value = "RTP/AVP/TCP;unicast;interleaved=6-7"
    else:
        value = udp_setup(stack, req["transport"], peers, 1)
    session = "Session: queue;timeout=30\r\n"
    reply(sock, req, session + f"Transport: {value}\r\n")
    req = request(reader, "PLAY", url)
    assert req["session"] == "queue"
    reply(sock, req, session)
    return peers


def audio_case(out, sdp, mux, size, mode="udp", error=None):
    """Probe FFmpeg with complete audio, or check a bmpeg refusal and teardown."""
    options = PREFER if mode == "fallback" else ["-rtsp_transport", mode]
    with listener() as server:
        url = f"rtsp://{HOST}:{server.getsockname()[1]}/movie/"
        args = BM if error else [*FF, "-analyzeduration", "100000", "-probesize", "4096"]
        args = [*args, *options, KEY, str(size), "-allowed_media_types", "audio",
                "-timeout", "3000000", "-i", url, "-t", "1", "-c", "copy", out]
        with process(args) as client, server.accept()[0] as sock, sock.makefile("rb") as reader, ExitStack() as stack:
            sock.settimeout(6)
            peers = negotiate(sock, reader, stack, url, sdp, mode)
            packets = [p for _, c, p in mux if c == 6]
            if peers:
                peer, port = peers[6]
                for packet in packets:
                    peer.sendto(packet, (HOST, port))
            else:
                sock.sendall(b"".join(framed(6, p) for p in packets))
            if error:
                assert request(reader, "TEARDOWN", url)["session"] == "queue"
            _, err = client.communicate(timeout=8)
            assert client.returncode == int(bool(error)), (args, err)
            if error:
                assert error in err, err
    assert out.exists() == (not error) and not list(out.parent.glob("*.tmp.*"))


def checks(folder):
    src = fixture(folder)
    sdp, mux = streams(src)
    ordered = folder / "ordered.mp4"
    audio = folder / "audio.mp4"
    reference(src, ordered, [0, 1])
    reference(src, audio, [1])
    swap = advance(mux, 6, 1)
    two = advance(mux, 6, 2)

    # FFmpeg's default queue depth and error recovery differ from bmpeg.
    # Compare complete media with no loss and with a recoverable gap.
    for size in (-1, 0, 1, 2, 32):
        out = folder / f"ffmpeg-{size}.mp4"
        audio_case(out, sdp, mux if size in (0, 1) else swap, size)
        compare(out, audio, [1])
        yield f"FFmpeg UDP size {size}"

    wrap = list(disorder(mux, "udp_wrap"))
    duplicates = list(disorder(mux, "udp_duplicate"))
    for name, size, wire, attempts in [
        ("default", -1, wrap, UDP),
        ("zero", 0, duplicates, UDP),
        ("one", 1, mux, UDP),
        ("two", 2, wrap, UDP),
        ("three", 3, two, UDP),
        ("maximum", 32, wrap, UDP),
        ("fallback", 2, wrap, FALLBACK),
        ("tcp", 0, mux, [(0, "tcp", 200), (1, "tcp", 200)]),
    ]:
        out = folder / f"{name}.mp4"
        transport = PREFER if attempts == FALLBACK else ["-rtsp_transport", attempts[0][1]]
        exchange(out, sdp, wire, [KEY, str(size), *transport], attempts)
        compare(out, ordered, [0, 1])
        yield f"bmpeg {name} size {size}"

    # Include the late packets. A client silently using the default window
    # could repair the sequence and would fail these refusal checks.
    rejected = folder / "rejected.mp4"
    for mode, size, wire in [
        ("udp", 0, swap), ("udp", 1, swap), ("udp", 2, two),
        ("fallback", 0, swap), ("tcp", 32, swap),
    ]:
        prefix = [item for item in wire if item[1] == 6][:7]
        audio_case(rejected, sdp, prefix, size, mode, b"RTP sequence gap")
        yield f"{mode} rejects gap at size {size}"

    lost = [item for item in swap if item[1] == 6][:5]
    audio_case(rejected, sdp, lost, 2, "udp", b"RTP sequence gap")
    yield "permanent loss in a two-packet window"

    first = next(p for _, c, p in mux if c == 6)
    changed = first[:-1] + bytes([first[-1] ^ 1])
    audio_case(rejected, sdp, [(0, 6, first), (0, 6, changed)], 0, "udp", b"conflicting RTP duplicate")
    yield "conflicting replay with reordering disabled"

    for value in ("", "-2", "-0", "33", "1.5", "2x", " 1", "18446744073709551616"):
        invalid(rejected, [KEY, value], [], b"-reorder_queue_size")
        yield f"invalid size {value!r}"
    invalid(rejected, [KEY, "-1", KEY, "0"], [], b"repeated -reorder_queue_size")
    yield "duplicate queue option"
    invalid(rejected, [], [KEY, "2"], b"place -reorder_queue_size before -i")
    yield "misplaced queue option"


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        for count, name in enumerate(checks(Path(directory)), 1):
            print(name, flush=True)
        print(f"{count} cases passed")
