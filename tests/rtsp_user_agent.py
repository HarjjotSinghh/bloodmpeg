"""Run python3 -B tests/rtsp_user_agent.py /absolute/path/to/bmpeg."""
from contextlib import ExitStack
from pathlib import Path
import socket
import tempfile

from rtmp import BM, FF, HOST, process, run
from rtsp import compare_copy, fixture, framed, reply, streams, udp_send, udp_setup
from rtsp_media_types import invalid

AGENT = "Camera Monitor/2.0 (west  wing)"


def collect(reader, log, method, url):
    line = reader.readline(4096)
    assert line == f"{method} {url} RTSP/1.0\r\n".encode(), (method, line)
    headers = {}
    for _ in range(24):
        line = reader.readline(4096)
        if line == b"\r\n":
            log.append((method, headers["user-agent"]))
            return headers
        name, value = line.decode().rstrip("\r\n").split(":", 1)
        name = name.lower()
        if name == "user-agent":
            assert name not in headers, "duplicate User-Agent"
        headers[name] = value.strip()
    raise AssertionError("too many request fields")


def serve(sock, url, sdp, mux, transport, keep, abort, oracle):
    log, peers = [], {}
    # Use one URL for both the session and its Content-Base.
    with ExitStack() as stack, sock.makefile("rb") as reader:
        req = collect(reader, log, "OPTIONS", url)
        public = "OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN"
        if keep == "GET_PARAMETER":
            public += ", GET_PARAMETER"
        reply(sock, req, f"Public: {public}\r\n")
        req = collect(reader, log, "DESCRIBE", url)
        reply(sock, req, f"Content-Type: application/sdp\r\nContent-Base: {url}\r\n", sdp)
        session = f"Session: client;timeout={2 if keep else 30}\r\n"
        for i in range(2):
            req = collect(reader, log, "SETUP", f"{url}track{i}")
            if transport == "udp":
                value = udp_setup(stack, req["transport"], peers, i)
            else:
                assert "RTP/AVP/TCP" in req["transport"]
                value = f"RTP/AVP/TCP;unicast;interleaved={4+2*i}-{5+2*i}"
            reply(sock, req, session + f"Transport: {value}\r\n")
        req = collect(reader, log, "PLAY", url)
        reply(sock, req, session)
        if keep:
            req = collect(reader, log, keep, url)
            assert req["session"] == "client"
            reply(sock, req, session)
        if abort:
            sock.sendall(framed(4, b"short"))
        elif peers:
            udp_send(peers, mux, "udp_copy")
        else:
            sock.sendall(b"".join(framed(c, p) for stamp, c, p in mux if stamp < 1.4))
        if oracle:
            # Bound FFmpeg's stream probing. Its client controls when it
            # disconnects, so compare the handshake through PLAY.
            sock.shutdown(socket.SHUT_WR)
        else:
            req = collect(reader, log, "TEARDOWN", url)
            assert req["session"] == "client"
            if not abort:
                reply(sock, req, session)
    return log


def exchange(out, sdp, mux, *, agent=AGENT, transport="tcp", keep=None, abort=False, oracle=False):
    with socket.socket() as server:
        server.bind((HOST, 0))
        server.listen()
        server.settimeout(6)
        url = f"rtsp://{HOST}:{server.getsockname()[1]}/movie/"
        args = [*(FF if oracle else BM), "-rtsp_transport", transport, "-timeout", "3000000"]
        if agent is not None:
            args.extend(["-user_agent", agent])
        args.extend(["-i", url, "-t", "1", "-c", "copy", out])
        with process(args) as client:
            with server.accept()[0] as sock:
                sock.settimeout(6)
                log = serve(sock, url, sdp, mux, transport, keep, abort, oracle)
                _, err = client.communicate(timeout=8)
            assert client.returncode == int(abort), (client.returncode, err)
            if abort:
                assert b"invalid RTP header" in err
    assert out.exists() == (not abort)
    assert not list(out.parent.glob("*.tmp.*"))
    assert all(value == (agent if agent is not None else "bmpeg") for _, value in log), log
    return log


def checks(folder):
    src = fixture(folder)
    sdp, mux = streams(src)
    ref = folder / "ordered.mp4"
    run([*FF, "-ignore_editlist", "1", "-i", src, "-t", "1", "-c", "copy", ref])
    expected = exchange(folder / "ffmpeg.mp4", sdp, mux, oracle=True)
    compare_copy(folder / "ffmpeg.mp4", ref)
    yield "FFmpeg custom User-Agent handshake and media"
    for transport, keep in [("tcp", "GET_PARAMETER"), ("udp", "OPTIONS")]:
        out = folder / f"{transport}.mp4"
        log = exchange(out, sdp, mux, transport=transport, keep=keep)
        assert log == expected + [(keep, AGENT), ("TEARDOWN", AGENT)], log
        compare_copy(out, ref)
        yield f"{transport} handshake, {keep}, teardown and media"

    out = folder / "default.mp4"
    exchange(out, sdp, mux, agent=None)
    compare_copy(out, ref)
    yield "default bmpeg identifier and media"

    rejected = folder / "rejected.mp4"
    log = exchange(rejected, sdp, mux, abort=True)
    assert log == expected + [("TEARDOWN", AGENT)], log
    yield "failed session teardown"
    key = "-user_agent"
    for value in ("", "   ", "a\rb", "a\nb", "a\r\nX-Test: b", "a\tb", "a\x01b", "a\x7fb", "x"*1025):
        invalid(rejected, [key, value], [], b"-user_agent")
        yield f"rejected {value[:16]!r} before connecting"
    invalid(rejected, [key, "one", key, "two"], [], b"repeated -user_agent")
    yield "duplicate option"
    invalid(rejected, [], [key, AGENT], b"place -user_agent before -i")
    yield "misplaced option"


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        for count, name in enumerate(checks(Path(directory)), 1):
            print(name, flush=True)
        print(f"{count} cases passed")
