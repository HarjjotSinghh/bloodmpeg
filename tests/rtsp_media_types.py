"""Run python3 -B tests/rtsp_media_types.py /absolute/path/to/bmpeg."""
from contextlib import ExitStack
from pathlib import Path
import select
import socket
import tempfile

from rtsp import camera_offers, fixture, framed, reply, request, streams, udp_setup
from rtmp import BM, FF, HOST, decode, process, run
from flv import packets, same_packets


def offer(sdp, allowed):
    """Keep FFmpeg's real payloads and offer an unsupported excluded track."""
    session, video, audio = camera_offers(sdp, "h264").split(b"\r\nm=")
    if allowed == "audio":
        video = b"video 0 RTP/AVP 96\r\na=rtpmap:96 VP9/90000\r\na=control:track0"
    if allowed == "video":
        audio = b"audio 0 RTP/AVP 8\r\na=rtpmap:8 PCMA/8000\r\na=control:track1\r\n"
    return b"\r\nm=".join((session, video, audio))


def describe(sock, reader, url, body):
    req = request(reader, "OPTIONS", url)
    reply(sock, req, "Public: OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN\r\n")
    req = request(reader, "DESCRIBE", url)
    assert req["accept"] == "application/sdp"
    reply(sock, req, f"Content-Type: application/sdp\r\nContent-Base: {url}/base/\r\n", body)


def serve(sock, url, body, mux, transport, tracks):
    with ExitStack() as stack, sock.makefile("rb") as reader:
        describe(sock, reader, url, body)
        if not tracks:
            assert not reader.read(1), "unexpected SETUP after invalid SDP"
            return
        session = "Session: selected;timeout=30\r\n"
        peers = {}
        for slot, i in enumerate(tracks):
            # Audio alone still uses track1 but requests the first channel pair.
            req = request(reader, "SETUP", f"{url}/base/track{i}")
            assert req.get("session") == ("selected" if slot else None)
            if transport == "udp":
                value = udp_setup(stack, req["transport"], peers, i)
            else:
                assert req["transport"] == f"RTP/AVP/TCP;unicast;interleaved={slot*2}-{slot*2+1}"
                value = f"RTP/AVP/TCP;unicast;interleaved={4+2*i}-{5+2*i}"
            reply(sock, req, session + f"Transport: {value}\r\n")
        # Any SETUP of an excluded track fails this exact request check.
        req = request(reader, "PLAY", url + "/base/")
        assert req["session"] == "selected"
        reply(sock, req, session)
        wire = bytearray()
        for stamp, channel, data in mux:
            if stamp >= 1.4 or (channel - 4) // 2 not in tracks:
                continue
            if transport == "udp":
                peer, port = peers[channel]
                peer.sendto(data, (HOST, port))
            else:
                wire.extend(framed(channel, data))
        if wire:
            sock.sendall(wire)
        req = request(reader, "TEARDOWN", url + "/base/")
        assert req["session"] == "selected"
        reply(sock, req, session)


def exchange(out, body, mux, transport, allowed, tracks, error=b""):
    with socket.socket() as server:
        server.bind((HOST, 0))
        server.listen()
        server.settimeout(6)
        url = f"rtsp://{HOST}:{server.getsockname()[1]}/movie"
        args = [*BM, "-rtsp_transport", transport, "-allowed_media_types", allowed,
                "-timeout", "3000000", "-i", url, "-t", "1", "-c", "copy", out]
        with process(args) as client:
            with server.accept()[0] as sock:
                sock.settimeout(6)
                serve(sock, url, body, mux, transport, tracks)
            _, err = client.communicate(timeout=8)
            assert client.returncode == int(bool(error)) and error in err, (args, client.returncode, err)
    assert out.exists() == (not error)
    assert not list(out.parent.glob("*.tmp.*"))


def invalid(out, before, after, error):
    with socket.socket() as server:
        server.bind((HOST, 0))
        server.listen()
        url = f"rtsp://{HOST}:{server.getsockname()[1]}/movie"
        with process([*BM, *before, "-i", url, *after, "-c", "copy", out]) as client:
            _, err = client.communicate(timeout=4)
            assert client.returncode == 1 and error in err, (before, after, err)
        assert not select.select([server], [], [], 0)[0], "connected before validating options"
        assert not out.exists()


def reference(src, out, tracks):
    maps = [arg for i in tracks for arg in ("-map", f"0:{i}")]
    # RTP starts AAC at zero, including the MP4 priming packet.
    run([*FF, "-ignore_editlist", "1", "-i", src, *maps, "-t", "1", "-c", "copy", out])


def compare(out, ref, tracks):
    types = run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type",
                 "-of", "default=nw=1:nk=1", out]).splitlines()
    assert types == [(b"video", b"audio")[i] for i in tracks], types
    for i in tracks:
        kind = ("v", "a")[i]
        expected = packets(ref, kind)
        assert expected
        same_packets(packets(out, kind), expected, kind)
        raw = decode(ref, i == 0)
        assert raw and decode(out, i == 0) == raw


def checks(folder):
    src = fixture(folder)
    sdp, mux = streams(src)
    for allowed, tracks in [("video", [0]), ("audio", [1]), ("audio+video", [0, 1]), ("video+audio", [0, 1])]:
        body = offer(sdp, allowed)
        ref = folder / f"ref-{allowed}.mp4"
        reference(src, ref, tracks)
        for transport in ("tcp", "udp"):
            out = folder / f"{transport}-{allowed}.mp4"
            exchange(out, body, mux, transport, allowed, tracks)
            compare(out, ref, tracks)
            yield f"{transport} {allowed}"

    out = folder / "rejected.mp4"
    only_video = sdp.split(b"m=audio", 1)[0]
    exchange(out, only_video, mux, "tcp", "audio", [], b"no selected SDP media")
    yield "no selected track"
    other = sdp.replace(b"a=control:track1", b"a=control:rtsp://127.0.0.1:1/other")
    exchange(out, other, mux, "udp", "audio", [], b"different RTSP authority")
    yield "foreign selected control"

    key = "-allowed_media_types"
    for value in ("", "data", "video+", "video+video", "audio,video"):
        invalid(out, [key, value], [], b"expected -allowed_media_types")
        yield f"invalid {value!r}"
    invalid(out, [key, "audio", key, "video"], [], b"repeated -allowed_media_types")
    yield "duplicate option"
    invalid(out, [], [key, "video"], b"place -allowed_media_types before -i")
    yield "misplaced option"


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        for count, name in enumerate(checks(Path(directory)), 1):
            print(name, flush=True)
        print(f"{count} cases passed")
