"""Exercise the installed CLI with FFmpeg available only to the test harness."""
import array
import json
import math
import os
import platform
import select
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

binary = Path(sys.argv[1]).resolve()
suites = Path(__file__).resolve().parent
failed = []

if platform.machine() not in ("x86_64", "AMD64"):
    # Use the portable FFmpeg path on ARM. The picture tests check x86-specific
    # rounding separately where bmpeg preserves it on every architecture.
    plain = tempfile.TemporaryDirectory()
    wrapper = Path(plain.name, "ffmpeg")
    wrapper.write_text(f'#!/bin/sh\nexec "{shutil.which("ffmpeg")}" -cpuflags 0 "$@"\n')
    wrapper.chmod(0o755)
    os.environ["PATH"] = f"{plain.name}{os.pathsep}{os.environ['PATH']}"


def suite(name):
    """Runs one test file. A failure does not stop the others, so one run shows every failure."""
    if subprocess.run([sys.executable, suites / name, binary]).returncode:
        print("FAIL", name, flush=True)
        failed.append(name)


def command(*args):
    return subprocess.check_output(args, timeout=45)


def ffmpeg(*args):
    return command("ffmpeg", "-nostdin", "-v", "error", "-xerror", *args)


def convert(*args, reject=False):
    result = subprocess.run([binary, *args], env={**os.environ, "PATH": "/nonexistent"},
                            capture_output=True, timeout=45)
    assert result.returncode == int(reject), (args, result.returncode, result.stderr)
    if reject:
        assert b"bmpeg:" in result.stderr, result.stderr


def probe(path):
    data = command("ffprobe", "-v", "error", "-of", "json", "-show_entries",
                   "stream=width,height,pix_fmt,codec_name:packet=pts_time", path)
    info = json.loads(data)
    return info["streams"], [p["pts_time"] for p in info["packets"]]


def pixels(path, filters="null"):
    return ffmpeg("-i", path, "-vf", filters, "-fps_mode", "passthrough", "-f", "rawvideo", "-")


def video():
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x96:rate=30000/1001",
           "-frames:v", "75", "test input.y4m")
    ffmpeg("-i", "test input.y4m", "-c:v", "ffv1", "-level", "3", "-g", "1",
           "-slices", "4", "-coder", "range_def", "-slicecrc", "1", "reference.mkv")
    _, timestamps = probe("reference.mkv")
    assert len(timestamps) == 75
    for index, (source, spec, reference, width, height) in enumerate([
        ("test input.y4m", "hflip", "hflip", 160, 96),
        ("reference.mkv", "crop=128:80:8:4,vflip,scale=256:160:flags=neighbor",
         "crop=128:80:8:4,vflip,scale=256:160:flags=neighbor", 256, 160),
        ("0.mkv", "hflip", "hflip", 160, 96),
        ("reference.mkv", "gray", "lutyuv=u=128:v=128", 160, 96),
        ("reference.mkv", "negate", "negate", 160, 96),
    ]):
        target = f"{index}.mkv"
        convert("-i", source, "-vf", spec, "-c:v", "ffv1", target)
        streams, pts = probe(target)
        assert streams == [dict(width=width, height=height, pix_fmt="yuv420p", codec_name="ffv1")]
        assert pts == timestamps, (source, pts[:5], timestamps[:5])
        assert pixels(target) == pixels(source, reference), spec
    assert pixels("2.mkv") == pixels("test input.y4m")
    print("PASS 5 video pipelines, 75 frames each, every plane and timestamp")


def h264():
    for name, size, params, options, spec in [
        ("intra", "160x96", "keyint=1:no-deblock=1", [], ""),
        ("motion", "318x174", "keyint=12:deblock=-3,2", ["-movflags", "+faststart"], ""),
        ("filtered", "160x90", "keyint=8:aud=1", ["-vf", r"select=not(eq(mod(n\,5)\,2))",
                                                "-fps_mode", "vfr"], "hflip,vflip"),
    ]:
        source, target = name + ".mp4", name + ".mkv"
        ffmpeg("-f", "lavfi", "-i", f"testsrc2=size={size}:rate=30000/1001",
               "-frames:v", "36", "-c:v", "libx264", "-profile:v", "baseline",
               "-x264-params", "ref=1:threads=1:" + params, *options, source)
        types = command("ffprobe", "-v", "error", "-show_entries", "frame=pict_type",
                        "-of", "csv=p=0", source).splitlines()
        assert (b"P" in types) == (name != "intra"), name
        convert("-i", source, *(["-vf", spec] if spec else []), "-c:v", "ffv1", target)
        streams, pts = probe(target)
        w, h = map(int, size.split("x"))
        assert streams == [dict(width=w, height=h, pix_fmt="yuv420p", codec_name="ffv1")]
        _, original = probe(source)
        assert len(pts) == len(original) == 36
        assert all(abs(float(a) - float(b)) <= .000501 for a, b in zip(pts, original)), name
        assert pixels(target) == pixels(source, spec or "null"), name
    print("PASS 108 H.264 frames including I/P, coded padding, filters and variable timestamps")


def packets(path, selector):
    data = command("ffprobe", "-v", "error", "-select_streams", selector,
                   "-show_entries", "packet=pts_time,size,data_hash", "-show_data_hash",
                   "sha256", "-of", "json", path)
    return json.loads(data)["packets"]


