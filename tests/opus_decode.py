"""Check the Opus decoder against FFmpeg's.

Usage: python3 tests/opus_decode.py out/bmpeg

FFmpeg makes the files with libopus and decodes them with its own decoder, and bmpeg must give the same
number of samples and the same samples up to LIMIT. bmpeg runs without a PATH, so no other program can
help it. Never play the fixtures: some hold noise at full volume.

LIMIT is 2 steps of a 16-bit sample. Both decoders calculate with 32-bit floating-point numbers and round
at the end, so a value close to the middle between two steps may go either way: over 400 streams the
largest difference was 1. The second step is for processors that round differently.

At 8 kHz a decoder holds HELD samples back until the next packet. When a file ends like that, FFmpeg cuts the
padding off first and then appends those samples, which leaves a hole before them. bmpeg cuts at the end of
the sound, so the last HELD samples of such files are not compared, only counted.

An MP4 file says in its edit list where the sound ends, which is inside the last packet. bmpeg stops there, as
it always has. FFmpeg plays that packet to its end, so for MP4 the test asks for the exact length of the sound
that went in, and compares all of it.
"""
import array
import math
import os
import random
import struct
import subprocess
import sys
import tempfile
import wave
from operator import sub
from pathlib import Path

LIMIT = 2
HELD = 24
KINDS = ("tones", "noise", "clicks", "loud", "speech", "silence")
CUTOFFS = {"narrow": 4000, "medium": 6000, "wide": 8000, "superwide": 12000, "full": 20000}


def command(*args):
    return subprocess.run([str(a) for a in args], check=True, capture_output=True, timeout=120).stdout


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", "-y", *args)


def bmpeg(*args, codes=(0,), limit=60):
    done = subprocess.run([binary, "-y", *(str(a) for a in args)], env={**os.environ, "PATH": "/nonexistent"},
                          capture_output=True, timeout=limit)
    assert done.returncode in codes, (args, done.returncode, done.stderr[-300:])
    return done


def samples(data):
    out = array.array("h", data)
    if sys.byteorder == "big":
        out.byteswap()
    return out


def read_wav(path):
    with wave.open(str(path)) as w:
        assert w.getsampwidth() == 2, path
        return w.getframerate(), w.getnchannels(), samples(w.readframes(w.getnframes()))


