"""Run python3 -B tests/rtsp_control_urls.py /absolute/path/to/bmpeg."""
from pathlib import Path
import select
import socket
import tempfile

from rtmp import BM, FF, HOST, process
from rtsp import compare_copy, fixture, framed, reply, request, streams
from rtsp_media_types import reference


def camera():
    server = socket.socket()
    server.bind((HOST, 0))
    server.listen()
    server.settimeout(6)
    return server


def controls(sdp, aggregate, video, audio):
    for old, new in [("*", aggregate), ("track0", video), ("track1", audio)]:
        line = f"a=control:{old}\r\n".encode()
        assert sdp.count(line) == 1
        sdp = sdp.replace(line, f"a=control:{new}\r\n".encode())
    return sdp


def serve(sock, url, body, base, targets, play, mux, oracle):
    with sock.makefile("rb") as reader:
        req = request(reader, "OPTIONS", url)
        reply(sock, req, "Public: OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN\r\n")
        req = request(reader, "DESCRIBE", url)
        assert req["accept"] == "application/sdp"
        reply(sock, req, f"Content-Type: application/sdp\r\nContent-Base: {base}\r\n", body)
        session = "Session: camera;timeout=30\r\n"
        for i, target in enumerate(targets):
            # Check the exact request line, including host spelling, escapes
            # and query, on the same accepted connection as DESCRIBE.
            req = request(reader, "SETUP", target)
            assert req.get("session") == ("camera" if i else None)
            assert "RTP/AVP/TCP" in req["transport"]
            channel = 4 + i * 2
            reply(sock, req, session + f"Transport: RTP/AVP/TCP;unicast;interleaved={channel}-{channel+1}\r\n")
        if play is None:
            assert not reader.read(1), "followed rejected camera URL"
            return
        req = request(reader, "PLAY", play)
        assert req["session"] == "camera"
        reply(sock, req, session)
        sock.sendall(b"".join(framed(c, p) for stamp, c, p in mux if stamp < 1.4))
        if oracle:
            sock.shutdown(socket.SHUT_WR)
        else:
            req = request(reader, "TEARDOWN", play)
            assert req["session"] == "camera"
            reply(sock, req, session)


def exchange(server, out, url, body, base, targets, play, mux, *, oracle=False, error=None):
    args = [*(FF if oracle else BM), "-rtsp_transport", "tcp", "-timeout", "3000000",
            "-i", url, "-t", "1", "-c", "copy", out]
    with process(args) as client:
        with server.accept()[0] as sock:
            sock.settimeout(6)
            serve(sock, url, body, base, targets, play, mux, oracle)
            _, err = client.communicate(timeout=8)
        assert client.returncode == int(bool(error)), (args, err)
        if error:
            assert error in err, (args, err)
    assert not select.select([server], [], [], 0)[0], "reconnected to camera"
    assert out.exists() == (not error) and not list(out.parent.glob("*.tmp.*"))


def checks(folder):
    src = fixture(folder)
    sdp, mux = streams(src)
    ref = folder / "ordered.mp4"
    reference(src, ref, [0, 1])
    # Port 554 equivalence is covered in the RTSP units. This server needs
    # neither a privileged port nor a change to the host's name resolution.
    with camera() as server, camera() as other:
        port = server.getsockname()[1]
        url = f"rtsp://localhost:{port}/Input/"
        base = f"rtsp://LoCaLhOsT:{port}/Cam/Live/"
        video = "TrackID=One?Key=X%2Fy&Case=Ab"
        audio = "TrackID=Two?Key=Aa%2bB"
        aggregate = f"rtsp://LOCALHOST:{port}/Session/Play?Token=AA%2fb"
        absolute = [f"rtsp://LOCALhost:{port}/Hi/{video}", f"rtsp://localHOST:{port}/Lo/{audio}"]
        for name, content_base, body, targets, play in [
            ("base", base, controls(sdp, "*", video, audio), [base + video, base + audio], base),
            ("absolute", url, controls(sdp, aggregate, *absolute), absolute, aggregate),
        ]:
            for oracle in (True, False):
                client = "ffmpeg" if oracle else "bmpeg"
                out = folder / f"{name}-{client}.mp4"
                exchange(server, out, url, body, content_base, targets, play, mux, oracle=oracle)
                compare_copy(out, ref)
                yield f"{client} {name} exact SETUP, PLAY and packet copy"

        # Even two spellings resolving to loopback are distinct hosts.
        foreign = f"rtsp://localhost:{other.getsockname()[1]}/Elsewhere"
        alias = f"rtsp://127.0.0.1:{port}/Track"
        different = b"different RTSP authority"
        rejected = folder / "rejected.mp4"
        for name, content_base, session, track, reason in [
            ("foreign base", foreign, "*", video, different),
            ("foreign session", base, foreign, video, different),
            ("foreign track", base, "*", foreign, different),
            ("host alias", base, "*", alias, different),
            ("implicit port", base, "*", "rtsp://LOCALHOST/Track", different),
            ("userinfo", base, "*", f"rtsp://user@localhost:{port}/Track", b"authentication"),
            ("empty host", "rtsp:///Live", "*", video, b"invalid RTSP host"),
            ("port suffix", base, "*", f"rtsp://localhost:{port}x/Track", b"invalid RTSP port"),
            ("two ports", base, "*", f"rtsp://localhost:{port}:554/Track", b"invalid RTSP port"),
            ("network path", base, "*", f"//localhost:{port}/Track", b"unsupported control URL"),
            ("missing bracket", base, "*", "rtsp://[::1/Track", b"invalid RTSP literal"),
        ]:
            body = controls(sdp, session, track, audio)
            exchange(server, rejected, url, body, content_base, [], None, mux, error=reason)
            assert not select.select([other], [], [], 0)[0], "connected to advertised foreign port"
            yield f"refused {name} before SETUP"


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        for count, name in enumerate(checks(Path(directory)), 1):
            print(name, flush=True)
        print(f"{count} cases passed")