def advanced():
    cases = [
        ("baseline", "ref=5", False),
        ("main", "ref=3:bframes=3:direct=spatial", True),
        ("high", "ref=4:bframes=3:direct=temporal", True),
        ("high", "ref=3:bframes=2:cabac=0:b-pyramid=none", False),
        ("high", "ref=3:bframes=3:weightp=2", True),
    ]
    for i, (profile, params, audio_track) in enumerate(cases):
        source, target = f"av{i}.mp4", f"av{i}.mkv"
        rate = 44100 if i == 1 else 48000
        layout, channels = ("mono", 1) if i == 1 else ("stereo", 2)
        audio_in = ["-f", "lavfi", "-i", f"anullsrc=r={rate}:cl={layout}:d=2", "-c:a", "aac"]
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=318x174:rate=25:duration=2",
               *(audio_in if audio_track else []), "-c:v", "libx264", "-profile:v", profile,
               "-x264-params", "threads=1:keyint=24:" + params, "-movflags", "+faststart", source)
        original = [float(p["pts_time"]) for p in packets(source, "v")]
        if profile != "baseline":
            assert original != sorted(original), "fixture needs reordered pictures"
        spec = "hflip" if i == 4 else ""
        convert("-i", source, *(["-vf", spec] if spec else []), "-c:v", "ffv1", target)
        displayed = [float(p["pts_time"]) for p in packets(target, "v")]
        assert len(original) == 50 and sorted(original) == displayed, profile
        assert pixels(target) == pixels(source, spec or "null"), (profile, params)
        if audio_track:
            before, after = packets(source, "a"), packets(target, "a")
            assert before and [p["data_hash"] for p in before] == [p["data_hash"] for p in after]
            for a, b in zip(before, after):
                assert abs(float(a["pts_time"]) - float(b["pts_time"])) <= .0011, (a, b)
            pcm = ffmpeg("-i", target, "-map", "0:a", "-f", "s16le", "-")
            assert len(pcm) == rate * channels * 2 * 2, (rate, len(pcm))
    print("PASS 250 frames across Baseline/Main/High, reordered B pictures, multi-ref, AAC payloads and timing")


def mp4_errors():
    for name, params in [("slices", "ref=1:slices=2"), ("constrained", "constrained-intra=1")]:
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x96:rate=25", "-frames:v", "8",
               "-c:v", "libx264", "-profile:v", "high", "-x264-params", params, name + ".mp4")
    ffmpeg("-i", "motion.mp4", "-i", "1.wav", "-map", "0:v", "-map", "1:a", "-map", "1:a",
           "-c:v", "copy", "-c:a", "aac", "tracks.mp4")
    ffmpeg("-i", "motion.mp4", "-i", "1.wav", "-c:v", "copy", "-c:a", "alac", "alac.mp4")
    # Keep every container byte intact except the end of the final slice in faststart mdat.
    data = bytearray(Path("motion.mp4").read_bytes())
    data[-12:] = bytes(12)
    Path("broken.mp4").write_bytes(data)
    for name in ["constrained", "slices"]:
        convert("-i", name + ".mp4", "-c:v", "ffv1", name + ".mkv")
        assert pixels(name + ".mkv") == pixels(name + ".mp4"), name
    convert("-i", "alac.mp4", "-c:v", "ffv1", "alac.mkv")
    assert pixels("alac.mkv") == pixels("alac.mp4")
    assert [s["codec_name"] for s in probe("alac.mkv")[0]] == ["ffv1", "aac"]
    convert("-i", "broken.mp4", "bad.mkv", reject=True)
    assert not Path("bad.mkv").exists()
    for source in ["alac.mp4", "tracks.mp4"]:
        target = "video-" + source
        convert("-i", source, "-an", "-c:v", "copy", target)
        verify_copy(source, target, "v")
        assert not packets(target, "a")
    print("PASS several slices, constrained intra, ALAC sound, unwanted audio tracks and damaged video")


def audio():
    for channels in [1, 2]:
        source = f"{channels}.wav"
        coded = f"{channels}.flac"
        target = f"back{channels}.wav"
        with wave.open(source, "wb") as f:
            f.setparams((channels, 2, 44100, 0, "NONE", ""))
            f.writeframes(bytes(4410 * channels * 2))
        convert("-i", source, coded)
        convert("-i", coded, target)
        for path in [coded, target]:
            assert ffmpeg("-i", path, "-f", "s16le", "-") == bytes(4410 * channels * 2)
        with wave.open(target, "rb") as f:
            assert f.getparams()[:4] == (channels, 2, 44100, 4410)
    print("PASS mono and stereo WAV to FLAC to WAV")



def verify_copy(source, target, selector):
    before, after = packets(source, selector), packets(target, selector)
    assert before and [p["data_hash"] for p in before] == [p["data_hash"] for p in after], target
    for a, b in zip(before, after):
        assert abs(float(a["pts_time"]) - float(b["pts_time"])) <= .0011, (target, a, b)


