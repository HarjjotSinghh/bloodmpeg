"""RTSP input over loopback. Run python3 -B tests/rtsp.py /absolute/path/to/bmpeg."""
from contextlib import ExitStack
from pathlib import Path
import json
import re
import socket
import struct
import sys
import tempfile
import traceback

from rtmp import BM, FF, HOST, decode, process, run
from flv import packets, same_packets
from hls_fmp4 import units


def fixture(folder, hevc=False, *, bframes=0, flat=False):
    if hevc:
        params = "pools=1:log-level=error:info=0"
        if bframes:
            params += ":frame-threads=1:b-adapt=0"
        if flat:
            params += ":b-pyramid=0"
        video = ["-c:v", "libx265", "-x265-params", params, "-tag:v", "hvc1"]
    else:
        video = ["-c:v", "libx264"]
        if bframes:
            video += ["-threads", "1", "-x264-params", "b-adapt=0"]
    path = folder / "source.mp4"
    run([*FF, "-f", "lavfi", "-i", "testsrc2=size=160x96:rate=25:duration=2",
         "-f", "lavfi", "-i", "sine=frequency=334:sample_rate=48000:duration=2",
         *video, "-g", "50" if bframes else "25", "-bf", str(bframes), "-c:a", "aac", path])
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
        # Merge tracks without reordering either RTP sequence. A reference
        # picture is transmitted before the B pictures it predicts.
        sent = 0
        for packet in data:
            stamp = (int.from_bytes(packet[4:8], "big") - zero) % 2**32
            sent = max(sent, stamp)
            mux.append((sent / rate, channel, packet))
    return body.encode(), sorted(mux, key=lambda item: item[0])


def camera_offers(sdp, codec):
    """Surround each real FFmpeg payload with unsupported and lower-priority offers."""
    header, video, audio = sdp.split(b"\r\nm=")
    other = b"H265" if codec == "h264" else b"H264"
    sections = [header + b"\r\n"]
    for section, pt, unsupported, fallback in [
        (video, b"96", b"VP9/90000", other + b"/90000"),
        (audio, b"97", b"opus/48000/2", b"MPEG4-GENERIC/44100/2"),
    ]:
        media, *lines = section.splitlines()
        assert media.endswith(b"RTP/AVP " + pt)
        mapping, = [line for line in lines if line.startswith(b"a=rtpmap:" + pt + b" ")]
        fmtp, = [line for line in lines if line.startswith(b"a=fmtp:" + pt + b" ")]
        attrs = [line for line in lines if line not in (mapping, fmtp)]
        # The fallback mapping appears first, and the primary fmtp before
        # its rtpmap. The same numbers have different meanings in each track.
        prefix = b"112 114 " if pt == b"97" else b"112 "
        offers = [b"m=" + media[:-len(pt)] + prefix + pt + b" 113",
                  b"a=rtpmap:113 " + fallback, fmtp, b"a=rtpmap:112 " + unsupported, mapping]
        if pt == b"97":
            # Offer 960-sample AAC before the real 1024-sample payload.
            offers.append(b"a=rtpmap:114 MPEG4-GENERIC/48000/2")
            offers.append(b"a=fmtp:114 mode=AAC-hbr; config=1194; SizeLength=13; IndexLength=3; IndexDeltaLength=3")
            offers.append(b"a=fmtp:113 mode=AAC-hbr; config=1210; SizeLength=13; IndexLength=3; IndexDeltaLength=3")
        offers.append(b"a=fmtp:112 profile-id=0" if pt == b"96" else b"a=fmtp:112 useinbandfec=1")
        sections.append(b"\r\n".join(offers + attrs) + b"\r\n")
    return b"".join(sections)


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


def datagrams(stack):
    """Reserve an even/odd server pair without releasing either port."""
    for _ in range(32):
        with ExitStack() as attempt:
            pair = [attempt.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM)) for _ in range(2)]
            for peer in pair:
                peer.settimeout(2)
            pair[0].bind((HOST, 0))
            port = pair[0].getsockname()[1]
            try:
                pair[1].bind((HOST, port ^ 1))
            except OSError:
                continue
            stack.enter_context(attempt.pop_all())
            return sorted(pair, key=lambda peer: peer.getsockname()[1])
    raise AssertionError("no adjacent UDP ports")


