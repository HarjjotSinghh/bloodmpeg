"""Run python3 -B tests/rtsp_max_delay.py /absolute/path/to/bmpeg."""
from contextlib import ExitStack
from pathlib import Path
import tempfile

from rtmp import FF, HOST, process
from rtsp import disorder, fixture, streams
from rtsp_media_types import compare, invalid, reference
from rtsp_prefer_tcp import BOTH, PREFER, exchange, listener
from rtsp_reorder_size import FALLBACK, UDP, advance, negotiate

KEY = "-max_delay"
SIZE = "-reorder_queue_size"
DIRECT = ["-rtsp_transport", "udp"]
TCP = [(0, "tcp", 200), (1, "tcp", 200)]


def probe(out, body, mux, delay):
    """Compare a complete AAC copy. FFmpeg may conceal irrecoverable loss."""
    with listener() as server:
        url = f"rtsp://{HOST}:{server.getsockname()[1]}/movie/"
        args = [*FF, "-analyzeduration", "100000", "-probesize", "4096",
                *DIRECT, KEY, str(delay), "-allowed_media_types", "audio",
                "-timeout", "3000000", "-i", url, "-t", "1", "-c", "copy", out]
        with process(args) as client, server.accept()[0] as sock, sock.makefile("rb") as reader, ExitStack() as stack:
            sock.settimeout(6)
            peers = negotiate(sock, reader, stack, url, body, "udp")
            peer, port = peers[6]
            for _, channel, packet in mux:
                if channel == 6:
                    peer.sendto(packet, (HOST, port))
            _, err = client.communicate(timeout=8)
            assert client.returncode == 0, (args, err)


def checks(folder):
    src = fixture(folder)
    sdp, mux = streams(src)
    ordered = folder / "ordered.mp4"
    audio = folder / "audio.mp4"
    reference(src, ordered, [0, 1])
    reference(src, audio, [1])
    swap = advance(mux, 6, 1)
    # Use in-order data at short delays. The exact microsecond boundaries
    # are tested with synthetic arrival times in the RTSP unit tests.
    for delay in (-1, 0, 1, 1001, 200000):
        out = folder / f"ffmpeg-{delay}.mp4"
        probe(out, sdp, swap if delay == 200000 else mux, delay)
        compare(out, audio, [1])
        yield f"FFmpeg UDP delay {delay}"

    duplicates = list(disorder(mux, "udp_duplicate"))
    for name, delay, options, attempts, wire in [
        ("default", -1, DIRECT, UDP, swap),
        ("zero", 0, DIRECT, UDP, duplicates),
        ("microsecond", 1, DIRECT, UDP, mux),
        ("fractional-ms", 1001, DIRECT, UDP, mux),
        ("maximum", 200000, DIRECT + [SIZE, "2"], UDP, swap),
        ("fallback", 150000, PREFER, FALLBACK, swap),
        ("dual", 150000, BOTH, UDP, swap),
        ("tcp", 0, ["-rtsp_transport", "tcp"], TCP, mux),
        ("fallback-tcp", 200000, BOTH, [(0, "udp", 461), *TCP], mux),
    ]:
        out = folder / f"{name}.mp4"
        exchange(out, sdp, wire, [KEY, str(delay), *options], attempts)
        compare(out, ordered, [0, 1])
        yield name

    # Keep the missing packet in the burst. A client using the default
    # reorder budget would repair the gap, then time out instead of failing
    # with the sequence error. No duration or scheduling assertions.
    out = folder / "rejected.mp4"
    prefix = [item for item in swap if item[1] == 6][:7]
    audio_udp = [UDP[1]]
    audio_tcp = [TCP[1]]
    for name, options, attempts in [
        ("zero delay", DIRECT + [KEY, "0"], audio_udp),
        ("delay before size", DIRECT + [KEY, "0", SIZE, "32"], audio_udp),
        ("size before delay", PREFER + [SIZE, "32", KEY, "0"], [(1, "tcp", 461), *audio_udp]),
        ("size disabled", BOTH + [KEY, "200000", SIZE, "0"], audio_udp),
        ("strict TCP", ["-rtsp_transport", "tcp", KEY, "200000"], audio_tcp),
        ("strict fallback TCP", BOTH + [KEY, "200000"], [(1, "udp", 461), *audio_tcp]),
    ]:
        exchange(out, sdp, prefix, [*options, "-allowed_media_types", "audio"],
                 attempts, b"RTP sequence gap")
        yield name

    # Permanent loss must expire on an idle poll, with no BYE or EOF.
    lost = prefix[:5] + [prefix[4], prefix[4]]
    exchange(out, sdp, lost, [*DIRECT, KEY, "1001", "-allowed_media_types", "audio"],
             audio_udp, b"RTP sequence gap")
    yield "idle gap with duplicate arrivals"

    for value in ("", "-2", "-0", "+1", "1.5", "10ms", " 1", "200001", "18446744073709551616"):
        invalid(out, [KEY, value], [], b"-max_delay")
        yield f"invalid delay {value!r}"
    invalid(out, [KEY, "-1", KEY, "0"], [], b"repeated -max_delay")
    yield "duplicate delay"
    invalid(out, [], [KEY, "1"], b"place -max_delay before -i")
    yield "misplaced delay"


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        for count, name in enumerate(checks(Path(directory)), 1):
            print(name, flush=True)
        print(f"{count} cases passed")