def mp4():
    for i, (source, vf) in enumerate([
        ("test input.y4m", ""), ("filtered.mp4", "hflip"), ("av1.mkv", "vflip"),
        ("av2.mp4", "crop=302:160:8:4,hflip"), ("av4.mkv", ""),
    ]):
        output = f"encode{i}.mp4"
        convert("-i", source, *(["-vf", vf] if vf else []), "-c:v", "h264", "-qp", "0", "-movflags", "+faststart", output)
        data = Path(output).read_bytes()
        assert 0 < data.index(b"moov") < data.index(b"mdat")
        assert probe(output)[0][0]["codec_name"] == "h264"
        frames = pixels(output)
        assert frames == pixels(source, vf or "null"), output
        if not source.endswith("y4m"):
            before = sorted(float(p["pts_time"]) for p in packets(source, "v"))
            after = [float(p["pts_time"]) for p in packets(output, "v")]
            assert len(before) == len(after) and max(abs(a-b) for a, b in zip(before, after)) < .0011
        # Decode our new bitstream in Blood too, including cropped macroblocks and IDR resets.
        restored = f"decode{i}.mkv"
        convert("-i", output, "-c:v", "ffv1", restored)
        assert pixels(restored) == frames
        if i >= 2:
            verify_copy(source, output, "a")
            verify_copy(output, restored, "a")
    for source in ["av2.mp4", "filtered.mp4"]:
        output = "copy-" + source
        convert("-i", source, "-c", "copy", output)
        verify_copy(source, output, "v")
        assert pixels(source) == pixels(output)
    verify_copy("av2.mp4", "copy-av2.mp4", "a")
    convert("-i", "av2.mp4", "-c:v", "copy", "-an", "silent.mp4")
    verify_copy("av2.mp4", "silent.mp4", "v")
    assert not packets("silent.mp4", "a")
    convert("-i", "silent.mp4", "-i", "av1.mp4", "-map", "0:v", "-map", "1:a", "-c", "copy", "joined.mp4")
    verify_copy("silent.mp4", "joined.mp4", "v")
    verify_copy("av1.mp4", "joined.mp4", "a")
    convert("-i", "av2.mp4", "-c:v", "copy", "annex.h264")
    assert pixels("annex.h264") == pixels("av2.mp4")
    convert("-i", "test input.y4m", "-qp", "0", "lossless.h264")
    assert pixels("lossless.h264") == pixels("test input.y4m")
    print("PASS H.264 encoding, MP4 timing, dual-input muxing, Annex B and packet copy")


def quantized():
    original = pixels("test input.y4m")
    results = []
    for qp in (20, 23, 35):
        output = f"q{qp}.mp4"
        convert("-i", "test input.y4m", *([] if qp == 23 else ["-qp", str(qp)]), output)
        decoded = pixels(output)
        assert len(original) == len(decoded)
        # Check every picture. Prediction drift can be invisible on the first frames.
        stride = 160 * 96 * 3 // 2
        errors = [sum((a-b)**2 for a, b in zip(original[i:i+stride], decoded[i:i+stride])) / stride
                  for i in range(0, len(original), stride)]
        assert max(errors) < (65 if qp <= 23 else 650), (qp, max(errors))
        error = sum(errors) / len(errors)
        psnr = 10 * math.log10(255**2 / error)
        results.append((Path(output).stat().st_size, psnr))
        convert("-i", output, "-c:v", "ffv1", output + ".mkv")
        assert pixels(output + ".mkv") == decoded
    assert results[2][0] < results[1][0] < results[0][0] < len(original), results
    assert results[0][1] > results[1][1] > results[2][1] > 20 and results[0][1] > 30, results
    print("PASS H.264 QP 20/23/35 size and PSNR", results)


