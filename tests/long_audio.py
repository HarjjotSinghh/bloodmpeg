"""Check that long audio is converted in pieces, in bounded memory, to the same bytes as the
in-memory path.

Usage: python3 tests/long_audio.py $PWD/out/bmpeg
Set BMPEG_BASELINE to another build (for example one from before this feature) to compare speed
and to see that it refuses what the new build now handles.
Set BMPEG_LONG=0 to skip the files larger than the old 256 MiB limit.
Fixtures are tones and seeded noise. Never play them.
"""
import array
import hashlib
import json
import math
import operator
import os
import random
import struct
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

OLD_LIMIT = 256 << 20
MEMORY_CEILING_KIB = 120 * 1024  # Peak resident memory allowed for the child on any long file.


def command(*args):
    return subprocess.check_output(args, timeout=120)


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", "-xerror", *args)


def peak_kib(pid):
    """The child's peak resident memory so far, from /proc. 0 when it is gone or unreadable."""
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmHWM:"):
                return int(line.split()[1])
    except (OSError, ValueError):
        pass
    return 0


def run(program, *args, timeout=1800):
    """Runs the program with no other tools on PATH. Returns code, stdout, stderr, KiB, seconds.

    The peak is the child's own, polled from /proc: ru_maxrss would include the parent's size at
    the moment of the fork.
    """
    err = tempfile.TemporaryFile()
    out = tempfile.TemporaryFile()
    begin = time.monotonic()
    child = subprocess.Popen([program, *args], env={**os.environ, "PATH": "/nonexistent"},
                             stdout=out, stderr=err, stdin=subprocess.DEVNULL)
    peak = 0
    while child.poll() is None:
        peak = max(peak, peak_kib(child.pid))
        assert time.monotonic() - begin < timeout, (args, "timed out")
        time.sleep(0.002)
    seconds = time.monotonic() - begin
    out.seek(0)
    err.seek(0)
    return child.returncode, out.read(), err.read(), peak, seconds


def convert(*args, reject=False):
    code, _, err, kib, seconds = run(binary, *args)
    assert code == int(reject), (args, code, err)
    if reject:
        assert b"bmpeg:" in err, (args, err)
    return kib, seconds


def in_memory(source, ext, cut, channels, copy=False):
    """The bytes the in-memory path makes, or None when this build has no way to make them.

    BMPEG_BASELINE is a build from before this feature. Without one, a pipe (ADTS only) and a
    channel conversion to the same count (an edit, so never taken in pieces) stand in for it.
    """
    target = "ref." + ext
    if baseline:
        args = [baseline, "-i", source, *cut, *(["-c:a", "copy"] if copy else []), target]
    elif ext == "aac":
        args = [binary, "-i", source, *cut, *(["-c:a", "copy"] if copy else []), "-f", "adts", "-"]
    elif copy:
        return None
    else:
        args = [binary, "-i", source, *cut, "-ac", str(channels), target]
    code, out, err, _, _ = run(*args)
    assert code == 0, (args, err)
    if args[-1] == "-":
        return out
    data = Path(target).read_bytes()
    os.remove(target)
    return data


def memory(source, ext, cut):
    """Runs the in-memory path on a file that may be damaged: its exit code, bytes and messages."""
    target = "mem." + ext
    if baseline:
        args = [baseline, "-i", source, *cut, target]
    else:
        args = [binary, "-i", source, *cut, "-ac", "2", target]
    code, _, err, _, _ = run(*args)
    data = None
    if os.path.exists(target):
        data = Path(target).read_bytes()
        os.remove(target)
    return code, data, err


def same(source, ext, cut, channels, copy=False):
    """Runs the streaming path to a file and compares it with the in-memory bytes."""
    target = "eq." + ext
    convert("-i", source, *cut, *(["-c:a", "copy"] if copy else []), target)
    expected = in_memory(source, ext, cut, channels, copy)
    if expected is not None:
        assert Path(target).read_bytes() == expected, (source, ext, cut, copy)
    os.remove(target)
    return expected is not None


def noise_bytes(count):
    """The same junk in every run, so that a failure can be repeated."""
    return random.Random(count).randbytes(count)


