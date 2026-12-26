"""Run python3 -B tests/rtsp_prefer_tcp.py /absolute/path/to/bmpeg."""
from contextlib import ExitStack
from pathlib import Path
import re
import select
import socket
import tempfile

from rtmp import BM, FF, HOST, process
from rtsp import disorder, fixture, framed, reply, request, streams, udp_setup
from rtsp_media_types import compare, describe, invalid, offer, reference
from rtsp_user_agent import AGENT

PREFER = ["-rtsp_flags", "prefer_tcp"]
BOTH = ["-rtsp_transport", "udp+tcp"]
REVERSED = ["-rtsp_transport", "tcp+udp"]


def refuse(sock, req, status, *, wrong_seq=False):
    seq = int(req["cseq"]) + int(wrong_seq)
    reason = "Unsupported Transport" if status == 461 else "Bad Request"
    sock.sendall(f"RTSP/1.0 {status} {reason}\r\nCSeq: {seq}\r\nContent-Length: 0\r\n\r\n".encode())


def listener():
    server = socket.socket()
    server.bind((HOST, 0))
    server.listen()
    server.settimeout(6)
    return server


def oracle_order(sdp, options):
    """Ask FFmpeg to negotiate track0. Refuse the first transport and stop at the next."""
    seen = []
    with listener() as server:
        url = f"rtsp://{HOST}:{server.getsockname()[1]}/movie"
        with process([*FF, *options, "-timeout", "3000000", "-i", url, "-c", "copy", "-f", "null", "-"]) as client:
            with server.accept()[0] as sock, sock.makefile("rb") as reader:
                sock.settimeout(5)
                describe(sock, reader, url, sdp)
                for status in (461, 400):
                    if not reader.peek(1).startswith(b"S"):
                        break
                    req = request(reader, "SETUP", url + "/base/track0")
                    value = req["transport"]
                    if "interleaved=" in value:
                        seen.append("tcp")
                    else:
                        assert "client_port=" in value, value
                        seen.append("udp")
                    refuse(sock, req, status)
            client.communicate(timeout=5)
            assert client.returncode != 0
    return seen


def check_released(ports):
    with ExitStack() as stack:
        for port in ports:
            probe = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
            probe.bind((HOST, port))


def serve(sock, url, sdp, mux, attempts, ports, wrong_seq, error):
    with ExitStack() as stack, sock.makefile("rb") as reader:
        seq = 0
        active = set()
        peers = {}
        session = "Session: camera;timeout=30\r\n"

        def receive(method, target):
            nonlocal seq
            req = request(reader, method, target)
            seq += 1
            assert req["cseq"] == str(seq) and req["user-agent"] == AGENT, req
            assert req.get("session") == ("camera" if active else None), req
            return req

        req = receive("OPTIONS", url)
        reply(sock, req, "Public: OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN\r\n")
        req = receive("DESCRIBE", url)
        base = url + "/base/"
        reply(sock, req, f"Content-Type: application/sdp\r\nContent-Base: {base}\r\n", sdp)
        for track, mode, status in attempts:
            req = receive("SETUP", f"{base}track{track}")
            value = req["transport"]
            channel = 4 + track*2
            if mode == "tcp":
                # Both rejected UDP sockets must be free before we accept TCP,
                # even while the client process and control connection are live.
                check_released(ports)
                n = len(active)*2
                assert value == f"RTP/AVP/TCP;unicast;interleaved={n}-{n+1}", value
                selected = f"RTP/AVP/TCP;unicast;interleaved={channel}-{channel+1}"
            else:
                match = re.fullmatch(r"RTP/AVP/UDP;unicast;client_port=(\d+)-(\d+)", value)
                assert match, value
                even, odd = map(int, match.groups())
                assert 0 < even < 65535 and even % 2 == 0 and odd == even + 1
                ports.extend((even, odd))
                if status == 200:
                    selected = udp_setup(stack, value, peers, track)
            if isinstance(status, bytes):
                # Raw first SETUP reply for malformed or mixed-case headers.
                assert seq == 3
                sock.sendall(status + b"\r\nContent-Length: 0\r\n\r\n")
                continue
            if status != 200:
                refuse(sock, req, status, wrong_seq=wrong_seq)
                continue
            active.add(channel)
            reply(sock, req, session + f"Transport: {selected}\r\n")
        if attempts[-1][2] == 200:
            req = receive("PLAY", base)
            reply(sock, req, session)
            wire = bytearray()
            for stamp, channel, data in mux:
                if stamp >= 1.4 or channel not in active:
                    continue
                if peers:
                    peer, port = peers[channel]
                    peer.sendto(data, (HOST, port))
                else:
                    wire.extend(framed(channel, data))
            if wire:
                sock.sendall(wire)
        if active:
            req = receive("TEARDOWN", base)
            if not error:
                reply(sock, req, session)
        assert not reader.read(1), "extra request after final response"


