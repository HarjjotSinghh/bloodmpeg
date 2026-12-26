"""RTSP Basic authentication over loopback. Run python3 -B tests/rtsp_auth.py /absolute/path/to/bmpeg."""
import base64
from contextlib import ExitStack
from pathlib import Path
import select
import socket
import sys
import tempfile

from rtmp import BM, FF, HOST, process
from rtsp import compare_copy, fixture, framed, reply, request, streams, udp_send, udp_setup
from rtsp_control_urls import controls
from rtsp_media_types import reference

ORACLE_ONLY = "--oracle-only" in sys.argv[2:]


def camera():
    server = socket.socket()
    server.bind((HOST, 0))
    server.listen()
    server.settimeout(6)
    return server


def basic_header(user, password):
    token = base64.b64encode(f"{user}:{password}".encode()).decode("ascii")
    return f"Basic {token}"


def unauthorized(sock, req, challenges):
    fields = "".join(f"{header}\r\n" for header in challenges)
    sock.sendall(f"RTSP/1.0 401 Unauthorized\r\nCSeq: {req['cseq']}\r\n{fields}Content-Length: 0\r\n\r\n".encode())


def serve(sock, wire_url, sdp, mux, *, transport="tcp", expected_auth=None,
          challenge_on="DESCRIBE", challenges=('WWW-Authenticate: Basic realm="cam"',),
          reject_auth=False, content_base=None, abort_before_setup=False, oracle=False):
    peers = {}
    seq = 0
    authed = False
    base = content_base or f"{wire_url}/base/"

    def next_req(method, target):
        nonlocal seq
        req = request(reader, method, target)
        seq += 1
        assert req["cseq"] == str(seq), (method, req)
        assert "@" not in target.split("/", 3)[2], target
        got = req.get("authorization")
        if authed:
            assert got == expected_auth, (method, got, expected_auth)
        else:
            assert got is None, (method, "unexpected preemptive auth", got)
        return req

    with ExitStack() as stack, sock.makefile("rb") as reader:
        req = next_req("OPTIONS", wire_url)
        if challenge_on == "OPTIONS":
            unauthorized(sock, req, challenges)
            if expected_auth is None:
                if oracle and reader.peek(1):
                    req = next_req("OPTIONS", wire_url)
                    unauthorized(sock, req, challenges)
                assert not reader.read(1), "unexpected retry after unauthenticated 401"
                return
            authed = True
            req = next_req("OPTIONS", wire_url)
            if reject_auth:
                unauthorized(sock, req, challenges)
                assert not reader.read(1), "client looped after second 401"
                return
        reply(sock, req, "Public: OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN\r\n")

        req = next_req("DESCRIBE", wire_url)
        assert req["accept"] == "application/sdp"
        if challenge_on == "DESCRIBE":
            unauthorized(sock, req, challenges)
            if expected_auth is None:
                if oracle and reader.peek(1):
                    req = next_req("DESCRIBE", wire_url)
                    unauthorized(sock, req, challenges)
                assert not reader.read(1), "unexpected retry on unsupported or missing credentials"
                return
            authed = True
            req = next_req("DESCRIBE", wire_url)
            assert req["accept"] == "application/sdp"
            if reject_auth:
                unauthorized(sock, req, challenges)
                assert not reader.read(1), "client looped after second 401"
                return
        reply(sock, req, f"Content-Type: application/sdp\r\nContent-Base: {base}\r\n", sdp)
        if abort_before_setup:
            assert not reader.read(1), "followed rejected control URL"
            return

        session = "Session: auth123;timeout=30\r\n"
        for i in range(2):
            req = next_req("SETUP", f"{base}track{i}")
            assert req.get("session") == ("auth123" if i else None)
            if transport == "udp":
                value = udp_setup(stack, req["transport"], peers, i)
            else:
                assert "RTP/AVP/TCP" in req["transport"] and "interleaved=" in req["transport"]
                value = f"RTP/AVP/TCP;unicast;interleaved={4 + 2 * i}-{5 + 2 * i}"
            reply(sock, req, session + f"Transport: {value}\r\n")

        req = next_req("PLAY", base)
        assert req["session"] == "auth123"
        reply(sock, req, session)
        if peers:
            udp_send(peers, mux, "udp_end" if oracle else "udp_copy")
        else:
            sock.sendall(b"".join(framed(c, p) for stamp, c, p in mux if stamp < 1.4))
        if oracle:
            if not peers:
                sock.shutdown(socket.SHUT_WR)
        else:
            req = next_req("TEARDOWN", base)
            assert req["session"] == "auth123"
            reply(sock, req, session)