def udp_setup(stack, transport, peers, i):
    match = re.fullmatch(r"RTP/AVP(?:/UDP)?;unicast;client_port=(\d+)-(\d+)", transport)
    assert match, transport
    client, ctrl = map(int, match.groups())
    assert 0 < client < 65535 and client % 2 == 0 and ctrl == client + 1
    assert all(client != port for _, port in peers.values())
    pair = datagrams(stack)
    server = pair[0].getsockname()[1]
    for j, peer in enumerate(pair):
        peers[4 + 2*i + j] = peer, client + j
    profile = "RTP/AVP" if i == 0 else "RTP/AVP/UDP"
    return f"{profile};unicast;client_port={client}-{ctrl};server_port={server}-{server + 1}"


def disorder(mux, mode):
    """Perturb both RTP sequences independently, preserving the interleave."""
    wire = list(mux)
    replay = {}
    for channel in (4, 6):
        slots = [i for i, (stamp, c, _) in enumerate(wire) if c == channel and stamp < 1.4]
        assert len(slots) >= 8
        if mode == "udp_wrap":
            for seq, i in enumerate(slots, 65531):
                stamp, c, p = wire[i]
                wire[i] = stamp, c, p[:2] + struct.pack(">H", seq % 65536) + p[4:]
        if mode in ("udp_swap", "udp_wrap"):
            # Reverse the first pair and another pair crossing 65535 -> 0.
            for a, b in [(0, 1), (4, 5)]:
                i, j = slots[a], slots[b]
                wire[i], wire[j] = wire[j], wire[i]
        if mode in ("udp_duplicate", "udp_wrap"):
            # Duplicates before delivery and after the decoder advanced.
            replay[slots[0]] = wire[slots[0]]
            replay[slots[4]] = wire[slots[4]]
            replay[slots[7]] = wire[slots[1]]
    for i, item in enumerate(wire):
        yield item
        if i in replay:
            yield replay[i]