def pcm16(data):
    samples = array.array("h", data)
    if sys.byteorder == "big":
        samples.byteswap()
    return samples


def write_wav(path, samples, channels, rate):
    data = array.array("h", samples)
    if sys.byteorder == "big":
        data.byteswap()
    with wave.open(path, "wb") as out:
        out.setparams((channels, 2, rate, 0, "NONE", ""))
        out.writeframes(data.tobytes())


def music(channels, frames, rate, seed):
    """A few slowly moving tones and a little noise: something AAC can code at a useful SNR."""
    rng = random.Random(seed)
    result = array.array("h", bytes(2 * frames * channels))
    for c in range(channels):
        base = 220.0 * (c + 1)
        for i in range(frames):
            t = i / rate
            v = (math.sin(2 * math.pi * base * t) * 0.35
                 + math.sin(2 * math.pi * base * 2.76 * t) * 0.2 * (0.5 + 0.5 * math.sin(3 * t))
                 + math.sin(2 * math.pi * base * 5.1 * t) * 0.1) + rng.uniform(-0.01, 0.01)
            result[i * channels + c] = round(v * 20000)
    return result


def decoded(path):
    return pcm16(ffmpeg("-i", path, "-f", "s16le", "-c:a", "pcm_s16le", "-"))


def snr(actual, expected):
    n = min(len(actual), len(expected))
    noise = sum(d * d for d in map(operator.sub, actual[:n], expected[:n]))
    return 10 * math.log10(max(1, sum(x * x for x in expected[:n])) / max(noise, 1e-9))


def probe(path, entries, *more):
    data = command("ffprobe", "-v", "error", "-of", "json", "-show_entries", entries, *more, path)
    return json.loads(data)


def start_time(path):
    value = probe(path, "stream=start_time")["streams"][0].get("start_time")
    return float(value) if value is not None else float("nan")


CUTS = [(), ("-ss", "0.5"), ("-t", "1"), ("-ss", "0.5", "-t", "1")]


def window(samples, channels, rate, cut):
    """The samples a cut keeps, for cuts at whole fractions of a second."""
    ss = float(cut[cut.index("-ss") + 1]) if "-ss" in cut else 0.0
    dur = float(cut[cut.index("-t") + 1]) if "-t" in cut else None
    first = round(ss * rate) * channels
    last = len(samples) if dur is None else first + round(dur * rate) * channels
    return samples[first:last]


def fixtures():
    """Short files, in the shapes the streaming path takes."""
    made = {}
    for channels, rate in [(2, 44100), (1, 48000)]:
        name = f"tone{channels}"
        samples = music(channels, rate * 3 + 123, rate, 7 + channels)
        write_wav(name + ".wav", samples, channels, rate)
        ffmpeg("-i", name + ".wav", name + ".flac")
        for kind in ("m4a", "aac"):
            ffmpeg("-i", name + ".wav", "-c:a", "aac", "-b:a", "96k", f"{name}.f.{kind}")
        ffmpeg("-f", "lavfi", "-i", "testsrc=size=64x48:rate=10:duration=3", "-i", name + ".wav",
               "-c:v", "mpeg4", "-c:a", "aac", "-shortest", f"{name}.f.mp4")
        made[name] = (samples, channels, rate)
    return made


def encode_equality(made):
    """File output equals the in-memory bytes, for every input, output and cut."""
    count = 0
    for name, (samples, channels, rate) in made.items():
        for source in (name + ".wav", name + ".flac"):
            for ext in ("aac", "m4a"):
                for cut in CUTS:
                    count += same(source, ext, cut, channels)
    assert count == 32, count
    print(f"encode: {count} combinations equal the in-memory bytes")


def decode_equality(made):
    count = 0
    for name, (samples, channels, rate) in made.items():
        for ext in ("m4a", "aac", "mp4"):
            for kind in ("wav", "flac"):
                for cut in CUTS:
                    count += same(f"{name}.f.{ext}", kind, cut, channels)
    assert count == 48, count
    print(f"decode: {count} combinations equal the in-memory bytes")