def signal(kind, rate, channels, seconds):
    """One of the sounds that lead an encoder to different tools. The channels are alike but not equal."""
    rng = random.Random(f"{kind} {rate} {channels}")
    count = int(rate * seconds)
    out = array.array("h")
    low = [0.0] * channels
    for i in range(count):
        t = i / rate
        both = rng.random() * 2 - 1
        for c in range(channels):
            if kind == "tones":
                v = 0.4 * math.sin(2 * math.pi * 440 * t) + 0.3 * math.sin(2 * math.pi * (0.31 + 0.02 * c) * rate * t)
            elif kind == "noise":
                v = 0.9 * (rng.random() * 2 - 1)
            elif kind == "clicks":
                # Bursts out of near silence need short blocks.
                v = both * math.exp(-(i % (rate // 9)) / (rate * 0.004)) * (1 - 0.3 * c)
            elif kind == "loud":
                v = 1.4 * math.sin(2 * math.pi * 210 * t) + 0.4 * both
            elif kind == "speech":
                # A buzz with a moving formant, noise between, and pauses.
                buzz = sum(math.sin(2 * math.pi * 130 * n * t) / n for n in range(1, 9))
                low[c] += (both - low[c]) * 0.2
                part = int(t * 7) % 4
                v = (0.3 * buzz, 0.5 * low[c], 0.2 * buzz * (1 + math.sin(40 * t)), 0.0)[part] * (1 - 0.1 * c)
            else:
                v = 0.0
            out.append(max(-32768, min(32767, round(v * 32767))))
    return out


def make(d, kind, channels, *options, rate=48000, seconds=0.5, name="in.opus"):
    with wave.open(str(d / "in.wav"), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(signal(kind, rate, channels, seconds).tobytes())
    ffmpeg("-i", d / "in.wav", *options, d / name)
    return d / name


def compare(ours, theirs, what, limit=LIMIT):
    assert len(ours) == len(theirs), (what, "samples", len(ours), "instead of", len(theirs))
    worst = max(map(abs, map(sub, ours, theirs)), default=0)
    assert worst <= limit, (what, "differs by", worst)
    seen.append(worst)


def ending_cut(ours, theirs, channels, seconds, what):
    """What FFmpeg plays of an MP4 file up to the end that the file states, where `ours` has to stop."""
    assert len(ours) == round(seconds * 48000) * channels, (what, "samples", len(ours))
    assert 0 <= len(theirs) - len(ours) < 960 * channels, (what, "samples", len(ours), "and", len(theirs))
    return theirs[:len(ours)]


def check(d, path, what, options=(), limit=LIMIT, same=None, seconds=None):
    """Decodes one file with both programs, or FFmpeg decodes `same`, which has to sound the same. An MP4 file
    comes with the length of its sound in `seconds`."""
    out = d / "o.wav"
    bmpeg("-i", path, "-vn", *options, "-c:a", "pcm_s16le", out)
    rate, channels, ours = read_wav(out)
    theirs = samples(ffmpeg("-i", same or path, "-vn", *options, "-f", "s16le", "-c:a", "pcm_s16le", "-ar", rate,
                            "-ac", channels, "-"))
    if path.suffix == ".mp4":
        theirs = ending_cut(ours, theirs, channels, seconds, what)
    assert len(ours) == len(theirs), (what, "samples", len(ours), "instead of", len(theirs))
    if path.suffix == ".opus" and packets(path)[-1][0] >> 3 < 4:
        compare(ours[:-HELD * channels], theirs[:-HELD * channels], what, limit)
    else:
        compare(ours, theirs, what, limit)
    return ours


def crc(data):
    value = 0
    for byte in data:
        value = value << 8 & 0xFFFFFFFF ^ TABLE[value >> 24 ^ byte]
    return value


def crc_row(value):
    value <<= 24
    for _ in range(8):
        value = (value << 1 ^ (0x04C11DB7 if value >> 31 else 0)) & 0xFFFFFFFF
    return value


TABLE = [crc_row(i) for i in range(256)]


def page(body, position, number, flags):
    lengths = bytes([255] * (len(body) // 255) + [len(body) % 255])
    out = bytearray(b"OggS\0" + bytes([flags]) + struct.pack("<qIII", position, 1, number, 0)
                    + bytes([len(lengths)]) + lengths + body)
    out[22:26] = struct.pack("<I", crc(out))
    return bytes(out)


def length(packet):
    """The samples in a packet at 48 kHz."""
    kind = packet[0] >> 3
    one = (480, 960, 1920, 2880)[kind & 3] if kind < 12 else (480, 960)[kind & 1] if kind < 16 else 120 << (kind & 3)
    code = packet[0] & 3
    return one * (1 if code == 0 else 2 if code < 3 else packet[1] & 63)


def ogg(packets, channels, skip=0, gain=0, cut=0):
    """An Ogg Opus file with one packet to a page, `cut` samples shorter than its packets."""
    out = page(b"OpusHead" + struct.pack("<BBHIhB", 1, channels, skip, 48000, gain, 0), 0, 0, 2)
    out += page(b"OpusTags" + struct.pack("<I", 0) + struct.pack("<I", 0), 0, 1, 0)
    position = 0
    for i, packet in enumerate(packets):
        position += length(packet)
        last = i == len(packets) - 1
        out += page(packet, position - (cut if last else 0), i + 2, 4 if last else 0)
    return out


def packets(path):
    """The sound packets of an Ogg file."""
    data = path.read_bytes()
    at, found, part = 0, [], b""
    while at < len(data):
        count = data[at + 26]
        body = at + 27 + count
        for size in data[at + 27:body]:
            part += data[body:body + size]
            body += size
            if size < 255:
                found.append(part)
                part = b""
        at = body
    return found[2:]


def kind_of(packet):
    kind = packet[0] >> 3
    return "SILK" if kind < 12 else "hybrid" if kind < 16 else "CELT"


def shape_cases(d):
    """Every mode, bandwidth and frame length, in mono and stereo, with every kind of sound."""
    found = set()
    count = 0
    voice = [(name, ms, kbit) for name, kbit in (("narrow", 9), ("medium", 11), ("wide", 14), ("superwide", 22), ("full", 26))
             for ms in (10, 20, 40, 60)]
    music = [(name, ms, 64) for name in ("narrow", "wide", "superwide", "full") for ms in (2.5, 5, 10, 20)]
    for use, plans in (("voip", voice), ("lowdelay", music)):
        for i, (name, ms, kbit) in enumerate(plans):
            for channels in (1, 2):
                for kind in (KINDS[(i + channels) % 6], "speech" if channels == 1 else "clicks"):
                    path = make(d, kind, channels, "-c:a", "libopus", "-application", use, "-cutoff", CUTOFFS[name],
                                "-frame_duration", ms, "-b:a", f"{(kbit + (6 if ms == 10 else 0)) * channels}k")
                    check(d, path, (use, name, ms, channels, kind))
                    found.update((kind_of(p), p[0] >> 3, p[0] >> 2 & 1) for p in packets(path))
                    count += 1
    for mode, kinds in (("SILK", range(12)), ("hybrid", range(12, 16)), ("CELT", range(16, 32))):
        for channels in (0, 1):
            missing = [k for k in kinds if (mode, k, channels) not in found]
            assert not missing, (mode, channels, "not tested", missing)
    return count


def rate_cases(d):
    """Bitrates from the lowest to the highest, constant and variable, and the other settings of the encoder."""
    count = 0
    for channels in (1, 2):
        for i, kbit in enumerate((6, 8, 12, 16, 20, 24, 32, 40, 48, 64, 96, 128, 192, 256)):
            for use in ("audio", "voip"):
                kind = KINDS[(i + channels) % 5]
                options = ["-vbr", ("on", "off", "constrained")[i % 3], "-compression_level", (10, 0, 5)[i % 3]]
                check(d, make(d, kind, channels, "-c:a", "libopus", "-application", use, "-b:a", f"{kbit * channels}k", *options),
                      (channels, kbit, use, kind))
                count += 1
    return count


def native_cases(d):
    """Files from FFmpeg's own encoder, which uses CELT alone and picks other tools than libopus."""
    count = 0
    for channels in (1, 2):
        for kind in KINDS:
            for kbit in (32, 96):
                path = make(d, kind, channels, "-c:a", "opus", "-strict", "-2", "-b:a", f"{kbit * channels}k")
                check(d, path, (channels, kind, kbit))
                count += 1
    return count


def frame(packet):
    """The only frame of a packet, without the padding that libopus adds for a constant bitrate."""
    if packet[0] & 3 == 0:
        return packet[1:]
    assert packet[0] & 3 == 3 and packet[1] & 63 == 1
    at, padding = 2, 0
    while packet[1] & 64:
        at += 1
        padding += min(packet[at - 1], 254)
        if packet[at - 1] < 255:
            break
    return packet[at:len(packet) - padding]


def joined(parts, code):
    """One packet with the frames of several packets of one frame each."""
    head = bytes([parts[0][0] & 0xFC | code])
    frames = [frame(p) for p in parts]

    def size(frame):
        n = len(frame)
        return bytes([n]) if n < 252 else bytes([252 + (n & 3), n - 252 - (n & 3) >> 2])
    if code == 1:
        return head + b"".join(frames)
    if code == 2:
        return head + size(frames[0]) + b"".join(frames)
    return (head + bytes([0x80 | 0x40 | len(frames), 5]) + b"".join(size(f) for f in frames[:-1])
            + b"".join(frames) + bytes(5))


def packet_cases(d):
    """Packets with more than one frame, padding, and the cuts and the gain that the file asks for.

    FFmpeg gets the same frames in packets of their own. Behind the end of a frame the range decoder has to read
    zeros (RFC 6716, 4.1.2.1), but FFmpeg reads on into the next frame of the packet, which spoils some of them.
    """
    count = 0
    for use, kbit in (("voip", 14), ("voip", 26), ("lowdelay", 64)):
        for channels in (1, 2):
            source = make(d, "speech", channels, "-c:a", "libopus", "-application", use, "-frame_duration", 10,
                          "-b:a", f"{kbit * channels}k", "-vbr", "off")
            parts = packets(source)
            for code, group in ((2, 2), (3, 3), (1, 2)):
                together = []
                for i in range(0, len(parts) - group + 1, group):
                    some = parts[i:i + group]
                    if len({p[0] & 0xFC for p in some}) > 1 or code == 1 and len({len(frame(p)) for p in some}) > 1:
                        together += some
                    else:
                        together.append(joined(some, code))
                assert any(p[0] & 3 == code for p in together), (use, channels, code)
                for skip, gain, cut in ((0, 0, 0), (312, -1500, 100), (3840, 700, 0)):
                    path = d / "joined.opus"
                    path.write_bytes(ogg(together, channels, skip, gain, cut))
                    alone = d / "alone.opus"
                    alone.write_bytes(ogg(parts[:len(parts) // group * group], channels, skip, gain, cut))
                    ours = check(d, path, (use, channels, code, skip, gain, cut), same=alone)
                    assert len(ours) == (sum(map(length, together)) - skip - cut) * channels
                    count += 1
    return count


def container_cases(d):
    """The same sound inside films and sound files, and through filters.

    It is made at half volume. Between decoder and filters bmpeg has 16 bits, so a peak over full scale is cut
    before a filter makes it quieter, and FFmpeg's floats keep it.
    """
    count = 0
    for use, kbit in (("audio", 96), ("voip", 32)):
        source = make(d, "speech", 2, "-c:a", "libopus", "-application", use, "-b:a", f"{kbit}k",
                      "-af", "volume=0.5", seconds=1.2)
        for ending in ("mp4", "mkv", "webm"):
            path = d / f"c.{ending}"
            video = ["-c:v", "libvpx-vp9", "-cpu-used", "8"] if ending == "webm" else ["-c:v", "libx264", "-bf", "0"]
            ffmpeg("-f", "lavfi", "-i", "testsrc=s=64x48:r=25:d=1.4", "-i", source, *video,
                   "-pix_fmt", "yuv420p", "-c:a", "copy", path)
            check(d, path, (use, ending), seconds=1.2)
            count += 1
        for options in (["-af", "volume=0.5"], ["-ss", "0.3", "-t", "0.4"], ["-ac", "1"]):
            check(d, source, options, options)
            count += 1
    return count


def surround_cases(d):
    """Three to eight channels, which come out in the order of a WAV file."""
    count = 0
    layouts = {3: "3.0", 4: "quad", 5: "5.0", 6: "5.1", 7: "6.1", 8: "7.1"}
    for channels, layout in layouts.items():
        source = d / "many.opus"
        # A different tone in every channel, so that none can be taken for another.
        tones = "|".join(f"0.3*sin(2*PI*{180 + 130 * c}*t)" for c in range(channels))
        for kbit in (24, 80):
            ffmpeg("-f", "lavfi", "-i", f"aevalsrc={tones}:c={layout}:s=48000:d=0.4", "-c:a", "libopus",
                   "-mapping_family", 1, "-b:a", f"{kbit * channels}k", source)
            out = d / "many.wav"
            bmpeg("-i", source, "-c:a", "pcm_s16le", out)
            ours, theirs = (samples(ffmpeg("-i", p, "-f", "s16le", "-c:a", "pcm_s16le", "-")) for p in (out, source))
            compare(ours, theirs, (layout, kbit))
            count += 1
        check(d, source, (layout, "to stereo"), ["-ac", "2"], limit=3)
        for ending in ("mkv", "mp4"):
            path = d / f"many.{ending}"
            ffmpeg("-f", "lavfi", "-i", "testsrc=s=64x48:r=25:d=0.4", "-i", source, "-c:v", "libx264", "-bf", "0",
                   "-pix_fmt", "yuv420p", "-c:a", "copy", path)
            bmpeg("-i", path, "-vn", "-c:a", "pcm_s16le", out)
            ours, theirs = (samples(ffmpeg("-i", p, "-vn", "-f", "s16le", "-c:a", "pcm_s16le", "-")) for p in (out, path))
            if ending == "mp4":
                theirs = ending_cut(ours, theirs, channels, 0.4, (layout, ending))
            compare(ours, theirs, (layout, ending))
        count += 3
    return count


def damage_cases(d):
    """Packets with wrong bytes give sound of the right length or an error, in a short time."""
    rng = random.Random(5)
    count = 0
    for use, kbit, channels in (("voip", 12, 1), ("voip", 26, 2), ("lowdelay", 64, 2), ("audio", 24, 1)):
        source = make(d, "speech", channels, "-c:a", "libopus", "-application", use, "-b:a", f"{kbit * channels}k", seconds=0.3)
        good = packets(source)
        whole = source.read_bytes()
        for round_ in range(40):
            if round_ % 4 == 0:
                # Damage anywhere, also in the container.
                bad = bytearray(whole[:rng.randrange(1, len(whole))])
                bad[rng.randrange(len(bad))] = rng.randrange(256)
            else:
                mixed = [bytearray(p) for p in good]
                for p in mixed:
                    for _ in range(rng.choice((0, 1, 4))):
                        # Only the first two rounds of three keep the kind of packet.
                        at = rng.randrange(round_ % 4 != 3, len(p)) if len(p) > 1 else 0
                        p[at] = rng.randrange(256)
                    if round_ % 4 == 2 and len(p) > 1:
                        del p[rng.randrange(1, len(p)):]
                bad = ogg(mixed, channels) if all(p[0] & 3 != 3 or len(p) > 1 for p in mixed) else whole
            (d / "bad.opus").write_bytes(bad)
            (d / "o.wav").unlink(missing_ok=True)
            done = bmpeg("-i", d / "bad.opus", d / "o.wav", codes=(0,) if round_ % 4 in (1, 2) else (0, 1), limit=20)
            if round_ % 4 in (1, 2):
                assert len(read_wav(d / "o.wav")[2]) == sum(map(length, good)) * channels, (use, round_)
            elif done.returncode == 1:
                assert done.stderr.startswith(b"bmpeg:"), done.stderr[:200]
            count += 1
    return count


def main():
    failed = 0
    for case in (shape_cases, rate_cases, native_cases, packet_cases, container_cases, surround_cases, damage_cases):
        with tempfile.TemporaryDirectory(prefix="bmpeg-opus-") as name:
            try:
                print(f"ok   {case.__name__}: {case(Path(name))} cases", flush=True)
            except (AssertionError, OSError, subprocess.SubprocessError) as error:
                failed += 1
                print(f"FAIL {case.__name__}: {error!r}", flush=True)
    print(f"{len(seen)} files compared, largest difference {max(seen, default=0)} at 16 bits")
    return 1 if failed else 0


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_file():
        sys.exit(__doc__)
    binary = os.path.abspath(sys.argv[1])
    seen = []
    sys.exit(main())
