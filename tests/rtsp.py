"""RTSP input over loopback. Run python3 -B tests/rtsp.py /absolute/path/to/bmpeg."""
from pathlib import Path
import socket
import struct
import sys
import tempfile
import traceback

from rtmp import BM, FF, HOST, decode, process, run
from flv import packets, same_packets
from hls_fmp4 import units


def fixture(folder, hevc=False):
    video = (["-c:v", "libx265", "-x265-params", "pools=1:log-level=error:info=0", "-tag:v", "hvc1"]
             if hevc else ["-c:v", "libx264"])
    path = folder / "source.mp4"
    run([*FF, "-f", "lavfi", "-i", "testsrc2=size=160x96:rate=25:duration=2",
         "-f", "lavfi", "-i", "sine=frequency=334:sample_rate=48000:duration=2",
         *video, "-g", "25", "-bf", "0", "-c:a", "aac", path])
    return path


def capture(src, kind, pt):
    """Take RTP payloads and SDP from FFmpeg itself. Keep RTCP off the RTP port."""
    sdp = src.with_suffix(f".{kind}.sdp")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as ctrl:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
        sock.bind((HOST, 0))
        ctrl.bind((HOST, 0))
        dest = f"rtp://{HOST}:{sock.getsockname()[1]}?rtcpport={ctrl.getsockname()[1]}&pkt_size=900"
        run([*FF, "-i", src, "-map", f"0:{kind}", "-c", "copy", "-f", "rtp",
             "-payload_type", str(pt), "-sdp_file", sdp, dest])
        sock.settimeout(.1)
        data = []
        while True:
            try:
                data.append(sock.recv(65536))
            except socket.timeout:
                break
    assert data and all(p[1] & 127 == pt for p in data)
    assert all(int.from_bytes(b[2:4], "big") == (int.from_bytes(a[2:4], "big") + 1) % 65536
               for a, b in zip(data, data[1:]))
    text = sdp.read_text()
    return text[text.index("m="):].replace("\n", "\r\n"), data


def streams(src):
    video, pictures = capture(src, "v", 96)
    audio, samples = capture(src, "a", 97)
    body = ("v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=fixture\r\nt=0 0\r\na=control:*\r\n"
            + video + "a=control:track0\r\n" + audio + "a=control:track1\r\n")
    mux = []
    for channel, rate, data in [(4, 90000, pictures), (6, 48000, samples)]:
        zero = int.from_bytes(data[0][4:8], "big")
        for packet in data:
            stamp = (int.from_bytes(packet[4:8], "big") - zero) % 2**32
            mux.append((stamp / rate, channel, packet))
    return body.encode(), sorted(mux, key=lambda item: item[0])


def request(reader, method, url):
    line = reader.readline(4096)
    assert line == f"{method} {url} RTSP/1.0\r\n".encode(), (method, line)
    headers = {}
    for _ in range(24):
        line = reader.readline(4096)
        if line == b"\r\n":
            return headers
        name, value = line.decode().strip().split(":", 1)
        headers[name.lower()] = value.strip()
    raise AssertionError("too many request fields")


def reply(sock, req, fields="", body=b""):
    header = (f"RTSP/1.0 200 OK\r\nCSeq: {req['cseq']}\r\n{fields}"
              f"Content-Length: {len(body)}\r\n\r\n")
    sock.sendall(header[:7].encode())
    sock.sendall(header[7:].encode() + body)


def framed(channel, data):
    return struct.pack(">BBH", 36, channel, len(data)) + data


def serve(sock, url, body, mux, mode):
    with sock.makefile("rb") as reader:
        req = request(reader, "OPTIONS", url)
        if mode == "silent":
            assert not reader.read(1)
            return
        if mode == "cseq":
            sock.sendall(b"RTSP/1.0 200 OK\r\nCSeq: 987\r\n\r\n")
            return
        if mode == "unauthorized":
            sock.sendall(b"RTSP/1.0 401 Unauthorized\r\nCSeq: 1\r\n\r\n")
            return
        if mode == "oversized":
            sock.sendall(b"RTSP/1.0 200 OK\r\nCSeq: 1\r\nContent-Length: 99999999\r\n\r\n")
            return
        reply(sock, req, "Public: OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN, GET_PARAMETER\r\n")
        req = request(reader, "DESCRIBE", url)
        assert req["accept"] == "application/sdp"
        reply(sock, req, f"Content-Type: application/sdp\r\nContent-Base: {url}/base/\r\n", body)
        if mode == "bad_sdp":
            return
        session = "Session: test123;timeout=2\r\n"
        for i in range(2):
            req = request(reader, "SETUP", f"{url}/base/track{i}")
            assert "RTP/AVP/TCP" in req["transport"] and "interleaved=" in req["transport"]
            if i:
                assert req["session"] == "test123"
            pair = f"{4 + 2*i}-{5 + 2*i}"
            reply(sock, req, session + f"Transport: RTP/AVP/TCP;unicast;interleaved={pair}\r\n")
        req = request(reader, "PLAY", url + "/base/")
        assert req["session"] == "test123"
        reply(sock, req, session)
        if mode == "channel":
            sock.sendall(framed(14, mux[0][2]))
        elif mode == "sequence":
            video = [p for _, c, p in mux if c == 4]
            sock.sendall(framed(4, video[0]) + framed(4, video[2]))
        elif mode.startswith("fu_"):
            video = [p for _, c, p in mux if c == 4]
            i = next(i for i, p in enumerate(video) if (p[12] >> 1) & 63 == 49 and p[14] & 128)
            start, following = bytearray(video[i]), bytearray(video[i + 1])
            assert (following[12] >> 1) & 63 == 49 and not following[14] & 128
            if mode == "fu_missing":
                start[14] &= 127
            elif mode == "fu_both":
                start[14] |= 64
            elif mode == "fu_marker":
                start[1] |= 128
            elif mode == "fu_changed":
                following[14] ^= 1
            else:
                raise AssertionError(mode)
            wire = framed(4, start)
            if mode == "fu_changed":
                wire += framed(4, following)
            sock.sendall(wire)
        elif mode == "truncated":
            sock.sendall(framed(4, mux[0][2])[:-3])
            sock.shutdown(socket.SHUT_WR)
        else:
            if mode == "keep":
                req = request(reader, "GET_PARAMETER", url + "/base/")
                assert req["session"] == "test123"
                reply(sock, req, session)
            wire = b"".join(framed(c, p) for t, c, p in mux if mode == "end" or t < 1.4)
            if mode == "end":
                wire += b"".join(framed(c + 1, b"\x81\xcb\0\1" + p[8:12])
                                 for c in [4, 6] for p in [next(p for _, n, p in mux if n == c)])
            sock.sendall(wire[:3])
            sock.sendall(wire[3:])
        req = request(reader, "TEARDOWN", url + "/base/")
        assert req["session"] == "test123"
        if mode not in ("sequence", "truncated", "channel") and not mode.startswith("fu_"):
            reply(sock, req, session)