def exchange(server, out, userinfo, sdp, mux, *, transport="tcp", expected_auth=None,
             challenge_on="DESCRIBE", challenges=('WWW-Authenticate: Basic realm="cam"',),
             reject_auth=False, content_base=None, abort_before_setup=False,
             oracle=False, error=None, secret=None):
    port = server.getsockname()[1]
    wire_url = f"rtsp://{HOST}:{port}/movie"
    input_url = f"rtsp://{userinfo}{HOST}:{port}/movie"
    args = [*(FF if oracle else BM), "-rtsp_transport", transport, "-timeout", "3000000",
            "-i", input_url, "-t", "1", "-c", "copy", out]
    with process(args) as client:
        with server.accept()[0] as sock:
            sock.settimeout(6)
            serve(sock, wire_url, sdp, mux, transport=transport, expected_auth=expected_auth,
                  challenge_on=challenge_on, challenges=challenges, reject_auth=reject_auth,
                  content_base=content_base, abort_before_setup=abort_before_setup, oracle=oracle)
            _, err = client.communicate(timeout=8)
        expect_fail = bool(error or reject_auth or expected_auth is None)
        if expect_fail:
            assert (client.returncode != 0 if oracle else client.returncode == 1), (args, client.returncode, err)
        else:
            assert client.returncode == 0, (args, client.returncode, err)
        if error:
            assert error in err, (args, err)
        if secret and not oracle:
            assert secret not in err, (args, err)
            if expected_auth:
                assert expected_auth.split(" ", 1)[1].encode() not in err, (args, err)
    assert not select.select([server], [], [], 0)[0], "reconnected unexpectedly"
    expect_file = not (error or reject_auth or expected_auth is None)
    assert out.exists() == expect_file and not list(out.parent.glob("*.tmp.*"))


