"""Exercise the installed CLI with FFmpeg available only to the test harness."""
import array
import json
import math
import struct
import os
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

binary = Path(sys.argv[1]).resolve()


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
        ("reference.mkv", "crop=128:80:8:4,vflip,scale=256:160",
         "crop=128:80:8:4,vflip,scale=256:160:flags=neighbor", 256, 160),
        ("0.mkv", "hflip", "hflip", 160, 96),
        ("reference.mkv", "gray", "lutyuv=u=128:v=128", 160, 96),
        ("reference.mkv", "negate", "negate", 160, 96),
    ]):
        target = f"{index}.mkv"
        convert("-i", source, "-vf", spec, target)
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
        convert("-i", source, *(["-vf", spec] if spec else []), target)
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
        convert("-i", source, *(["-vf", spec] if spec else []), target)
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
    for name in ["constrained", "slices", "tracks", "alac", "broken"]:
        convert("-i", name + ".mp4", "bad.mkv", reject=True)
        assert not Path("bad.mkv").exists()
    for source in ["alac.mp4", "tracks.mp4"]:
        target = "video-" + source
        convert("-i", source, "-an", "-c:v", "copy", target)
        verify_copy(source, target, "v")
        assert not packets(target, "a")
    print("PASS unsupported prediction, slices, unwanted audio tracks and damaged video")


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
        convert("-i", output, restored)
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
        convert("-i", output, output + ".mkv")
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
    convert("-i", "replace.mp4", "-vf", "vflip", "with-audio.mkv")
    convert("-i", "with-audio.mkv", "-qp", "23", "roundtrip.mp4")
    for path in ["replace.mp4", "with-audio.mkv", "roundtrip.mp4"]:
        verify_copy("data2-44100.m4a", path, "a")
        convert("-i", path, "-map", "0:a", path + ".wav")
        assert Path(path + ".wav").read_bytes() == Path("data2-44100.m4a.wav").read_bytes()
    print("PASS AAC-LC extraction, trimmed WAV/FLAC, M4A and ADTS, sample error <= 2")


def incompatible():
    for args in [
        ("-c:v", "copy", "bad.wav"), ("-map", "1:a", "bad.m4a"), ("-map", "0:v", "-vn", "bad.mp4"),
        ("-vf", "vflip", "-c:v", "copy", "bad.mp4"), ("-qp", "52", "bad.mp4"),
        ("-qp", "23", "bad.mkv"), ("-vn", "-an", "bad.wav"), ("-c", "copy", "bad.wav"),
        ("-c:v", "hevc", "bad.mp4"), ("-c:a", "aac", "bad.mp4"), ("-vf", "hflip", "bad.m4a"),
        ("-c", "copy", "bad.mkv"), ("-i", "av1.mp4", "-an", "bad.mp4"),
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
    incompatible()
    errors()