def exchange(folder, sdp, mux, mode, error="", ext="mp4"):
    out = folder / f"{mode}.{ext}"
    with socket.socket() as server:
        server.bind((HOST, 0))
        server.listen()
        server.settimeout(6)
        url = f"rtsp://{HOST}:{server.getsockname()[1]}/movie"
        limit = [] if mode == "end" else ["-t", "1"]
        args = [*BM, "-rtsp_transport", "tcp", "-timeout", "3000000", "-i", url, *limit, "-c", "copy", out]
        with process(args) as p:
            try:
                with server.accept()[0] as sock:
                    sock.settimeout(6)
                    serve(sock, url, sdp, mux, mode)
            except Exception:
                if p.poll() is not None:
                    print(p.communicate(timeout=2)[1], file=sys.stderr)
                raise
            _, err = p.communicate(timeout=8)
            assert p.returncode == int(bool(error)) and error.encode() in err, (p.returncode, err)
    if error:
        assert not out.exists()
    assert not list(folder.glob("*.tmp.*"))
    return out


def compare_copy(got, ref, codec="h264"):
    for kind in ["v", "a"]:
        actual, expected = packets(got, kind), packets(ref, kind)
        assert expected and actual, kind
        if kind == "v" and got.suffix == ".ts":
            # Annex B can change start-code length, AUD and parameter set placement.
            # Compare times and key flags, then picture bytes and parameter sets separately.
            same_packets(actual, expected, kind, tolerance=.01, data=False)
            pictures, settings = units(ref, codec)
            assert len(pictures) == len(expected) and settings
            assert units(got, codec) == [pictures, settings], codec
        else:
            same_packets(actual, expected, kind, tolerance=.01)
        assert decode(got, kind == "v") == decode(ref, kind == "v"), kind


def copies(folder, codec):
    folder.mkdir()
    src = fixture(folder, codec == "hevc")
    sdp, mux = streams(src)
    reference = folder / "reference.mp4"
    # RTP has no MP4 edit list. Count the AAC priming packet at time zero.
    run([*FF, "-ignore_editlist", "1", "-i", src, "-t", "1", "-c", "copy", reference])
    for ext in ["mp4", "mkv", "ts"]:
        def check(ext=ext):
            ref = reference.with_suffix("." + ext)
            if ext != "mp4":
                run([*FF, "-i", reference, "-c", "copy", ref])
            compare_copy(exchange(folder, sdp, mux, "bounded", ext=ext), ref, codec)
        yield f"{codec} + AAC to {ext}", check

    if codec == "hevc":
        for mode, reason in [("fu_missing", "FU order"), ("fu_both", "FU order"),
                             ("fu_marker", "unfinished"), ("fu_changed", "FU header")]:
            yield mode, lambda mode=mode, reason=reason: exchange(folder, sdp, mux, mode, reason)
        return

    yield "keep", lambda: compare_copy(exchange(folder, sdp, mux, "keep"), reference)

    def complete():
        got = exchange(folder, sdp, mux, "end")
        same_packets(packets(got), packets(src), "H.264")
        assert decode(got, True) == decode(src, True)
        # The RTP muxer may keep its last partially filled audio packet.
        sent = sum(int.from_bytes(p[12:14], "big") // 16 for _, n, p in mux if n == 6)
        all_audio = packets(src, "a")
        expected = [(dts - all_audio[0][0], pts - all_audio[0][1], *rest)
                    for dts, pts, *rest in all_audio[:sent]]
        same_packets(packets(got, "a"), expected, "AAC")
    yield "end", complete

    for mode, reason in [("channel", "unknown interleaved"), ("cseq", "CSeq"), ("unauthorized", "401"),
                         ("sequence", "sequence"), ("silent", "timed out"), ("oversized", "too long"),
                         ("bad_sdp", "SDP"), ("truncated", "truncated")]:
        body = sdp.replace(b"H264", b"VP90") if mode == "bad_sdp" else sdp
        yield mode, lambda body=body, mode=mode, reason=reason: exchange(folder, body, mux, mode, reason)


def checks(folder):
    for codec in ["h264", "hevc"]:
        yield from copies(folder / codec, codec)


if __name__ == "__main__":
    count = failed = 0
    with tempfile.TemporaryDirectory() as directory:
        for name, test in checks(Path(directory)):
            print(name, flush=True)
            try:
                test()
                count += 1
            except Exception:
                traceback.print_exc()
                failed += 1
    if failed:
        sys.exit(f"{count} cases passed, {failed} failed")
    print(f"{count} cases passed")
