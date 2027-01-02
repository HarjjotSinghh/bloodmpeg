"""Compare native keyframe schedules with FFmpeg. Run with an absolute bmpeg path."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import old_tools as t

binary = str(Path(sys.argv[1]).resolve())
work = tempfile.TemporaryDirectory(prefix="bmpeg-options-")
os.chdir(work.name)
checks = 0


def ff(*args):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *args], check=True, timeout=30)


def packets(path):
    data = subprocess.check_output(["ffprobe", "-v", "error", "-show_packets", "-select_streams",
                                    "v", "-of", "json", path], timeout=10)
    return sorted((float(p["pts_time"]), "K" in p["flags"]) for p in json.loads(data)["packets"])


def run(*args, refusal=None):
    global checks
    result = subprocess.run([binary, "-y", *args], capture_output=True, timeout=30,
                            env={**os.environ, "PATH": "/nonexistent"})
    if refusal:
        assert result.returncode and refusal.encode() in result.stderr, (args, result.stderr)
    else:
        assert result.returncode == 0, (args, result.stderr)
    checks += 1
    return result


ff("-f", "lavfi", "-i", "testsrc2=s=64x64:r=4:d=4", "-pix_fmt", "yuv420p", "a.y4m")
for codec in ("libx264", "libx265"):
    base = ["-i", "a.y4m", "-c:v", codec]
    for spec in ("0,1.5,3", "expr:gte(t,n_forced*1)", "expr:eq(mod(n,5),0)"):
        args = [*base, "-force_key_frames", spec]
        ff(*args, "ref.mp4")
        run(*args, "out.mp4")
        assert packets("out.mp4") == packets("ref.mp4"), (args, packets("out.mp4"), packets("ref.mp4"))
    for bound, value in (("-qmin", "44"), ("-qmax", "12")):
        args = [*base, "-crf", "26", bound, value]
        ff(*args, "ref.mp4")
        run(*args, "out.mp4")
        assert len(packets("out.mp4")) == len(packets("ref.mp4")) == 16
        if bound == "-qmin":
            coarse = Path("out.mp4").stat().st_size
        else:
            assert Path("out.mp4").stat().st_size > coarse
run("-i", "a.y4m", "-qmax", "52", "bad.mp4", refusal="-qmax")
run("-i", "a.y4m", "-force_key_frames", "expr:bad(t)", "bad.mp4", refusal="-force_key_frames")

def report(data):
    return dict(line.split("=", 1) for line in data.decode().splitlines() if "=" in line)


args = ["-i", "a.y4m", "-c:v", "libx264", "-bf", "0"]
ff("-progress", "oracle.txt", *args, "ref.mp4")
oracle = report(Path("oracle.txt").read_bytes())
for dest in ("-", "pipe:1", "pipe:2", "status.txt"):
    result = run("-progress", dest, "-benchmark", *args, "out.mp4")
    assert b"bench: utime=" in result.stderr and b" stime=" in result.stderr and b" rtime=" in result.stderr
    data = result.stderr if dest == "pipe:2" else result.stdout
    status = report(Path(dest).read_bytes() if dest == "status.txt" else data)
    assert int(status["total_size"]) == Path("out.mp4").stat().st_size
    for key in ("frame", "out_time_us", "out_time_ms", "out_time", "progress"):
        assert status[key] == oracle[key], (key, status, oracle)
    for key in ("fps", "stream_0_0_q", "bitrate", "speed", "dup_frames", "drop_frames"):
        assert status[key]
run("-progress", "a.y4m", *args, "bad.mp4", refusal="-progress")

# FFmpeg reports a stream quality only for video. Audio-only jobs still
# report elapsed media time and the actual size of the output file.
ff("-f", "lavfi", "-i", "sine=r=48000:d=1", "tone.wav")
for suffix in ("wav", "flac", "m4a", "mp3", "opus", "ogg"):
    args = ["-i", "tone.wav"]
    ff("-progress", f"oracle-{suffix}.txt", *args, f"ref.{suffix}")
    oracle = report(Path(f"oracle-{suffix}.txt").read_bytes())
    status = report(run("-progress", "-", *args, f"out.{suffix}").stdout)
    assert int(status["total_size"]) == Path(f"out.{suffix}").stat().st_size
    for key in ("frame", "fps", "out_time_us", "out_time_ms", "out_time", "progress"):
        assert status.get(key) == oracle.get(key), (suffix, key, status, oracle)
    assert not any(key.endswith("_q") for key in status), (suffix, status)

ff("-i", "a.y4m", "-c:v", "libx264", "-g", "5", "-sc_threshold", "0", "keys.mp4")
# Numbered PNG output accepts VFR without a selection filter too. Check the
# order and content of every picture against FFmpeg's decoded source planes.
vfr = ["-i", "keys.mp4", "-fps_mode", "vfr"]
ff(*vfr, "oracle-%03d.png")
run(*vfr, "picture-%03d.png")
expected = t.rgb601(t.planes("keys.mp4", "yuv420p"), 64, 64)
assert len(expected) == 16 * 64 * 64 * 3
t.check_rgb601(expected, t.planes("oracle-%03d.png", "rgb24"))
assert t.planes("picture-%03d.png", "rgb24") == expected
run("-i", "keys.mp4", "-r", "30", "-fps_mode", "vfr", "bad-%03d.png", refusal="contradict")
assert not list(Path(".").glob("bad-*.png"))

ff("-f", "lavfi", "-i", "color=black:s=64x64:r=4:d=1", "-f", "lavfi", "-i",
   "color=white:s=64x64:r=4:d=1", "-filter_complex", "concat=n=2:v=1:a=0", "cut.mp4")
for name, spec, count in (("keys", r"select=eq(pict_type\,I)", 4), ("cut", "select='gt(scene,0.4)'", 1)):
    args = ["-i", name + ".mp4", "-vf", spec]
    ff(*args, "-fps_mode", "vfr", name + "-ref%d.png")
    assert len(list(Path(".").glob(name + "-ref*.png"))) == count
    for mode in ("-vsync", "-fps_mode"):
        run(*args, mode, "vfr", name + mode + "%d.png")
        assert len(list(Path(".").glob(name + mode + "*.png"))) == count

ff("-i", "keys.mp4", "-f", "lavfi", "-i", "sine=d=4", "-c:v", "copy",
   "-metadata:s:a:0", "language=eng", "eng.mp4")
args = ["-i", "eng.mp4", "-map", "0:m:language:eng", "-c", "copy"]
ff(*args, "ref.mp4")
run(*args, "out.mp4")
assert not packets("out.mp4")
for path in ("ref.mp4", "out.mp4"):
    info = subprocess.check_output(["ffprobe", "-v", "error", "-show_streams", "-of", "json", path])
    streams = json.loads(info)["streams"]
    assert len(streams) == 1 and streams[0]["tags"]["language"] == "eng"
run("-i", "eng.mp4", "-map", "0:m:language:fra", "-c", "copy", "bad.mp4", refusal="-map")

def streams_of(path):
    return json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-show_streams",
                                               "-of", "json", path]))["streams"]


for opts in (["-tag:v", "avc1"], ["-video_track_timescale", "90000"],
             ["-disposition:a:0", "0"], ["-disposition:a:0", "forced"], ["-disposition:v:0", "default"]):
    args = ["-i", "eng.mp4", "-c", "copy", *opts]
    ff(*args, "ref.mp4")
    run(*args, "out.mp4")
    for ref, out in zip(streams_of("ref.mp4"), streams_of("out.mp4"), strict=True):
        for key in ("time_base", "codec_tag_string", "nb_frames"):
            assert out[key] == ref[key], (opts, key, out[key], ref[key])
        assert out["disposition"]["default"] == ref["disposition"]["default"], opts
        assert out["disposition"]["forced"] == ref["disposition"]["forced"], opts
for opts in (["-display_rotation", "90"], ["-itsoffset", "1"]):
    args = [*opts, "-i", "keys.mp4", "-c", "copy"]
    ff(*args, "ref.mp4")
    run(*args, "out.mp4")
    assert packets("out.mp4") == packets("ref.mp4"), opts
    if opts[0] == "-display_rotation":
        assert streams_of("out.mp4")[0]["side_data_list"][0]["rotation"] == 90
ff("-i", "a.y4m", "-bf", "0", "-g", "4", "plain.mp4")
for mode in ("auto", "disabled", "make_zero", "make_non_negative", "1"):
    args = ["-ss", "1.5", "-i", "plain.mp4", "-t", "1", "-c", "copy", "-avoid_negative_ts", mode]
    ff(*args, "ref.mp4")
    run(*args, "out.mp4")
    assert packets("out.mp4") == packets("ref.mp4"), (mode, packets("out.mp4"), packets("ref.mp4"))
run("-i", "keys.mp4", "-c", "copy", "-tag:v", "hev1", "bad.mp4", refusal="-tag:v")

for ext in ("mov", "mp4"):
    args = ["-i", "plain.mp4", "-c", "copy", "-aspect", "4:3", "-timecode", "01:00:00:00"]
    ff(*args, "ref." + ext)
    run(*args, "out." + ext)
    ref = streams_of("ref." + ext)
    out = streams_of("out." + ext)
    assert out[0]["display_aspect_ratio"] == ref[0]["display_aspect_ratio"] == "4:3"
    assert out[1]["tags"]["timecode"] == ref[1]["tags"]["timecode"] == "01:00:00:0"

for q in ("2", "8"):
    args = ["-i", "eng.mp4", "-vn", "-q:a", q]
    ff(*args, "ref.mp3")
    run(*args, "out.mp3")
    assert b"Xing" in Path("out.mp3").read_bytes()[:2048]
    # Quality belongs to the audio encoder even when a separate job copies video.
    maps = ["-map", "0:v:0", "-map", "0:a:0"] if q == "8" else []
    mux = ["-i", "eng.mp4", *maps, "-c:v", "copy", "-c:a", "libmp3lame", "-q:a", q]
    ff(*mux, "ref-vbr.mkv")
    run(*mux, "out-vbr.mkv")
    def hashes(path, kind):
        data = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", kind,
                                        "-show_packets", "-show_data_hash", "md5",
                                        "-show_entries", "packet=data_hash", "-of", "json", path], timeout=10)
        return [p["data_hash"] for p in json.loads(data)["packets"]]
    assert hashes("out-vbr.mkv", "v") == hashes("ref-vbr.mkv", "v") != []
    assert hashes("out-vbr.mkv", "a") == hashes("out.mp3", "a") != []
    assert streams_of("out-vbr.mkv")[1]["codec_name"] == streams_of("ref-vbr.mkv")[1]["codec_name"] == "mp3"
    def samples(path):
        return len(subprocess.check_output(["ffmpeg", "-v", "error", "-i", path, "-f", "s16le", "-"]))
    assert samples("ref.mp3") == samples("out.mp3")
    if q == "2":
        fine = Path("out.mp3").stat().st_size
    else:
        assert fine > Path("out.mp3").stat().st_size
run("-i", "eng.mp4", "-vn", "-q:a", "10", "bad.mp3", refusal="-q:a")

args = ["-r", "10", "-i", "plain.mp4", "-an", "-bf", "0"]
ff(*args, "ref.mp4")
run(*args, "out.mp4")
assert [p[0] for p in packets("ref.mp4")] == [p[0] for p in packets("out.mp4")]

ff("-f", "lavfi", "-i", "sine=d=1", "tone.wav")
for spec in ("async=1", "async=1000", "first_pts=0", "async=1:first_pts=0"):
    args = ["-i", "tone.wav", "-af", "aresample=" + spec]
    ff(*args, "ref.wav")
    run(*args, "out.wav")
    def pcm(path):
        return subprocess.check_output(["ffmpeg", "-v", "error", "-i", path, "-f", "s16le", "-"])
    assert pcm("tone.wav") == pcm("ref.wav") == pcm("out.wav")
print(f"{checks} cases passed")