def fragment_aac(mux):
    """Split each AU in FFmpeg's first audio packet, then resume grouped AAC."""
    wire = []
    seq = 65534  # Cross the RTP sequence wrap inside the first AU.
    for stamp, channel, packet in mux:
        if channel != 6:
            wire.append((stamp, channel, packet))
            continue
        assert packet[:2] == bytes([128, 128 | 97])
        if seq != 65534:
            wire.append((stamp, channel, packet[:2] + struct.pack(">H", seq % 65536) + packet[4:]))
            seq += 1
            continue
        base, = struct.unpack_from(">I", packet, 4)
        bits, = struct.unpack_from(">H", packet, 12)
        assert bits and bits % 16 == 0
        pos = 14 + bits // 8
        for i in range(bits // 16):
            head, = struct.unpack_from(">H", packet, 14 + 2*i)
            size = head >> 3
            assert head & 7 == 0 and size >= 3 and pos + size <= len(packet)
            au = packet[pos:pos + size]
            pos += size
            ticks = (base + 1024*i) % 2**32
            for j in range(3):
                data = au[j*size//3:(j+1)*size//3]
                pt = 97 | (128 if j == 2 else 0)
                header = struct.pack(">BBHI", 128, pt, seq % 65536, ticks) + packet[8:12]
                wire.append((stamp + i*1024/48000, 6, header + struct.pack(">HH", 16, head) + data))
                seq += 1
        assert pos == len(packet)
    assert seq > 65536
    return sorted(wire, key=lambda item: item[0])


def broken_aac(wire):
    first, middle, last = [p for _, c, p in wire if c == 6][:3]
    size = int.from_bytes(first[14:16], "big") >> 3

    def declare(n):
        return first[:14] + struct.pack(">H", n << 3) + first[16:]

    # The changed total still fits the final packet, which used to mask the error.
    changed = size + 1 if size < 8191 else size - 1
    yield "changed", [declare(changed), middle, last], "changed AAC fragment size"
    yield "full", [declare(len(first) - 16)], "AAC fragment missing marker"
    yield "short", [first, middle[:1] + last[1:2] + middle[2:]], "unfinished AAC fragment"
    yield "incomplete", [first, middle], "truncated RTP frame"


def udp_send(peers, mux, mode):
    def send(channel, packet):
        peer, port = peers[channel]
        peer.sendto(packet, (HOST, port))

    if mode == "udp_absent":
        return
    if mode in ("udp_gap", "udp_audio_gap", "udp_gap_bye", "udp_conflict"):
        channel = 6 if mode == "udp_audio_gap" else 4
        data = [p for _, c, p in mux if c == channel]
        first = data[0]
        send(channel, first)
        if mode == "udp_conflict":
            send(channel, first[:-1] + bytes([first[-1] ^ 1]))
        else:
            send(channel, data[2])
        if mode == "udp_gap_bye":
            send(channel + 1, b"\x81\xcb\0\1" + first[8:12])
        return
    if mode in ("udp_swap", "udp_duplicate", "udp_wrap"):
        mux = disorder(mux, mode)
    # A datagram from the wrong source port must never reach the RTP parser.
    peers[5][0].sendto(b"wrong sender", (HOST, peers[4][1]))
    for stamp, channel, packet in mux:
        if mode == "udp_no_audio" and channel == 6:
            continue
        if mode == "udp_end" or stamp < 1.4:
            send(channel, packet)
    if mode == "udp_end":
        for c in (4, 6):
            first = next(p for _, channel, p in mux if channel == c)
            send(c + 1, b"\x81\xcb\0\1" + first[8:12])


def serve(sock, url, body, mux, mode):
    peers = {}
    with ExitStack() as stack, sock.makefile("rb") as reader:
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
        if mode == "bad_sdp" or mode.startswith("bad_offer_"):
            return
        session = "Session: test123;timeout=2\r\n"
        for i in range(2):
            req = request(reader, "SETUP", f"{url}/base/track{i}")
            if i:
                assert req["session"] == "test123"
            if mode.startswith("udp_"):
                transport = udp_setup(stack, req["transport"], peers, i)
            else:
                assert "RTP/AVP/TCP" in req["transport"] and "interleaved=" in req["transport"]
                transport = f"RTP/AVP/TCP;unicast;interleaved={4 + 2*i}-{5 + 2*i}"
            reply(sock, req, session + f"Transport: {transport}\r\n")
        req = request(reader, "PLAY", url + "/base/")
        assert req["session"] == "test123"
        reply(sock, req, session)
        if mode in ("keep", "udp_keep"):
            req = request(reader, "GET_PARAMETER", url + "/base/")
            assert req["session"] == "test123"
            reply(sock, req, session)
        if peers:
            udp_send(peers, mux, mode)
        elif mode == "channel":
            sock.sendall(framed(14, mux[0][2]))
        elif mode == "sequence":
            video = [p for _, c, p in mux if c == 4]
            sock.sendall(framed(4, video[0]) + framed(4, video[2]))
        elif mode == "missing_depth":
            # This stream advertises zero reorder depth. Put the third
            # picture between the first two on the presentation clock.
            wire = bytearray()
            for stamp, channel, packet in mux:
                if channel != 4:
                    continue
                if stamp > .08:
                    break
                if stamp == 0:
                    first = int.from_bytes(packet[4:8], "big")
                if stamp == .08:
                    packet = packet[:4] + struct.pack(">I", (first + 1800) % 2**32) + packet[8:]
                wire.extend(framed(4, packet))
            sock.sendall(wire)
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
            wire = b"".join(framed(c, p) for t, c, p in mux if mode == "end" or t < 1.4)
            if mode == "end":
                wire += b"".join(framed(c + 1, b"\x81\xcb\0\1" + p[8:12])
                                 for c in [4, 6] for p in [next(p for _, n, p in mux if n == c)])
            sock.sendall(wire[:3])
            sock.sendall(wire[3:])
        req = request(reader, "TEARDOWN", url + "/base/")
        assert req["session"] == "test123"
        errors = ("sequence", "truncated", "channel", "udp_gap", "udp_absent", "udp_no_audio",
                  "udp_audio_gap", "udp_gap_bye", "udp_conflict", "missing_depth")
        if "bad_aac_" in mode:
            return
        if mode not in errors and not mode.startswith("fu_"):
            reply(sock, req, session)


def exchange(folder, sdp, mux, mode, error="", ext="mp4", duration="1"):
    out = folder / f"{mode}.{ext}"
    with socket.socket() as server:
        server.bind((HOST, 0))
        server.listen()
        server.settimeout(6)
        url = f"rtsp://{HOST}:{server.getsockname()[1]}/movie"
        limit = [] if mode in ("end", "udp_end") else ["-t", duration]
        transport = "udp" if mode.startswith("udp_") else "tcp"
        timeout = "500000" if mode in ("udp_absent", "udp_no_audio") else "3000000"
        args = [*BM, "-rtsp_transport", transport, "-timeout", timeout, "-i", url, *limit, "-c", "copy", out]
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


def compare_copy(got, ref, codec="h264", tolerance=.01):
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
            same_packets(actual, expected, kind, tolerance=tolerance)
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

        def check_udp(ext=ext):
            ref = reference.with_suffix("." + ext)
            compare_copy(exchange(folder, sdp, mux, "udp_copy", ext=ext), ref, codec)
        yield f"UDP {codec} + AAC to {ext}", check_udp

    multi = camera_offers(sdp, codec)
    for mode, ordered in [("offers", "bounded.mp4"), ("udp_offers", "udp_copy.mp4")]:
        def offered(mode=mode, ordered=ordered):
            got = exchange(folder, multi, mux, mode)
            compare_copy(got, reference, codec)
            compare_copy(got, folder / ordered, codec, tolerance=0)
        yield f"{mode} {codec} + AAC", offered

    if codec == "h264":
        for name, old, new, reason in [
            ("duplicate", b"112 96 113", b"112 96 96", "duplicate SDP payload"),
            ("conflict", b"a=rtpmap:112 VP9/90000", b"a=rtpmap:96 H265/90000", "duplicate SDP rtpmap"),
            ("fmtp", b"a=fmtp:112 useinbandfec=1", b"a=fmtp:97 config=1210", "duplicate SDP fmtp"),
            ("missing", b"a=rtpmap:96 H264/90000\r\n", b"", "missing SDP rtpmap"),
            ("unoffered", b"a=fmtp:112 profile-id=0", b"a=fmtp:110 profile-id=0", "unoffered SDP payload"),
        ]:
            assert multi.count(old) == 1
            body = multi.replace(old, new)
            mode = "bad_offer_" + name
            yield mode, lambda body=body, mode=mode, reason=reason: exchange(folder, body, mux, mode, reason)

    for mode in ("udp_swap", "udp_duplicate", "udp_wrap"):
        def reordered(mode=mode):
            got = exchange(folder, sdp, mux, mode)
            # The ordered UDP copy above must match FFmpeg. Require identical
            # packet hashes, DTS/PTS and decoded pictures and samples here.
            compare_copy(got, folder / "udp_copy.mp4", codec, tolerance=0)
        yield f"{mode} {codec} + AAC", reordered
    yield f"UDP {codec} gap at BYE", lambda: exchange(folder, sdp, mux, "udp_gap_bye", "sequence gap")

    if codec == "hevc":
        yield "HEVC missing reorder depth", lambda: exchange(folder, sdp, mux, "missing_depth", "VPS reorder depth")
        for mode, reason in [("fu_missing", "FU order"), ("fu_both", "FU order"),
                             ("fu_marker", "unfinished"), ("fu_changed", "FU header")]:
            yield mode, lambda mode=mode, reason=reason: exchange(folder, sdp, mux, mode, reason)
        return

    fragmented = fragment_aac(mux)
    def reordered_fragments():
        # Send the marker (sequence 0) twice before the middle fragment
        # (65535). The receiver must order and deduplicate before assembly.
        wire = list(fragmented)
        a, b, c = [i for i, (_, channel, _) in enumerate(wire) if channel == 6][:3]
        assert [int.from_bytes(wire[i][2][2:4], "big") for i in (a, b, c)] == [65534, 65535, 0]
        wire[b], wire[c] = wire[c], wire[b]
        wire.insert(b, wire[b])
        got = exchange(folder, sdp, wire, "udp_aac_fragments_reordered")
        compare_copy(got, folder / "udp_copy.mp4", codec, tolerance=0)
    yield "UDP wrapped AAC fragments with repeated marker", reordered_fragments

    for prefix, ordered in [("", "bounded.mp4"), ("udp_", "udp_copy.mp4")]:
        def check_fragments(prefix=prefix, ordered=ordered):
            got = exchange(folder, sdp, fragmented, prefix + "aac_fragments")
            compare_copy(got, folder / ordered, codec, tolerance=0)
        yield prefix + "aac_fragments", check_fragments

        for name, parts, reason in broken_aac(fragmented):
            mode = prefix + "bad_aac_" + name
            wire = [(0, 6, part) for part in parts]
            if name == "incomplete":
                # Finish both tracks with a complete picture and an open audio AU.
                video = [item for item in mux if item[0] == 0 and item[1] == 4]
                wire = video + wire
                for c, packet in [(5, video[0][2]), (7, parts[0])]:
                    wire.append((0, c, b"\x81\xcb\0\1" + packet[8:12]))
            yield mode, lambda wire=wire, mode=mode, reason=reason: exchange(folder, sdp, wire, mode, reason)

    yield "keep", lambda: compare_copy(exchange(folder, sdp, mux, "keep"), reference)

    def complete(mode):
        got = exchange(folder, sdp, mux, mode)
        same_packets(packets(got), packets(src), "H.264")
        assert decode(got, True) == decode(src, True)
        # The RTP muxer may keep its last partially filled audio packet.
        sent = sum(int.from_bytes(p[12:14], "big") // 16 for _, n, p in mux if n == 6)
        all_audio = packets(src, "a")
        expected = [(dts - all_audio[0][0], pts - all_audio[0][1], *rest)
                    for dts, pts, *rest in all_audio[:sent]]
        same_packets(packets(got, "a"), expected, "AAC")
    yield "end", lambda: complete("end")
    yield "UDP keep-alive", lambda: compare_copy(exchange(folder, sdp, mux, "udp_keep"), reference)
    yield "UDP missing audio", lambda: exchange(folder, sdp, mux, "udp_no_audio", "media timed out")
    yield "UDP RTCP BYE", lambda: complete("udp_end")
    yield "UDP sequence gap", lambda: exchange(folder, sdp, mux, "udp_gap", "sequence gap")
    yield "UDP AAC gap", lambda: exchange(folder, sdp, mux, "udp_audio_gap", "sequence gap")
    yield "UDP conflicting duplicate", lambda: exchange(folder, sdp, mux, "udp_conflict", "conflicting RTP duplicate")
    yield "UDP silence", lambda: exchange(folder, sdp, mux, "udp_absent", "media timed out")

    for mode, reason in [("channel", "unknown interleaved"), ("cseq", "CSeq"), ("unauthorized", "401"),
                         ("sequence", "sequence"), ("silent", "timed out"), ("oversized", "too long"),
                         ("bad_sdp", "SDP"), ("truncated", "truncated"), ("missing_depth", "SPS reorder depth")]:
        body = sdp.replace(b"H264", b"VP90") if mode == "bad_sdp" else sdp
        yield mode, lambda body=body, mode=mode, reason=reason: exchange(folder, body, mux, mode, reason)


def presentation(path):
    data = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_frames",
                "-show_entries", "frame=pts_time,pict_type", "-of", "json", path])
    return [(frame["pts_time"], frame["pict_type"]) for frame in json.loads(data)["frames"]]


def b_copies(folder, codec, count, *, flat=False):
    folder.mkdir()
    src = fixture(folder, hevc=codec == "hevc", bframes=count, flat=flat)
    sdp, mux = streams(src)
    video_src = src
    label = f"{codec} with -bf {count}"
    if flat:
        label += " without B-pyramid"
    elif codec == "hevc" and count == 1:
        # x265 can write two frames of decode delay to MP4 even though the
        # VPS signals one. RTP carries no DTS. Let FFmpeg derive it from
        # the same pictures and PTS via a video-only Matroska stream.
        video_src = folder / "presentation.mkv"
        run([*FF, "-i", src, "-map", "0:v", "-c", "copy", video_src])
        original, remux = packets(src), packets(video_src)
        assert remux[0][0] is None
        assert [p[1:] for p in remux] == [p[1:] for p in original]
        label += " with FFmpeg-derived DTS"
    # The fixture starts both RTP clocks at zero. Keep video edits (including
    # negative DTS) but include the AAC priming packet as the first sound.
    # At 0.9s with three B pictures the next reference crosses the
    # boundary before two pictures that still belong inside the cut.
    duration = "0.9" if count == 3 else "1"
    for ext in ["mp4", "mkv"]:
        ref = folder / f"reference.{ext}"
        run([*FF, "-i", video_src, "-ignore_editlist", "1", "-i", src,
             "-map", "0:v", "-map", "1:a", "-t", duration, "-c", "copy", ref])
        video = packets(ref)
        assert any(a[1] > b[1] for a, b in zip(video, video[1:])), video[:4]
        assert video[0][1] == packets(ref, "a")[0][1] == 0
        # FFmpeg copies by decode time. Some reference pictures in this
        # prefix are presented beyond the requested boundary.
        assert max(p[1] for p in video) >= float(duration) * 1000
        shown = presentation(ref)
        assert len(shown) == len(video) and any(kind == "B" for _, kind in shown)
        for transport, mode in [("TCP", "bframes"), ("UDP", "udp_bframes")]:
            def check(mode=mode, ext=ext, ref=ref, shown=shown):
                got = exchange(folder, sdp, mux, mode, ext=ext, duration=duration)
                # ffprobe expresses both containers' clocks in seconds. Require
                # identical DTS and PTS, including absent leading MKV DTS.
                compare_copy(got, ref, codec, tolerance=0)
                assert presentation(got) == shown, ext
            yield f"{transport} {label} + AAC to {ext}", check


def checks(folder):
    for codec in ["h264", "hevc"]:
        yield from copies(folder / codec, codec)
        for count in (1, 2, 3):
            yield from b_copies(folder / f"{codec}-b{count}", codec, count)
    yield from b_copies(folder / "hevc-flat", "hevc", 1, flat=True)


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