def aac():
    for i in (1, 2):
        source = f"av{i}.mp4"
        m4a = f"track{i}.m4a"
        convert("-i", source, "-vn", "-c:a", "copy", m4a)
        verify_copy(source, m4a, "a")
        for path in [source, m4a, f"av{i}.mkv"]:
            convert("-i", path, "-vn", "-c:a", "pcm_s16le", path + ".wav")
            with wave.open(path + ".wav", "rb") as wav:
                rate = 44100 if i == 1 else 48000
                assert wav.getparams()[:4] == (i, 2, rate, 2 * rate)
                assert not any(wav.readframes(wav.getnframes()))
    # Numeric test vectors with isolated impulses and unequal channel values exercise
    # channel order, signs, transient windows and overlap. Never play the fixtures.
    for channels, rate in [(1, 32000), (2, 48000), (2, 44100)]:
        base = f"data{channels}-{rate}"
        pcm = bytearray(rate * 2 * channels)
        for pos in (500, 501, 1024, 4095, 4096, 8000, 17008, rate - 600):
            for ch in range(channels):
                struct.pack_into("<h", pcm, (pos * channels + ch) * 2, -12000 if ch else 18000)
        Path(base + ".bin").write_bytes(pcm)
        ffmpeg("-f", "s16le", "-ar", str(rate), "-ac", str(channels), "-i", base + ".bin",
               "-c:a", "aac", "-aac_pns", "1" if rate == 44100 else "0", "-b:a", "96k", base + ".m4a")
        convert("-i", base + ".m4a", "-c", "copy", base + ".aac")
        convert("-i", base + ".aac", "-c:a", "copy", base + "-copy.m4a")
        for source in [base + ".m4a", base + ".aac"]:
            convert("-i", source, source + ".wav")
            convert("-i", source, source + ".flac")
            out = ffmpeg("-i", source + ".wav", "-f", "s16le", "-")
            assert out == ffmpeg("-i", source + ".flac", "-f", "s16le", "-")
            expected = ffmpeg("-i", source, "-f", "s16le", "-")
            if source.endswith(".m4a"):
                assert len(out) == len(pcm)
                expected = expected[:len(pcm)]  # FFmpeg includes partial final frame padding.
            else:
                assert expected == ffmpeg("-i", base + "-copy.m4a", "-f", "s16le", "-")
            assert len(out) == len(expected)
            samples, reference = array.array("h", out), array.array("h", expected)
            peak = max(abs(x-y) for x, y in zip(samples, reference))
            assert max(reference) > 1000 and peak <= 2, (source, peak)
    # A different video codec should not prevent extraction of a supported track.
    ffmpeg("-i", "av2.mp4", "-c:v", "mpeg4", "-c:a", "copy", "other.mp4")
    convert("-i", "other.mp4", "-vn", "other.wav")
    assert Path("other.wav").read_bytes() == Path("av2.mp4.wav").read_bytes()
    # Test AAC via both the new MP4 muxer and the FFV1/AAC Matroska path.
    convert("-i", "av2.mp4", "-i", "data2-44100.m4a", "-c", "copy", "replace.mp4")
    convert("-i", "replace.mp4", "-vf", "vflip", "-c:v", "ffv1", "with-audio.mkv")
    convert("-i", "with-audio.mkv", "-qp", "23", "roundtrip.mp4")
    for path in ["replace.mp4", "with-audio.mkv", "roundtrip.mp4"]:
        verify_copy("data2-44100.m4a", path, "a")
        convert("-i", path, "-map", "0:a", path + ".wav")
        assert Path(path + ".wav").read_bytes() == Path("data2-44100.m4a.wav").read_bytes()
    print("PASS AAC-LC extraction, trimmed WAV/FLAC, M4A and ADTS, sample error <= 2")


def encode_audio():
    # Input is the numeric impulse vector from aac(), with no listening step.
    for channels, rate in [(1, 32000), (2, 44100), (2, 48000)]:
        name = f"enc{channels}-{rate}"
        data = Path(f"data{channels}-{rate}.bin").read_bytes()
        with wave.open(name + ".wav", "wb") as f:
            f.setparams((channels, 2, rate, 0, "NONE", ""))
            f.writeframes(data)
        convert("-i", name + ".wav", name + ".flac")
        for ext in (".wav", ".flac"):
            source = name + ext
            track = source + ".m4a"
            convert("-i", source, "-c:a", "aac", "-b:a", "96k", track)
            convert("-i", track, track + ".wav")
            decoded = ffmpeg("-i", track, "-f", "s16le", "-")[:len(data)]
            own = ffmpeg("-i", track + ".wav", "-f", "s16le", "-")
            assert len(own) == len(decoded) == len(data)
            reference = array.array("h", decoded)
            assert max(abs(x-y) for x,y in zip(reference, array.array("h", own))) <= 2
            # Preserve channel assignment and sample-accurate placement through the priming edit.
            for ch in range(channels):
                channel = reference[ch::channels]
                assert max(abs(x) for x in channel) > 1000
                assert channel[8000] * (-1 if ch else 1) > 1000, (track, ch, channel[8000])
        convert("-i", name + ".wav", "-b:a", "96k", name + ".aac")
        assert len(ffmpeg("-i", name + ".aac", "-f", "s16le", "-")) >= len(data)
    convert("-i", "av2.mp4", "-i", "enc2-44100.wav", "-c:v", "copy", "-b:a", "96k", "newaudio.mp4")
    verify_copy("av2.mp4", "newaudio.mp4", "v")
    verify_copy("enc2-44100.wav.m4a", "newaudio.mp4", "a")
    convert("-i", "newaudio.mp4", "-c:v", "copy", "-c:a", "aac", "-b:a", "128k", "reencoded.mp4")
    verify_copy("newaudio.mp4", "reencoded.mp4", "v")
    convert("-i", "reencoded.mp4", "-vn", "reencoded.wav")
    with wave.open("reencoded.wav", "rb") as f:
        assert f.getparams()[:4] == (2, 2, 44100, 44100)
    for rate, count in [(7350, 1), (8000, 1024), (96000, 2049)]:
        name = f"trim-{rate}"
        with wave.open(name + ".wav", "wb") as f:
            f.setparams((1, 2, rate, 0, "NONE", ""))
            f.writeframes(bytes(count * 2))
        convert("-i", name + ".wav", name + ".m4a")
        convert("-i", name + ".m4a", name + "-decoded.wav")
        with wave.open(name + "-decoded.wav", "rb") as f:
            assert f.getparams()[:4] == (1, 2, rate, count)
            assert f.readframes(count) == bytes(count * 2)
    convert("-i", "trim-8000.wav", "-b:a", "64k", "too-high.m4a", reject=True)
    assert not Path("too-high.m4a").exists()
    print("PASS native AAC-LC from PCM, FLAC and AAC, channel order, delay and padding")