def exchange(out, sdp, mux, options, attempts, error=b"", *, wrong_seq=False):
    ports = []
    with listener() as server:
        url = f"rtsp://{HOST}:{server.getsockname()[1]}/movie"
        args = [*BM, *options, "-user_agent", AGENT, "-timeout", "3000000",
                "-i", url, "-t", "1", "-c", "copy", out]
        with process(args) as client:
            with server.accept()[0] as sock:
                sock.settimeout(6)
                serve(sock, url, sdp, mux, attempts, ports, wrong_seq, error)
            _, err = client.communicate(timeout=6)
            assert client.returncode == int(bool(error)) and error in err, (options, attempts, err)
        assert not select.select([server], [], [], 0)[0], "retried on a new control connection"
    assert out.exists() == (not error) and not list(out.parent.glob("*.tmp.*"))
    check_released(ports)


def response_checks(folder, sdp, mux, ref):
    refused = b"RTSP/1.0 461 Unsupported Transport"
    rejected = folder / "rejected.mp4"
    for mode, options, fallback in [("tcp", PREFER + REVERSED, "udp"), ("udp", BOTH, "tcp")]:
        # A single attempt makes serve() require immediate EOF. exchange()
        # checks for reconnection, leftover files and unreleased UDP ports.
        for name, head, error in [
            ("conflicting CSeq", refused + b"\r\nCSeq: 3\r\ncSeQ: 4", b"duplicate RTSP CSeq"),
            ("wrong CSeq first", refused + b"\r\nCSEQ: 4\r\nCSeq: 3", b"duplicate RTSP CSeq"),
            ("identical CSeq", refused + b"\r\ncseq: 3\r\nCSeq: 3", b"duplicate RTSP CSeq"),
            ("missing CSeq", refused + b"\r\nX-CSeq: 3", b"missing RTSP CSeq"),
            ("malformed CSeq", refused + b"\r\nCSeq: 3, 4", b"CSeq"),
            ("missing separator", b"RTSP/1.0 461\r\nCSeq: 3", b"bad RTSP status"),
            ("extra digit", b"RTSP/1.0 4610 Unsupported\r\nCSeq: 3", b"bad RTSP status"),
            ("control in reason", b"RTSP/1.0 461 Bad\x00Reason\r\nCSeq: 3", b"bad RTSP status"),
            ("ambiguous success", b"RTSP/1.0 200 OK\r\nCSeq: 3\r\ncseq: 4", b"duplicate RTSP CSeq"),
        ]:
            exchange(rejected, sdp, mux, options, [(0, mode, head)], error)
            yield f"{mode} rejects {name}"

        mixed = refused + b"\r\nX-CSeq: 4\r\ncSeQ:\t3 \t"
        out = folder / f"mixed-cseq-{mode}.mp4"
        exchange(out, sdp, mux, options, [(0, mode, mixed), (0, fallback, 200), (1, fallback, 200)])
        compare(out, ref, [0, 1])
        yield f"{mode} retries a single mixed-case CSeq"