def copy_equality(made):
    count = packets = 0
    for name, (samples, channels, rate) in made.items():
        for source, ext in ((f"{name}.f.m4a", "aac"), (f"{name}.f.aac", "m4a"),
                            (f"{name}.f.mp4", "aac"), (f"{name}.f.m4a", "m4a")):
            for cut in CUTS:
                if same(source, ext, cut, channels, copy=True):
                    count += 1
                else:
                    copied_packets(source, ext, cut)
                    packets += 1
    assert count + packets == 32 and count >= 16, (count, packets)
    print(f"copy: {count} combinations equal the in-memory bytes, {packets} hold the source's packets")


def packet_hashes(path):
    """Hashes of the AAC packets. FFmpeg counts the ADTS header into a packet, so an ADTS file is taken
    apart here."""
    if path.endswith(".aac"):
        data, at, hashes = Path(path).read_bytes(), 0, []
        while at < len(data):
            size = int.from_bytes(data[at + 3:at + 6], "big") >> 5 & 0x1FFF
            assert data[at] == 0xFF and data[at + 1] == 0xF1 and 7 < size <= len(data) - at, (path, at)
            hashes.append("MD5:" + hashlib.md5(data[at + 7:at + size]).hexdigest())
            at += size
        return hashes
    found = probe(path, "packet=data_hash", "-show_data_hash", "md5", "-select_streams", "a")
    return [p["data_hash"] for p in found["packets"]]


def copied_packets(source, ext, cut):
    """A copy with no in-memory twin holds an unbroken run of the source's packets, and as many as
    the cut needs."""
    target = "run." + ext
    convert("-i", source, *cut, "-c:a", "copy", target)
    ours, whole = packet_hashes(target), packet_hashes(source)
    assert ours and any(whole[i:i + len(ours)] == ours for i in range(len(whole))), (source, ext, cut)
    rate = int(probe(source, "stream=sample_rate")["streams"][-1]["sample_rate"])
    seconds = float(cut[cut.index("-t") + 1]) if "-t" in cut else 3 - (0.5 if cut else 0)
    assert abs(len(ours) - seconds * rate / 1024) < 4, (source, ext, cut, len(ours))
    os.remove(target)


def against_ffmpeg(made):
    """Our AAC and FFmpeg's, from the same sound: same length, same priming, similar SNR."""
    for name, (samples, channels, rate) in made.items():
        for cut in CUTS:
            kept = window(samples, channels, rate, cut)
            for ext in ("m4a", "aac"):
                ours, theirs = f"mine.{ext}", f"ffm.{ext}"
                convert("-i", name + ".wav", *cut, ours)
                ffmpeg("-i", name + ".wav", *cut, "-c:a", "aac", "-b:a", "64k" if channels == 1 else "128k",
                       "-y", theirs)
                a, b = decoded(ours), decoded(theirs)
                label = (name, ext, cut)
                if ext == "m4a":
                    assert len(a) == len(b) == len(kept), (label, len(a), len(b), len(kept))
                    assert start_time(ours) == start_time(theirs), (label, start_time(ours), start_time(theirs))
                else:  # ADTS keeps the priming and the padding: whole packets only.
                    assert abs(len(a) - len(b)) <= 1024 * channels, (label, len(a), len(b))
                    assert len(a) % (1024 * channels) == 0, (label, len(a))
                ahead = 0 if ext == "m4a" else 1024 * channels
                mine = snr(a[ahead:], kept)
                other = snr(b[ahead:], kept)
                # Measured: ours is about 3 dB above FFmpeg's here, so a floor with a little room.
                assert mine > other - 1.0 and mine > 33, (label, mine, other)
                print(f"vs ffmpeg {name} {ext} {' '.join(cut) or 'whole'}: "
                      f"length {len(a)} vs {len(b)}, start {start_time(ours):.4f} vs {start_time(theirs):.4f}, "
                      f"SNR {mine:.1f} dB vs {other:.1f} dB")
                os.remove(ours)
                os.remove(theirs)
    # Decoding: our WAV out of FFmpeg's own AAC against FFmpeg's decoding of it.
    for name, (samples, channels, rate) in made.items():
        for ext in ("m4a", "aac", "mp4"):
            source = f"{name}.f.{ext}"
            convert("-i", source, "dec.wav")
            ours, theirs = decoded("dec.wav"), decoded(source)
            assert len(ours) == len(theirs), (source, len(ours), len(theirs))
            worst = max(map(abs, map(operator.sub, ours, theirs)))
            assert worst <= 2, (source, worst)
            print(f"decode {source}: {len(ours)} samples as FFmpeg, largest difference {worst}")
            os.remove("dec.wav")
    # FLAC out of AAC must hold the same samples as the WAV.
    convert("-i", "tone2.f.m4a", "dec.flac")
    convert("-i", "tone2.f.m4a", "dec.wav")
    assert decoded("dec.flac") == decoded("dec.wav")
    os.remove("dec.flac")
    os.remove("dec.wav")