def checks(folder):
    src = fixture(folder)
    sdp, mux = streams(src)
    ref = folder / "ordered.mp4"
    reference(src, ref, [0, 1])
    clients = [True] if ORACLE_ONLY else [True, False]

    with camera() as server, camera() as other:
        port = server.getsockname()[1]
        auth = basic_header("alice", "secret")

        for transport in ("tcp", "udp"):
            for oracle in clients:
                label = "ffmpeg" if oracle else "bmpeg"
                out = folder / f"basic-{transport}-{label}.mp4"
                exchange(server, out, "alice:secret@", sdp, mux,
                         transport=transport, expected_auth=auth, oracle=oracle)
                compare_copy(out, ref)
                yield f"{label} Basic auth {transport.upper()} 401->retry copy"

        for oracle in clients:
            label = "ffmpeg" if oracle else "bmpeg"
            out = folder / f"options-auth-{label}.mp4"
            exchange(server, out, "alice:secret@", sdp, mux,
                     expected_auth=auth, challenge_on="OPTIONS",
                     challenges=('www-authenticate: bAsIc realm="cam"',), oracle=oracle)
            compare_copy(out, ref)
            yield f"{label} Basic auth challenge on OPTIONS (mixed case)"

        encoded_auth = basic_header("a:b@c", "p/ :ss")
        for oracle in clients:
            label = "ffmpeg" if oracle else "bmpeg"
            out = folder / f"pct-{label}.mp4"
            exchange(server, out, "a%3Ab%40c:p%2F%20%3Ass@", sdp, mux,
                     expected_auth=encoded_auth, oracle=oracle)
            compare_copy(out, ref)
            yield f"{label} percent-encoded credentials copy"

        wrong_secret = b"SUPERSECRET_PASS"
        wrong_auth = basic_header("alice", "SUPERSECRET_PASS")
        for oracle in clients:
            label = "ffmpeg" if oracle else "bmpeg"
            out = folder / f"wrong-{label}.mp4"
            exchange(server, out, "alice:SUPERSECRET_PASS@", sdp, mux,
                     expected_auth=wrong_auth, reject_auth=True, oracle=oracle,
                     error=None if oracle else b"401", secret=wrong_secret)
            yield f"{label} wrong password fails cleanly on second 401"

        for oracle in clients:
            label = "ffmpeg" if oracle else "bmpeg"
            out = folder / f"missing-{label}.mp4"
            exchange(server, out, "", sdp, mux, expected_auth=None, oracle=oracle,
                     error=None if oracle else b"authentication required")
            yield f"{label} missing credentials fails cleanly on 401"

        if ORACLE_ONLY:
            return

        # Multi-header Digest + Basic: bmpeg selects Basic and succeeds.
        out = folder / "multi-header.mp4"
        exchange(server, out, "alice:secret@", sdp, mux, expected_auth=auth,
                 challenges=('WWW-Authenticate: Digest realm="cam", nonce="abc"',
                             'WWW-Authenticate: Basic realm="cam"'))
        compare_copy(out, ref)
        yield "bmpeg selects Basic when Digest and Basic headers are both present"

        # Digest-only 401: fails cleanly without sending Authorization: Basic or leaking secret.
        out = folder / "digest-only.mp4"
        exchange(server, out, "alice:SUPERSECRET_PASS@", sdp, mux, expected_auth=None,
                 challenges=('WWW-Authenticate: Digest realm="cam", nonce="abc"',),
                 error=b"unsupported authentication scheme", secret=wrong_secret)
        yield "bmpeg Digest-only 401 fails without sending Basic credentials"

        # Foreign control URLs and control URLs with userinfo stay refused under Basic auth.
        foreign = f"rtsp://{HOST}:{other.getsockname()[1]}/Elsewhere/"
        alias = f"rtsp://localhost:{port}/Track"
        with_user = f"rtsp://evil:pass@{HOST}:{port}/Track"
        rejected = folder / "rejected.mp4"
        for name, base, session_ctrl, track_ctrl, reason in [
            ("foreign base", foreign, "*", "track0", b"different RTSP authority"),
            ("foreign track", f"rtsp://{HOST}:{port}/base/", "*", foreign + "t0", b"different RTSP authority"),
            ("host alias", f"rtsp://{HOST}:{port}/base/", "*", alias, b"different RTSP authority"),
            ("control userinfo", f"rtsp://{HOST}:{port}/base/", "*", with_user, b"authentication"),
        ]:
            body = controls(sdp, session_ctrl, track_ctrl, "track1")
            exchange(server, rejected, "alice:SUPERSECRET_PASS@", body, mux,
                     expected_auth=wrong_auth, content_base=base,
                     abort_before_setup=True, error=reason, secret=wrong_secret)
            assert not select.select([other], [], [], 0)[0], "connected to foreign host"
            yield f"bmpeg refuses {name} under Basic auth"

        # Malformed or control-char credentials are rejected before connecting.
        for bad_userinfo in ("@", "alice:SUPERSECRET%0d%0a@", "alice:SUPERSECRET%00@", "alice:SUPERSECRET%ZZ@"):
            url = f"rtsp://{bad_userinfo}{HOST}:{port}/movie"
            with process([*BM, "-rtsp_transport", "tcp", "-i", url, "-t", "1", "-c", "copy", rejected]) as client:
                _, err = client.communicate(timeout=4)
            assert client.returncode == 1 and b"SUPERSECRET" not in err, (bad_userinfo, err)
            assert not select.select([server], [], [], 0)[0], "connected with invalid credentials"
            assert not rejected.exists()
            yield f"bmpeg rejects malformed credentials {bad_userinfo!r} before connecting"


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        for count, name in enumerate(checks(Path(directory)), 1):
            print(name, flush=True)
        print(f"{count} cases passed")