def streaming():
    # Require actual output before EOF. Fragmented input splits the header,
    # frame marker and pixel payload, including the final byte of a full picture.
    width, height = 64, 48
    header = b"YUV4MPEG2 W64 H48 F25:1 Ip C420jpeg\n"
    frame = b"FRAME\n" + bytes([128]) * (width * height * 3 // 2)
    for fmt, marker in [("h264", b"\0\0\0\1"), ("mp4", b"ftyp"), ("mpegts", b"G")]:
        cmd = [binary, "-f", "yuv4mpegpipe", "-i", "pipe:0", "-f", fmt, "pipe:1"]
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env={"PATH": "/nonexistent"}, bufsize=0) as child:
            try:
                for part in [header[:6], header[6:], frame[:3], frame[3:-1], frame[-1:]]:
                    child.stdin.write(part)
                ready, _, _ = select.select([child.stdout], [], [], 5)
                assert ready, (fmt, "output waited for EOF")
                start = os.read(child.stdout.fileno(), 8192)
                assert marker in start, (fmt, start[:20])
                rest, err = child.communicate(frame * 9, timeout=10)
                assert child.returncode == 0, (fmt, err)
            finally:
                if child.poll() is None:
                    child.kill()
        output = "pipe." + fmt
        Path(output).write_bytes(start + rest)
        assert pixels(output) == frame[6:] * 10
    bad = subprocess.run([binary, "-i", "-", "-f", "mp4", "-"], input=header + frame[:-1],
                         capture_output=True, timeout=5, env={"PATH": "/nonexistent"})
    assert bad.returncode == 1 and not bad.stdout and b"truncated" in bad.stderr
    convert("-i", "av2.mp4", "-qp", "0", "-movflags", "+empty_moov", "frag.mp4")
    assert b"moof" in Path("frag.mp4").read_bytes()
    assert pixels("frag.mp4") == pixels("av2.mp4")
    verify_copy("av2.mp4", "frag.mp4", "a")
    convert("-i", "av2.mp4", "-c", "copy", "-movflags", "+empty_moov", "bfrag.mp4")
    verify_copy("av2.mp4", "bfrag.mp4", "v")
    verify_copy("av2.mp4", "bfrag.mp4", "a")
    assert pixels("bfrag.mp4") == pixels("av2.mp4")
    Path("short.y4m").write_bytes(header + frame)
    convert("-i", "short.y4m", "-i", "av2.mp4", "-movflags", "+empty_moov", "longaudio.mp4")
    verify_copy("av2.mp4", "longaudio.mp4", "a")
    assert pixels("longaudio.mp4") == frame[6:]
    convert("-i", "av2.mp4", "-c", "copy", "transport.ts")
    assert pixels("transport.ts") == pixels("av2.mp4")
    def offset(path):
        v = min(float(p["pts_time"]) for p in packets(path, "v"))
        return v - float(packets(path, "a")[0]["pts_time"])
    assert abs(offset("transport.ts") - offset("av2.mp4")) < .0011
    # At one fps the B-picture reorder delay exceeds the TS clock lead.
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x96:rate=1:duration=8",
           "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=8", "-c:a", "aac",
           "-c:v", "libx264", "-bf", "3", "-b_strategy", "0", "-g", "4", "slow.mp4")
    convert("-i", "slow.mp4", "-c", "copy", "slow.ts")
    assert pixels("slow.ts") == pixels("slow.mp4")
    assert abs(offset("slow.ts") - offset("slow.mp4")) < .0011
    assert len(packets("slow.ts", "a")) == len(packets("slow.mp4", "a"))
    convert("-i", "av2.mp4", "-g", "25", "-hls_time", "1", "show.m3u8")
    manifest = Path("show.m3u8").read_text()
    parts = [line for line in manifest.splitlines() if line.endswith(".ts")]
    assert len(parts) == 2 and "#EXT-X-ENDLIST" in manifest, manifest
    assert all(len(pixels(f)) == 25 * 318 * 174 * 3 // 2 for f in parts)
    assert pixels("show.m3u8") == b"".join(pixels(f) for f in parts)
    assert len(packets("show.m3u8", "a")) == len(packets("av2.mp4", "a"))
    # A client can open the first complete segment while input remains open.
    playlist = Path("live.m3u8")
    with subprocess.Popen([binary, "-i", "-", "-hls_time", "1", playlist],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          env={"PATH": "/nonexistent"}) as child:
        try:
            child.stdin.write(header + frame * 26)
            child.stdin.flush()
            deadline = time.monotonic() + 5
            while not playlist.exists() and child.poll() is None and time.monotonic() < deadline:
                time.sleep(.02)
            assert playlist.exists() and child.poll() is None
            first = playlist.read_text()
            assert "#EXT-X-ENDLIST" not in first and "live-00000.ts" in first
            assert pixels("live-00000.ts") == frame[6:] * 25
            out, err = child.communicate(frame * 24, timeout=10)
            assert child.returncode == 0 and not out, err
        finally:
            if child.poll() is None:
                child.kill()
    final = playlist.read_text()
    assert final.startswith(first) and final.endswith("#EXT-X-ENDLIST\n")
    assert pixels("live.m3u8") == frame[6:] * 50
    Path("taken-00000.ts").write_bytes(b"keep")
    convert("-i", "av2.mp4", "taken.m3u8", reject=True)
    assert Path("taken-00000.ts").read_bytes() == b"keep" and not Path("taken.m3u8").exists()
    print("PASS live pipes before EOF, fragmented MP4, MPEG-TS and standalone HLS segments")


def rate_control():
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=5", "rates.y4m")
    sizes = []
    for target in (250, 700):
        path = f"rate{target}.mp4"
        convert("-i", "rates.y4m", "-b:v", f"{target}k", "-g", "25", path)
        video = packets(path, "v")
        rate = sum(int(p["size"]) for p in video) * 8 / 5000
        sizes.append(round(rate))
        assert len(video) == 125 and .65 * target < rate < 1.35 * target, (target, rate)
        keys = command("ffprobe", "-v", "error", "-select_streams", "v", "-show_entries",
                       "packet=flags", "-of", "json", path)
        assert [i for i, x in enumerate(json.loads(keys)["packets"]) if "K" in x["flags"]] == list(range(0, 125, 25))
        convert("-i", path, "-c:v", "ffv1", path + ".mkv")
        assert pixels(path) == pixels(path + ".mkv")
    assert sizes[1] > sizes[0]
    print("PASS native H.264 average bitrate and GOP", sizes, "kb/s")


def hardware():
    # Hardware availability is a host capability. Run this explicitly on a supported Mac.
    convert("-hwaccel", "videotoolbox", "-i", "av2.mp4", "-qp", "0", "vtdecode.mp4")
    assert pixels("vtdecode.mp4") == pixels("av2.mp4")
    convert("-hwaccel", "videotoolbox", "-i", "av2.mp4", "-vf", "hflip,scale=320:180",
            "-c:v", "h264_videotoolbox", "-b:v", "1.5M", "-g", "25", "vthw.mp4")
    verify_copy("av2.mp4", "vthw.mp4", "a")
    decoded = pixels("vthw.mp4")
    expected = pixels("av2.mp4", "hflip,scale=320:180:flags=neighbor")
    assert len(decoded) == len(expected) == 50 * 320 * 180 * 3 // 2
    assert sum(abs(a - b) for a,b in zip(decoded, expected)) / len(decoded) < 15
    # Use different source and target audio, so accidentally copying the
    # original 48 kHz AAC track cannot satisfy the combined pipeline test.
    convert("-hwaccel", "videotoolbox", "-i", "av2.mp4", "-i", "enc2-44100.wav",
            "-c:v", "h264_videotoolbox", "-b:v", "1M", "-g", "25",
            "-c:a", "aac", "-b:a", "96k", "-hls_time", "1", "hardware.m3u8")
    assert len(pixels("hardware.m3u8")) == 50 * 318 * 174 * 3 // 2
    pcm = ffmpeg("-i", "hardware.m3u8", "-map", "0:a", "-f", "s16le", "-")
    assert pcm and pcm == ffmpeg("-i", "enc2-44100.aac", "-f", "s16le", "-")
    print("PASS hardware transcode, filtering, AAC copy and native AAC in HLS")


def opus_mp4():
    # FFmpeg's native Opus encoder requires experimental compliance. bmpeg uses
    # the same encoder for both accepted names, so compare decoded audio.
    for n, opts in enumerate([("-c:a", "libopus"), ("-c:a", "opus", "-strict", "-2"),
                              ("-strict", "experimental", "-c:a", "opus")]):
        args = ["-i", "av2.mp4", *opts]
        ref, out = f"ref-opus{n}.mp4", f"opus{n}.mp4"
        ffmpeg(*args, ref)
        convert(*args, out)
        assert probe(out)[0] == probe(ref)[0], opts
        assert [s["codec_name"] for s in probe(out)[0]] == ["h264", "opus"]
        assert len(packets(out, "v")) == len(packets(ref, "v")) == 50
        pcm = lambda path: ffmpeg("-i", path, "-map", "0:a", "-f", "s16le", "-")
        assert pcm(out) == pcm(ref) == bytes(48000 * 2 * 2 * 2), opts
    print("PASS MP4 Opus encoder selection and decoded duration")


def incompatible():
    for args in [
        ("-b:v", "0", "bad.mp4"), ("-b:v", "2M", "-qp", "18", "bad.mp4"),
        ("-b:v", "1M", "-c:v", "copy", "bad.mp4"), ("-g", "256", "bad.mp4"),
        ("-c:a", "copy", "-b:a", "128k", "bad.m4a"), ("-b:a", "96k", "-an", "bad.mp4"),
        ("-b:v", "18446744073709551615M", "bad.mp4"), ("-b:v", "oops", "bad.mp4"),
        ("-hwaccel", "videotoolbox", "-c:v", "copy", "bad.mp4"),
        ("-c:v", "copy", "bad.wav"), ("-map", "1:a", "bad.m4a"), ("-map", "0:v", "-vn", "bad.mp4"),
        ("-vf", "vflip", "-c:v", "copy", "bad.mp4"), ("-qp", "52", "bad.mp4"),
        ("-c:v", "ffv1", "-qp", "23", "bad.mkv"), ("-vn", "-an", "bad.wav"), ("-c", "copy", "bad.wav"),
        ("-c:v", "theora", "bad.mp4"), ("-c:a", "opus", "bad.mp4"), ("-vf", "hflip", "bad.m4a"),
        ("-i", "av1.mp4", "-an", "bad.mp4"),
    ]:
        convert("-i", "av2.mp4", *args, reject=True)
        assert not Path(args[-1]).exists()
    convert("-i", "motion.mp4", "-vn", "bad.wav", reject=True)
    Path("broken.aac").write_bytes(Path("data1-32000.aac").read_bytes()[:-1])
    convert("-i", "broken.aac", "bad.wav", reject=True)
    assert not Path("bad.wav").exists()
    print("PASS invalid codec combinations, missing audio and damaged ADTS")


def errors():
    sentinel = Path("keep.mkv")
    sentinel.write_bytes(b"existing")
    convert("-i", "reference.mkv", sentinel, reject=True)
    assert sentinel.read_bytes() == b"existing"
    for source, target in [("reference.mkv", "bad.mkv"), ("test input.y4m", "bad.mkv"),
                           ("intra.mp4", "bad.mkv"), ("1.wav", "bad.flac"), ("2.flac", "bad.wav")]:
        broken = Path("short" + Path(source).suffix)
        broken.write_bytes(Path(source).read_bytes()[:-1])
        convert("-i", broken, target, reject=True)
        assert not Path(target).exists()
    for spec in ["dance", "crop=32:32:1:0", "scale=99:0", "crop=32:16:18446744073709551615:0"]:
        convert("-i", "reference.mkv", "-vf", spec, "bad.mkv", reject=True)
        assert not Path("bad.mkv").exists()
    convert("-i", "1.wav", "-vf", "gray", "bad.flac", reject=True)
    ffmpeg("-i", "reference.mkv", "-i", "1.wav", "-c", "copy", "two-tracks.mkv")
    convert("-i", "two-tracks.mkv", "bad.mkv", reject=True)
    assert not Path("bad.mkv").exists()
    convert("-i", "missing.mkv", "bad.mkv", reject=True)
    convert(reject=True)
    print("PASS no overwrite, malformed inputs, invalid arguments and missing files")


def timeline():
    suite("timeline.py")


def workflows():
    suite("workflows.py")
    suite("subtitle_lrc.py")


def audio_expansion():
    suite("audio_expansion.py")


def new_video():
    suite("new_video.py")


def mixing():
    suite("mixing.py")


def live_hls():
    suite("live_hls.py")


def large_mkv():
    suite("large_mkv.py")


def webm_audio():
    suite("webm_audio.py")


def encode_next():
    suite("encode_next.py")


def hls_master():
    suite("hls_master.py")


def multi_input():
    suite("multi_input.py")


def long_audio():
    suite("long_audio.py")


def large_cuts():
    suite("large_cuts.py")


def hevc_mp4():
    suite("hevc_mp4.py")


def mp4_edits():
    suite("mp4_edits.py")


def mp4_tracks():
    suite("mp4_tracks.py")


def hevc_decode():
    suite("hevc_decode.py")


def filters():
    suite("filters.py")
    suite("scale_range.py")


def graphs():
    suite("graphs.py")


def xfade():
    suite("xfade.py")


def more_filters():
    suite("more_filters.py")
    suite("pixel_filters.py")
    suite("show_info.py")
    suite("sources.py")
    suite("sound_sources.py")
    suite("sound_layouts.py")


def rate_filters():
    suite("rate_filters.py")
    suite("framestep.py")


def measure_filters():
    suite("bbox.py")
    suite("measure_filters.py")


def interlace():
    suite("interlace.py")


def graph_text():
    suite("graph_text.py")


def sound_graphs():
    suite("sound_graphs.py")


def graph_sound_in():
    suite("graph_sound_in.py")


def hevc_inter():
    suite("hevc_inter.py")


def hevc_main10():
    suite("hevc_main10.py")


def h264_streams():
    suite("h264_streams.py")


def h264_interlaced():
    suite("h264_interlaced.py")


def mov():
    suite("mov.py")


def mov_output():
    suite("mov_output.py")


def fragmented_input():
    suite("fragmented_input.py")


def edit_cuts():
    suite("edit_cuts.py")


def ts_input():
    suite("ts_input.py")


def av1_decode():
    suite("av1_decode.py")


def vp9_decode():
    suite("vp9_decode.py")


def mkv_codecs():
    suite("mkv_codecs.py")


def large_ts():
    suite("large_ts.py")


def hls_fmp4():
    suite("hls_fmp4.py")


def dash():
    suite("dash.py")


def net_streams():
    suite("net_streams.py")
    suite("srt_streams.py")
    suite("srt_receive.py")
    suite("srt_listener.py")
    suite("rtmp.py")
    suite("rtsp.py")
    suite("rtsp_media_types.py")
    suite("rtsp_user_agent.py")
    suite("rtsp_prefer_tcp.py")
    suite("rtsp_control_urls.py")
    suite("rtsp_reorder_size.py")
    suite("rtsp_max_delay.py")
    suite("rtsp_auth.py")


def mkv_subtitles():
    suite("mkv_subtitles.py")
    suite("mkv_keep.py")
    suite("mkv_sound.py")
    suite("sound_mux.py")
    suite("webm_sound.py")
    suite("subs_tracks.py")
    suite("mov_finish.py")
    suite("partial_files.py")


def audio_formats():
    suite("audio_formats.py")


def he_aac():
    suite("he_aac.py")


def ac3():
    suite("ac3.py")
    suite("ac3_encode.py")


def mp2():
    suite("mp2.py")


def alac():
    suite("alac.py")


def vorbis():
    suite("vorbis.py")
    suite("vorbis_encode.py")


def audio_filters():
    suite("audio_filters.py")


def audio_dynamics():
    suite("audio_dynamics.py")


def timing_filters():
    suite("timing_filters.py")


def h264_encode():
    suite("h264_encode.py")


def hevc_encode():
    suite("hevc_encode.py")


def images():
    suite("images.py")
    suite("qoi.py")
    suite("tiff_output.py")


def flv():
    suite("flv.py")


def gif_input():
    suite("gif_input.py")


def palette_gif():
    suite("palette_gif.py")


def webp():
    suite("webp.py")


def vp8_decode():
    suite("vp8_decode.py")


def ogv():
    suite("ogv.py")


def avi():
    suite("avi.py")


def mjpeg():
    suite("mjpeg.py")


def mpeg2():
    suite("mpeg2.py")


def mpeg4():
    suite("mpeg4.py")


def prores():
    suite("prores.py")


def prores_encode():
    suite("prores_encode.py")


def mpeg4_encode():
    suite("mpeg4_encode.py")


def mpeg2_encode():
    suite("mpeg2_encode.py")


def draw_text():
    suite("draw_text.py")


def ass_subtitles():
    suite("ass_subtitles.py")


def cli_options():
    suite("cli_options.py")
    suite("everyday_options.py")
    suite("file_size.py")


def null_output():
    suite("null_output.py")
    suite("md5_output.py")


def mp3_decode():
    suite("mp3_decode.py")


def opus_decode():
    suite("opus_decode.py")


def stream_choice():
    suite("stream_choice.py")


def made_tags():
    suite("made_tags.py")
    suite("ffmetadata.py")


def raw_sound():
    suite("raw_sound.py")
    suite("au.py")
    suite("aiff.py")


def colour_tags():
    suite("colour_tags.py")


def raw_video():
    suite("raw_video.py")


def ffprobe_output():
    suite("ffprobe_output.py")
    suite("ffprobe_payload.py")


def sound_copies():
    suite("sound_copies.py")
    suite("packet_copy.py")
    suite("tee.py")


def joins():
    suite("joins.py")
    suite("slideshows.py")


def sound_tags():
    suite("sound_tags.py")


def raw_pixels():
    suite("raw_pixels.py")
    suite("raw_yvyu.py")
    suite("raw_pam.py")
    suite("raw_pbm.py")
    suite("raw_mono.py")
    suite("raw_mono_pnm.py")
    suite("raw_argb.py")
    suite("raw_gbrp.py")
    suite("raw_rgb0.py")
    suite("raw_rgb48.py")
    suite("raw_rgba64.py")
    suite("raw_gray8.py")
    suite("raw_gray16.py")
    suite("raw_ya16.py")
    suite("raw_ya8.py")
    suite("raw_wide_pnm_out.py")
    suite("raw_wide_roundtrip.py")
    suite("raw_pnm_wide.py")
    suite("raw_png16.py")
    suite("raw_png16_out.py")


def segments():
    suite("segments.py")


with tempfile.TemporaryDirectory() as tmp:
    os.chdir(tmp)
    video()
    h264()
    advanced()
    audio()
    mp4_errors()
    mp4()
    quantized()
    aac()
    encode_audio()
    streaming()
    rate_control()
    if os.environ.get("BMPEG_TEST_VT") == "1":
        hardware()
    incompatible()
    opus_mp4()
    errors()
    timeline()
    workflows()
    audio_expansion()
    mixing()
    live_hls()
    large_mkv()
    hls_master()
    multi_input()
    long_audio()
    large_cuts()
    hevc_mp4()
    mp4_edits()
    mp4_tracks()
    hevc_decode()
    filters()
    graphs()
    xfade()
    more_filters()
    rate_filters()
    measure_filters()
    interlace()
    graph_text()
    graph_sound_in()
    sound_graphs()
    hevc_inter()
    hevc_main10()
    h264_streams()
    h264_interlaced()
    mov()
    mov_output()
    fragmented_input()
    edit_cuts()
    ts_input()
    mkv_codecs()
    av1_decode()
    vp9_decode()
    large_ts()
    hls_fmp4()
    dash()
    net_streams()
    mkv_subtitles()
    audio_formats()
    he_aac()
    ac3()
    mp2()
    alac()
    vorbis()
    audio_filters()
    audio_dynamics()
    timing_filters()
    h264_encode()
    hevc_encode()
    images()
    flv()
    gif_input()
    palette_gif()
    webp()
    vp8_decode()
    ogv()
    avi()
    mjpeg()
    mpeg2()
    mpeg4()
    prores()
    prores_encode()
    mpeg4_encode()
    mpeg2_encode()
    draw_text()
    ass_subtitles()
    cli_options()
    null_output()
    mp3_decode()
    opus_decode()
    ffprobe_output()
    joins()
    raw_pixels()
    segments()
    sound_copies()
    stream_choice()
    made_tags()
    sound_tags()
    raw_sound()
    colour_tags()
    raw_video()
    if os.environ.get("BMPEG_TEST_CODECS") == "1":
        new_video()
        webm_audio()
        encode_next()

if failed:
    sys.exit(f"{len(failed)} test files failed: {', '.join(failed)}")