def kind_samples(kind, channel, frames, rate):
    """One channel of a kind of sound, the way sweeping encoders showed they differ on."""
    rng = random.Random(11 + channel)

    def smooth(values, a):
        out, level = [], 0.0
        for v in values:
            level += a * (v - level)
            out.append(level)
        return out

    if kind == "hiss":
        out = [rng.uniform(-8000, 8000) for _ in range(frames)]
    elif kind == "pink":
        out = [v * 9 for v in smooth([rng.gauss(0, 4000) for _ in range(frames)], 0.08)]
    elif kind == "mix":
        f = 150.0 * (channel + 1)
        n = smooth([rng.gauss(0, 6000) for _ in range(frames)], 0.12)
        out = [sum(math.sin(2 * math.pi * f * k * i / rate) / k for k in range(1, 12)) * 4000 + n[i] * 2
               for i in range(frames)]
    else:  # transient: a hush with a clap every quarter second
        out = [rng.gauss(0, 150) + (0.0 if i % 11025 > 400 else
                                    rng.gauss(0, 12000) * math.exp(-(i % 11025) / 120.0)) for i in range(frames)]
    return [max(-32768, min(32767, round(v))) for v in out]


def kinds_against_ffmpeg():
    """Several kinds of sound at the same bitrate: no more noise than FFmpeg's encoder, same size."""
    rate, frames = 44100, 44100
    for kind in ("hiss", "pink", "mix", "transient"):
        left, right = (kind_samples(kind, c, frames, rate) for c in (0, 1))
        write_wav(f"{kind}.wav", [v for pair in zip(left, right) for v in pair], 2, rate)
        for bitrate in ("96k", "128k", "192k"):
            convert("-i", f"{kind}.wav", "-b:a", bitrate, f"{kind}.m4a")
            ffmpeg("-i", f"{kind}.wav", "-c:a", "aac", "-b:a", bitrate, "-y", f"{kind}.f.m4a")
            kept = decoded(f"{kind}.wav")
            mine = snr(decoded(f"{kind}.m4a"), kept)
            other = snr(decoded(f"{kind}.f.m4a"), kept)
            ours, theirs = os.path.getsize(f"{kind}.m4a"), os.path.getsize(f"{kind}.f.m4a")
            assert mine > other - 1.0, (kind, bitrate, mine, other)
            assert abs(ours / theirs - 1) < 0.06, (kind, bitrate, ours, theirs)
            print(f"kind {kind} {bitrate}: SNR {mine:.1f} dB vs {other:.1f} dB, {ours} vs {theirs} bytes")
            os.remove(f"{kind}.m4a")
            os.remove(f"{kind}.f.m4a")
        os.remove(f"{kind}.wav")