def checks(folder):
    src = fixture(folder)
    sdp, mux = streams(src)
    ref = folder / "ordered.mp4"
    reference(src, ref, [0, 1])
    for options, expected in [
        (PREFER, ["tcp", "udp"]),
        (BOTH + PREFER, ["tcp", "udp"]),
        (PREFER + REVERSED, ["tcp", "udp"]),
        (BOTH, ["udp", "tcp"]),
        (REVERSED, ["udp", "tcp"]),
        (PREFER + ["-rtsp_transport", "tcp"], ["tcp"]),
        (PREFER + ["-rtsp_transport", "udp"], ["udp"]),
    ]:
        actual = oracle_order(sdp, options)
        assert actual == expected, (options, actual, expected)
        yield f"FFmpeg negotiation {options} -> {actual}"

    tcp = [(0, "tcp", 200), (1, "tcp", 200)]
    udp = [(0, "udp", 200), (1, "udp", 200)]
    retry = [(0, "tcp", 461), *udp]
    for name, options, attempts in [
        ("preferred", PREFER, tcp),
        ("fallback", PREFER, retry),
        ("combined", BOTH + PREFER, retry),
        ("reversed", PREFER + REVERSED, retry),
        ("explicit-udp", PREFER + ["-rtsp_transport", "udp"], udp),
    ]:
        out = folder / f"{name}.mp4"
        exchange(out, sdp, mux, options, attempts)
        compare(out, ref, [0, 1])
        yield name

    # The two spellings specify the same set, independent of token order.
    refused_udp = (0, "udp", 461)
    swapped = list(disorder(mux, "udp_swap"))
    for options in (BOTH, REVERSED):
        for mode, wire, attempts in [
            ("udp", swapped, udp),
            ("tcp", mux, [refused_udp, *tcp]),
        ]:
            out = folder / f"{options[1]}-{mode}.mp4"
            exchange(out, sdp, wire, options + ["-reorder_queue_size", "2"], attempts)
            compare(out, ref, [0, 1])
            yield f"{options[1]} selects {mode}"

    audio = folder / "audio.mp4"
    audio_ref = folder / "ordered-audio.mp4"
    reference(src, audio_ref, [1])
    exchange(audio, offer(sdp, "audio"), mux, PREFER + ["-allowed_media_types", "audio"],
             [(1, "tcp", 461), (1, "udp", 200)])
    compare(audio, audio_ref, [1])
    yield "first selected track is audio"

    audio_options = REVERSED + ["-allowed_media_types", "audio"]
    audio_tcp = [(1, "udp", 461), (1, "tcp", 200)]
    audio = folder / "audio-tcp.mp4"
    exchange(audio, offer(sdp, "audio"), mux, audio_options, audio_tcp)
    compare(audio, audio_ref, [1])
    yield "audio-only UDP refusal retries track1 on TCP"

    out = folder / "rejected.mp4"
    # Deliver the late packet too. TCP must stay strict despite the UDP
    # preference, and successful UDP must honor the disabled queue.
    prefix = [item for item in mux if item[1] == 6][:7]
    prefix[4], prefix[5] = prefix[5], prefix[4]
    for size, attempts in [("32", audio_tcp), ("0", [udp[1]])]:
        exchange(out, sdp, prefix, audio_options + ["-reorder_queue_size", size],
                 attempts, b"RTP sequence gap")
        yield f"strict {attempts[-1][1]} after dual negotiation"

    exchange(out, sdp, mux, BOTH, [refused_udp], b"wrong RTSP CSeq", wrong_seq=True)
    yield "wrong CSeq on UDP refusal"
    first = (0, "tcp", 461)
    for name, options, attempts in [
        ("explicit UDP", ["-rtsp_transport", "udp"], [refused_udp]),
        ("restricted UDP", PREFER + ["-rtsp_transport", "udp"], [refused_udp]),
        ("different UDP status", BOTH, [(0, "udp", 400)]),
        ("second preferred UDP track", REVERSED, [udp[0], (1, "udp", 461)]),
        ("TCP also refused", BOTH, [refused_udp, first]),
        ("second fallback TCP track", BOTH, [refused_udp, tcp[0], (1, "tcp", 461)]),
        ("default TCP", [], [first]),
        ("explicit TCP", ["-rtsp_transport", "tcp"], [first]),
        ("restricted TCP", PREFER + ["-rtsp_transport", "tcp"], [first]),
        ("different status", PREFER, [(0, "tcp", 400)]),
        ("second TCP track", PREFER, [tcp[0], (1, "tcp", 461)]),
        ("UDP also refused", PREFER, [first, (0, "udp", 461)]),
        ("second UDP track", PREFER, [first, udp[0], (1, "udp", 461)]),
    ]:
        exchange(out, sdp, mux, options, attempts, f"RTSP status {attempts[-1][2]}".encode())
        yield name
    exchange(out, sdp, mux, PREFER, [first], b"wrong RTSP CSeq", wrong_seq=True)
    yield "wrong CSeq"
    for flags in ("", "prefer_udp", "prefer_tcp+listen"):
        invalid(out, ["-rtsp_flags", flags], [], b"-rtsp_flags")
        yield f"invalid {flags!r}"
    invalid(out, PREFER * 2, [], b"-rtsp_flags")
    yield "duplicate flags"
    invalid(out, [], PREFER, b"place -rtsp_flags before -i")
    yield "late flags"
    yield from response_checks(folder, sdp, mux, ref)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        for count, name in enumerate(checks(Path(directory)), 1):
            print(name, flush=True)
        print(f"{count} cases passed")