def refusals(made):
    """Damaged and cut files are refused as the in-memory path refuses them, and leave nothing."""
    wav = Path("tone2.wav").read_bytes()
    flac = Path("tone2.flac").read_bytes()
    m4a = Path("tone2.f.m4a").read_bytes()
    adts = Path("tone2.f.aac").read_bytes()
    cases = {
        "empty.wav": b"",
        "junk.wav": noise_bytes(5000),
        "riff.wav": wav[:12],
        "header.wav": wav[:30],
        "cut.wav": wav[: len(wav) // 2],
        "oddcut.wav": wav[: len(wav) // 2 + 1],
        "size.wav": wav[:4] + b"\xff\xff\xff\x7f" + wav[8:],
        "datasize.wav": wav[:40] + b"\xff\xff\xff\x7f" + wav[44:],
        "format.wav": wav[:20] + b"\x03\x00" + wav[22:],
        "bits.wav": wav[:34] + b"\x08\x00" + wav[36:],
        "rate.wav": wav[:24] + b"\x00\x00\x00\x00" + wav[28:],
        "empty.flac": b"",
        "junk.flac": b"fLaC" + noise_bytes(5000),
        "head.flac": flac[:30],
        "cut.flac": flac[: len(flac) // 2],
        "tail.flac": flac[:-3],
        "digest.flac": flac[:30] + bytes([flac[30] ^ 0xFF]) + flac[31:],
        "frame.flac": flac[:2000] + bytes([flac[2000] ^ 0x55]) + flac[2001:],
        "empty.m4a": b"",
        "junk.m4a": noise_bytes(5000),
        "cut.m4a": m4a[: len(m4a) // 2],
        "head.m4a": m4a[:100],
        "empty.aac": b"",
        "junk.aac": noise_bytes(5000),
        "cut.aac": adts[: len(adts) // 2],
        "oddcut.aac": adts[: len(adts) // 2 + 3],
        "frame.aac": adts[:3000] + bytes([adts[3000] ^ 0xAA]) + adts[3001:],
    }
    both = 0
    other = []
    for name, data in sorted(cases.items()):
        Path(name).write_bytes(data)
        ext = name.rpartition(".")[2]
        outs = ("aac", "m4a") if ext in ("wav", "flac") else ("wav", "flac")
        for kind in outs:
            target = f"refused.{kind}"
            for cut in ((), ("-ss", "0.5", "-t", "1")):
                code, _, err, _, _ = run(binary, "-i", name, *cut, target)
                mem, made_bytes, merr = memory(name, kind, cut)
                assert not os.path.exists(target) or code == 0, (name, kind, "output left behind")
                if code != 0:
                    assert b"bmpeg:" in err and mem != 0, (name, kind, cut, code, err, mem, merr)
                    if baseline and err != merr:
                        other.append((name, kind, err.decode().strip(), merr.decode().strip()))
                    both += 1
                else:
                    assert mem == 0, (name, kind, cut, "streaming accepted what memory refused")
                    assert Path(target).read_bytes() == made_bytes, (name, kind, cut)
                if os.path.exists(target):
                    os.remove(target)
    assert both >= 40, both
    # Existing output is never overwritten, and a missing input leaves no file.
    Path("keep.aac").write_bytes(b"keep")
    convert("-i", "tone2.wav", "keep.aac", reject=True)
    assert Path("keep.aac").read_bytes() == b"keep"
    convert("-i", "missing.wav", "gone.aac", reject=True)
    assert not os.path.exists("gone.aac")
    print(f"refusals: {len(cases)} damaged files, {both} refusals alike, nothing left behind")
    for name, kind, ours, theirs in other[:6]:
        print(f"  other words for {name} to {kind}: '{ours}' and in memory '{theirs}'")
    if other:
        print(f"  {len(other)} refusals use other words than the in-memory path")


def big_wav(path, channels, rate, size, block):
    """A WAV of `size` bytes of sound made by repeating one block of `block` bytes."""
    unit = channels * 2
    size -= size % unit
    assert size < 1 << 32
    with open(path, "wb") as out:
        out.write(b"RIFF" + struct.pack("<I", size + 36) + b"WAVEfmt " +
                  struct.pack("<IHHIIHH", 16, 1, channels, rate, rate * unit, unit, 16) +
                  b"data" + struct.pack("<I", size))
        left = size
        while left:
            part = block[:left]
            out.write(part)
            left -= len(part)


def long_files(made):
    """More than the old limit: bounded memory, whole file, and cuts deep into it."""
    rate, channels = 8000, 1
    one = music(channels, rate * 2, rate, 99)
    block = array.array("h", one).tobytes()
    size = OLD_LIMIT + (8 << 20)
    big_wav("long.wav", channels, rate, size, block * 8)
    seconds = size / (rate * channels * 2)
    print(f"long WAV: {size >> 20} MiB, {seconds / 3600:.2f} h of {rate} Hz mono")
    if baseline:
        code, _, err, _, _ = run(baseline, "-i", "long.wav", "base.aac")
        assert code != 0 and b"bmpeg:" in err, ("baseline took a file over its limit", code, err)
        print(f"  baseline refuses it: {err.decode().strip()}")
    for ext in ("aac", "m4a"):
        kib, secs = convert("-i", "long.wav", f"long.{ext}")
        assert kib < MEMORY_CEILING_KIB, (ext, kib)
        if ext == "m4a":
            got = float(probe("long.m4a", "format=duration")["format"]["duration"])
            assert abs(got - seconds) < 0.2, (got, seconds)
            what = f"{got:.1f} s of sound"
        else:  # ADTS has no length of its own: FFmpeg only estimates it.
            what = f"{os.path.getsize('long.aac') >> 20} MiB"
        print(f"  long WAV to {ext}: peak {kib / 1024:.1f} MiB, {secs:.0f} s, {what}")
        os.remove(f"long.{ext}")
    # A cut deep inside the big file takes only what it needs.
    start = float(f"{seconds - 30:.1f}")
    kib, secs = convert("-i", "long.wav", "-ss", f"{start:.1f}", "-t", "4", "tail.m4a")
    assert kib < MEMORY_CEILING_KIB
    print(f"  cut at {start:.0f} s of the long file: peak {kib / 1024:.1f} MiB, {secs:.1f} s")
    first = int(start * rate) * channels * 2
    with open("long.wav", "rb") as f:
        f.seek(44 + first)
        part = f.read(4 * rate * 2)
    big_wav("tail.wav", channels, rate, len(part), part)
    convert("-i", "tail.wav", "tail.same.m4a")
    assert Path("tail.m4a").read_bytes() == Path("tail.same.m4a").read_bytes()
    for name in ("long.wav", "tail.m4a", "tail.wav", "tail.same.m4a"):
        os.remove(name)


def long_aac_decode():
    """A long AAC file to WAV over the old limit: a few hours of mono at 8 kHz."""
    rate, seconds = 8000, 17000
    block = array.array("h", music(1, rate * 10, rate, 5)).tobytes()
    size = rate * seconds * 2
    big_wav("src.wav", 1, rate, size, block)
    kib, secs = convert("-i", "src.wav", "-b:a", "16k", "src.m4a")
    os.remove("src.wav")
    assert kib < MEMORY_CEILING_KIB, kib
    kib, secs = convert("-i", "src.m4a", "src.out.wav")
    assert kib < MEMORY_CEILING_KIB, kib
    out = os.path.getsize("src.out.wav")
    assert out > OLD_LIMIT and out == 44 + size, (out, size)
    print(f"  long m4a to WAV: {out >> 20} MiB written, peak {kib / 1024:.1f} MiB, {secs:.0f} s")
    os.remove("src.out.wav")
    kib, secs = convert("-i", "src.m4a", "-c:a", "copy", "src.aac")
    assert kib < MEMORY_CEILING_KIB, kib
    kib, secs = convert("-i", "src.aac", "-c:a", "copy", "src.copy.m4a")
    assert kib < MEMORY_CEILING_KIB, kib
    print(f"  long copy m4a to aac to m4a: peak {kib / 1024:.1f} MiB")
    kib, secs = convert("-i", "src.m4a", "-ss", "9000", "-t", "5", "src.cut.wav")
    assert os.path.getsize("src.cut.wav") == 44 + 5 * rate * 2
    for name in ("src.m4a", "src.aac", "src.copy.m4a", "src.cut.wav"):
        os.remove(name)


def wide_wav(path, channels, mask, bits, rate, size, block):
    """An extensible WAV of `size` bytes of sound made by repeating one block. 32 bits are integers."""
    unit = channels * bits // 8
    assert size % unit == 0 and len(block) % unit == 0
    guid = bytes.fromhex("0100000000001000800000aa00389b71")
    fmt = struct.pack("<HHIIHHHHI", 0xFFFE, channels, rate, rate * unit, unit, bits, 22, bits, mask) + guid
    with open(path, "wb") as out:
        out.write(b"RIFF" + struct.pack("<I", 60 + size) + b"WAVEfmt " + struct.pack("<I", 40) + fmt +
                  b"data" + struct.pack("<I", size))
        left = size
        while left:
            part = block[:left]
            out.write(part)
            left -= len(part)


def sound_md5(path, codec, *args):
    """FFmpeg's checksum of the samples of a file."""
    return command("ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", path, *args, "-map", "0:a",
                   "-c:a", codec, "-f", "md5", "-").strip()


def wide_block(channels, bits, rate, seed):
    """Two seconds of tones with noise in the lowest bits, as little-endian integers."""
    rng = random.Random(seed)
    top = 1 << (bits - 1)
    out = bytearray()
    for i in range(rate * 2):
        for c in range(channels):
            v = 0.3 * top * math.sin(2 * math.pi * 220 * (c + 1) * i / rate) + rng.randrange(-200, 200)
            out += round(v).to_bytes(bits // 8, "little", signed=True)
    return bytes(out)


def long_wide_files():
    """Surround and wide samples over the old limit, in bounded memory, sample for sample as FFmpeg."""
    rate, channels = 48000, 6
    for bits, codec, seconds in ((24, "pcm_s24le", 340), (32, "pcm_s32le", 320)):
        size = channels * bits // 8 * rate * seconds
        assert size > OLD_LIMIT
        wide_wav("wide.wav", channels, 0x3F, bits, rate, size, wide_block(channels, bits, rate, bits))
        stored = "pcm_s24le"  # FLAC holds 24 bits at most here.
        for target, coding in (("wide.flac", stored), ("wide.out.wav", "pcm_s16le")):
            kib, secs = convert("-i", "wide.wav", *(["-c:a", "pcm_s16le"] if target.endswith("wav") else []), target)
            assert kib < MEMORY_CEILING_KIB, (target, kib)
            assert sound_md5(target, coding) == sound_md5("wide.wav", coding), (bits, target)
            print(f"  5.1 {bits}-bit WAV of {size >> 20} MiB to {target}: peak {kib / 1024:.1f} MiB, {secs:.0f} s")
        os.remove("wide.out.wav")
        # The FLAC file is over the limit once it is decoded.
        for extra, coding in (((), stored), (("-ac", "2"), None), (("-ss", "200.5", "-t", "7.25"), stored)):
            # Without a codec, WAV gets 16 bits.
            kib, secs = convert("-i", "wide.flac", *extra, *(["-c:a", coding] if coding else []), "wide.out.wav")
            assert kib < MEMORY_CEILING_KIB, (extra, kib)
            if coding:
                assert sound_md5("wide.out.wav", coding) == sound_md5("wide.flac", coding, *extra), (bits, extra)
            else:
                shape = probe("wide.out.wav", "stream=channels,duration_ts")["streams"][0]
                assert shape == {"channels": 2, "duration_ts": rate * seconds}, shape
            os.remove("wide.out.wav")
            print(f"  5.1 FLAC to WAV {' '.join(extra)}: peak {kib / 1024:.1f} MiB, {secs:.0f} s")
        if bits == 24:
            kib, secs = convert("-i", "wide.wav", "wide.m4a")
            assert kib < MEMORY_CEILING_KIB, kib
            shape = probe("wide.m4a", "stream=channels,channel_layout:format=duration")
            assert shape["streams"][0] == {"channels": 6, "channel_layout": "5.1"}, shape
            assert abs(float(shape["format"]["duration"]) - seconds) < 0.05, shape
            os.remove("wide.m4a")
            print(f"  5.1 WAV to AAC: peak {kib / 1024:.1f} MiB, {secs:.0f} s")
        # Cut off in the middle of a frame: refused, and nothing stays behind.
        with open("wide.wav", "r+b") as f:
            f.truncate(size // 2 + 7)
        convert("-i", "wide.wav", "wide.bad.flac", reject=True)
        assert not os.path.exists("wide.bad.flac")
        os.remove("wide.wav")
        os.remove("wide.flac")


def rf64():
    """A WAV over 4 GiB in an RF64 container is read in pieces, and a lie about its size is refused."""
    rate, channels = 8000, 1
    clip = array.array("h", music(channels, rate * 4, rate, 3)).tobytes()
    size = (5 << 30) + len(clip)
    path = "rf64.wav"
    at = 4_800_000_000
    with open(path, "wb") as out:
        out.write(b"RF64" + b"\xff\xff\xff\xff" + b"WAVEds64" + struct.pack("<IQQQI", 28, size + 72, size, 0, 0))
        out.write(b"fmt " + struct.pack("<IHHIIHH", 16, 1, channels, rate, rate * 2, 2, 16))
        out.write(b"data" + b"\xff\xff\xff\xff")
        head = out.tell()
        out.seek(head + at)
        out.write(clip)
        out.truncate(head + size)
    start = at / (rate * 2)
    assert os.path.getsize(path) == head + size
    code, _, err, kib, secs = run(binary, "-i", path, "-ss", f"{start}", "-t", "4", "rf.m4a")
    print(f"RF64: {size >> 30} GiB file, exit {code}, peak {kib / 1024:.1f} MiB, {secs:.1f} s")
    assert code == 0, err
    assert kib < MEMORY_CEILING_KIB, kib
    write_wav("rf.small.wav", array.array("h", clip), channels, rate)
    convert("-i", "rf.small.wav", "rf.small.m4a")
    assert Path("rf.m4a").read_bytes() == Path("rf.small.m4a").read_bytes()
    print("  cut of the RF64 file equals the same sound in an ordinary WAV")
    for name in ("rf.m4a", "rf.small.wav", "rf.small.m4a"):
        os.remove(name)
    # The file says more sound than it holds: refused, nothing left.
    with open(path, "r+b") as f:
        f.truncate(head + at + len(clip) // 2)
    convert("-i", path, "-ss", f"{start}", "-t", "4", "rf.cut.m4a", reject=True)
    assert not os.path.exists("rf.cut.m4a")
    os.remove(path)


def speed():
    """Before and after on the same machine, for what both can do."""
    if not baseline:
        print("speed: set BMPEG_BASELINE to compare with another build")
        return
    samples = music(2, 44100 * 120, 44100, 1)
    write_wav("speed.wav", samples, 2, 44100)
    ffmpeg("-i", "speed.wav", "-c:a", "aac", "-b:a", "128k", "speed.f.m4a")
    jobs = [("speed.wav", "speed.out.m4a", ()), ("speed.wav", "speed.out.aac", ()),
            ("speed.f.m4a", "speed.out.wav", ()), ("speed.f.m4a", "speed.out.flac", ()),
            ("speed.f.m4a", "speed.out.aac", ("-c:a", "copy"))]
    print("speed (120 s stereo 44.1 kHz): seconds and peak MiB, baseline then new")
    for source, target, extra in jobs:
        row = []
        for program in (baseline, binary):
            if os.path.exists(target):
                os.remove(target)
            code, _, err, kib, secs = run(program, "-i", source, *extra, target)
            assert code == 0, (program, source, target, err)
            row.append((secs, kib / 1024, Path(target).read_bytes()))
        assert row[0][2] == row[1][2], (source, target, "output differs from the baseline")
        print(f"  {source} to {target}: {row[0][0]:.2f} s {row[0][1]:.0f} MiB, then "
              f"{row[1][0]:.2f} s {row[1][1]:.0f} MiB, same bytes")
    for name in ("speed.wav", "speed.f.m4a") + tuple(j[1] for j in jobs):
        if os.path.exists(name):
            os.remove(name)


def main():
    made = fixtures()
    encode_equality(made)
    decode_equality(made)
    copy_equality(made)
    against_ffmpeg(made)
    kinds_against_ffmpeg()
    refusals(made)
    speed()
    rf64()
    if os.environ.get("BMPEG_LONG", "1") != "0":
        long_files(made)
        long_aac_decode()
        long_wide_files()
    print("ok")


if __name__ == "__main__":
    binary = os.path.abspath(sys.argv[1])
    baseline = os.environ.get("BMPEG_BASELINE")
    baseline = os.path.abspath(baseline) if baseline else None
    with tempfile.TemporaryDirectory() as scratch:
        os.chdir(scratch)
        main()
