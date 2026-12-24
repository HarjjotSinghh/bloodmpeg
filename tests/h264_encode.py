"""Measure bmpeg's H.264 encoder against libx264 and check that what it writes decodes everywhere.

Usage: python3 tests/h264_encode.py /absolute/path/to/bmpeg [--report]

FFmpeg and libx264 are only the oracle here: the encoder under test never calls them. Clips are
made locally. Every clip is encoded by bmpeg and by x264 at four rate factors, and each stream is
decoded by FFmpeg with `-err_detect explode` to get its PSNR and SSIM. The Bjontegaard rate
difference of bmpeg against each x264 preset has a floor, so a change that makes the encoder
worse fails the suite: one set for the default settings with B pictures and CABAC against three x264
presets, and one for each `-preset` against the x264 preset of the same name. `--report` prints the
tables and applies no floors.
"""
import math
import os
import random
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

binary = Path(sys.argv[1]).resolve()
report_only = "--report" in sys.argv
WIDTH, HEIGHT, FRAMES, RATE = 320, 180, 36, 25
FACTORS = (17, 23, 29, 35)
# B pictures between anchors in the measured streams.
BFRAMES = "2"
# The entropy coder of the measured streams. CABAC is what a Main profile encoder is judged on.
CODER = "cabac"
PRESETS = ("ultrafast", "veryfast", "medium")
# bmpeg's mean rate difference from x264 at equal PSNR, in percent, may not exceed these. They
# sit a little above what the encoder measures, so only a real regression crosses them.
FLOORS = {"ultrafast": -20.0, "veryfast": 18.0, "medium": 35.0}
# The same for SSIM. SSIM is taken as -10 log10(1 - ssim) so that it spreads like PSNR.
SSIM_FLOORS = {"ultrafast": -30.0, "veryfast": 16.0, "medium": 33.0}
# The clips those floors were set on. The presets are judged on all clips.
DEFAULT_CLIPS = ("motion", "noise", "flat", "text")
# The same for `-preset` against the x264 preset of that name, over all clips.
PRESET_FLOORS = {"ultrafast": -12.0, "veryfast": -9.0, "medium": -2.0}
PRESET_SSIM_FLOORS = {"ultrafast": -19.0, "veryfast": -6.0, "medium": -0.5}


def run(*args, timeout=300, env=None):
    result = subprocess.run([str(a) for a in args], capture_output=True, timeout=timeout, env=env)
    assert result.returncode == 0, (args, result.returncode, result.stderr[-2000:])
    return result


def ffmpeg(*args):
    return run("ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-xerror", *args)


def bmpeg(*args):
    # FFmpeg must not be needed: the encoder runs without it on PATH.
    return run(binary, *args, env={**os.environ, "PATH": "/nonexistent"})


# --- clips -------------------------------------------------------------------------------------

def lavfi_clip(path, graph, extra=()):
    ffmpeg(*extra, "-filter_complex", graph, "-map", "[v]", "-frames:v", str(FRAMES),
           "-pix_fmt", "yuv420p", path)


def text_clip(path):
    """Dark glyph-like marks on a light page that scrolls up two rows per picture."""
    rng = random.Random(7)
    glyphs = [[[rng.random() < 0.45 for _ in range(5)] for _ in range(7)] for _ in range(48)]
    lines = []
    for _ in range(40):
        line = [rng.randrange(48) if rng.random() > 0.15 else None for _ in range(30)]
        lines.append(line)
    height = len(lines) * 18
    page = [bytearray([226] * WIDTH) for _ in range(height)]
    for n, line in enumerate(lines):
        for c, glyph in enumerate(line):
            if glyph is None:
                continue
            for gy in range(7):
                for gx in range(5):
                    if glyphs[glyph][gy][gx]:
                        for dy in range(2):
                            for dx in range(2):
                                page[n * 18 + 2 + gy * 2 + dy][8 + c * 10 + gx * 2 + dx] = 30
    out = bytearray(f"YUV4MPEG2 W{WIDTH} H{HEIGHT} F{RATE}:1 Ip A1:1 C420jpeg\n".encode())
    for f in range(FRAMES):
        out += b"FRAME\n"
        for y in range(HEIGHT):
            out += page[(f * 2 + y) % height]
        out += bytes([128]) * (WIDTH * HEIGHT // 2)
    Path(path).write_bytes(out)


def make_clips(folder):
    size = f"{WIDTH}x{HEIGHT}"
    clips = {}
    clips["motion"] = folder / "motion.y4m"
    lavfi_clip(clips["motion"], f"testsrc2=size={size}:rate={RATE},format=yuv420p[v]")
    clips["noise"] = folder / "noise.y4m"
    lavfi_clip(clips["noise"], f"gradients=size={size}:rate={RATE}:speed=0.03:seed=3,"
               "noise=alls=12:allf=t+u,format=yuv420p[v]")
    clips["flat"] = folder / "flat.y4m"
    # Flat background and a flat box, with a small textured patch that moves across them.
    lavfi_clip(clips["flat"],
               f"color=c=0x305070:size={size}:rate={RATE}[a];color=c=0xe0e0e0:size=72x54:rate={RATE}[b];"
               f"testsrc2=size=96x64:rate={RATE}[c];"
               "[a][b]overlay=x='10+t*5':y='20+10*sin(t)':eval=frame[d];"
               "[d][c]overlay=x='200-t*4':y='90+20*sin(t/3)':eval=frame,format=yuv420p[v]")
    clips["text"] = folder / "text.y4m"
    text_clip(clips["text"])
    # Fine detail that grows slowly, a moving camera over a grainy picture, and dots that come and
    # go without any motion to follow.
    clips["zoom"] = folder / "zoom.y4m"
    lavfi_clip(clips["zoom"], f"mandelbrot=size={size}:rate={RATE}:start_scale=0.3:end_scale=0.02:end_pts=400,format=yuv420p[v]")
    clips["pan"] = folder / "pan.y4m"
    lavfi_clip(clips["pan"], f"mandelbrot=size=960x540:rate={RATE}:start_scale=0.8,trim=end_frame=1,noise=alls=9:allf=p:all_seed=5,"
               f"zoompan=z='1.5+on/200':x='on*2.3':y='60+on*0.7':d={FRAMES}:s={size}:fps={RATE},format=yuv420p[v]")
    clips["life"] = folder / "life.y4m"
    lavfi_clip(clips["life"], f"life=size=80x45:rate={RATE}:mold=20:ratio=0.2:seed=9:death_color=0x404060:life_color=0xf0e0a0,"
               f"scale={size}:flags=bicubic,format=yuv420p[v]")
    return clips


# --- measuring ---------------------------------------------------------------------------------

def quality(stream, source):
    """PSNR (dB) and SSIM of an H.264 elementary stream against its source, decoded strictly. The
    stream is decoded to a file first, so that the pictures a stream with B pictures puts out in
    display order pair with the source by position and not by timestamps guessed from the stream."""
    decoded = Path(f"{stream}.yuv")
    run("ffmpeg", "-nostdin", "-hide_banner", "-err_detect", "explode", "-xerror", "-y",
        "-framerate", str(RATE), "-i", stream, "-fps_mode", "passthrough", "-pix_fmt", "yuv420p", "-f", "rawvideo", decoded)
    scores = {}
    for name in ("psnr", "ssim"):
        result = run("ffmpeg", "-nostdin", "-hide_banner", "-f", "rawvideo", "-pix_fmt", "yuv420p",
                     "-video_size", f"{WIDTH}x{HEIGHT}", "-framerate", str(RATE), "-i", decoded, "-i", source,
                     "-lavfi", f"[0:v][1:v]{name}", "-f", "null", "-")
        text = result.stderr.decode()
        if name == "psnr":
            scores[name] = float(re.search(r"average:([\d.]+|inf)", text).group(1))
        else:
            scores[name] = float(re.search(r"All:([\d.]+)", text).group(1))
    decoded.unlink()
    return scores


def encode_bmpeg(source, factor, stream, *extra):
    Path(stream).unlink(missing_ok=True)
    start = time.perf_counter()
    bmpeg("-i", source, "-crf", factor, *extra, "-f", "h264", stream)
    return time.perf_counter() - start


def encode_x264(source, preset, factor, stream):
    start = time.perf_counter()
    ffmpeg("-y", "-i", source, "-c:v", "libx264", "-preset", preset, "-crf", str(factor),
           "-threads", "1", "-f", "h264", stream)
    return time.perf_counter() - start


def curve(source, folder, name, encode):
    """The rate, PSNR and SSIM at every factor, and the seconds all of them took to encode."""
    points, seconds = [], 0.0
    for factor in FACTORS:
        stream = folder / f"{name}-{factor}.h264"
        seconds += encode(factor, stream)
        score = quality(stream, source)
        points.append((stream.stat().st_size * 8 * RATE / FRAMES, score["psnr"],
                       -10 * math.log10(max(1 - score["ssim"], 1e-6))))
    return points, seconds


def solve(matrix, vector):
    n = len(vector)
    rows = [row[:] + [vector[i]] for i, row in enumerate(matrix)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(rows[r][col]))
        rows[col], rows[pivot] = rows[pivot], rows[col]
        for r in range(n):
            if r != col:
                factor = rows[r][col] / rows[col][col]
                rows[r] = [a - factor * b for a, b in zip(rows[r], rows[col])]
    return [rows[i][n] / rows[i][i] for i in range(n)]


def bd_rate(reference, test, column):
    """Bjontegaard delta rate of `test` against `reference` in percent, from log rate against
    quality as cubics through four points each. Negative is better."""
    fits = []
    for points in (reference, test):
        xs = [p[column] for p in points]
        ys = [math.log(p[0]) for p in points]
        fits.append((solve([[x ** k for k in range(4)] for x in xs], ys), min(xs), max(xs)))
    low = max(fits[0][1], fits[1][1])
    high = min(fits[0][2], fits[1][2])
    if high <= low:
        return float("nan")

    def integral(coef):
        top = sum(c * high ** (k + 1) / (k + 1) for k, c in enumerate(coef))
        bottom = sum(c * low ** (k + 1) / (k + 1) for k, c in enumerate(coef))
        return top - bottom

    return (math.exp((integral(fits[1][0]) - integral(fits[0][0])) / (high - low)) - 1) * 100


def measure(folder, clips):
    """Two tables from (clip, x264 preset) to the rate differences by PSNR and SSIM and both curves: the
    default settings, and the preset of the same name."""
    default, same = {}, {}
    for name, source in clips.items():
        plain = None
        if name in DEFAULT_CLIPS:
            plain = curve(source, folder, f"{name}-bmpeg", lambda factor, stream: encode_bmpeg(
                source, factor, stream, "-bframes", BFRAMES, "-coder", CODER))
        for preset in PRESETS:
            other = curve(source, folder, f"{name}-{preset}",
                          lambda factor, stream: encode_x264(source, preset, factor, stream))
            mine = curve(source, folder, f"{name}-bmpeg-{preset}",
                         lambda factor, stream: encode_bmpeg(source, factor, stream, "-preset", preset))
            for table, test in ((default, plain), (same, mine)):
                if test:
                    table[(name, preset)] = (bd_rate(other[0], test[0], 1), bd_rate(other[0], test[0], 2), test, other)
    return default, same


def means(table, preset):
    rows = [v for (_, p), v in table.items() if p == preset]
    return tuple(sum(r[k] for r in rows) / len(rows) for k in (0, 1))


def show(title, table):
    print(f"{title}; seconds are for {len(FACTORS)} factors, x264 on one thread")
    print(f"{'clip':8} {'vs x264':10} {'BD-rate PSNR':>13} {'BD-rate SSIM':>13} {'bmpeg':>8} {'x264':>8}")
    for (name, preset), (psnr, ssim, mine, other) in table.items():
        print(f"{name:8} {preset:10} {psnr:+12.1f}% {ssim:+12.1f}% {mine[1]:7.2f}s {other[1]:7.2f}s")
    for preset in PRESETS:
        psnr, ssim = means(table, preset)
        print(f"{'mean':8} {preset:10} {psnr:+12.1f}% {ssim:+12.1f}%")


def check_floors(title, table, floors, ssim_floors):
    for preset in PRESETS:
        psnr, ssim = means(table, preset)
        # Written so that a difference that is not a number fails too.
        assert psnr <= floors[preset], f"{title}: PSNR BD-rate against {preset}: {psnr:.1f}% over {floors[preset]}%"
        assert ssim <= ssim_floors[preset], f"{title}: SSIM BD-rate against {preset}: {ssim:.1f}% over {ssim_floors[preset]}%"
    # Quality must rise steadily as the factor falls, on every clip.
    for (name, preset), (_, _, (mine, _), _) in table.items():
        sizes = [p[0] for p in mine]
        psnrs = [p[1] for p in mine]
        assert sizes == sorted(sizes, reverse=True), (title, name, preset, "size must fall as the factor rises", sizes)
        assert psnrs == sorted(psnrs, reverse=True), (title, name, preset, "PSNR must fall as the factor rises", psnrs)


# --- conformance -------------------------------------------------------------------------------

def y4m_frames(path):
    data = Path(path).read_bytes()
    frames, at = [], data.index(b"\n") + 1
    size = WIDTH * HEIGHT * 3 // 2
    while at < len(data):
        at = data.index(b"\n", at) + 1
        frames.append(data[at:at + size])
        at += size
    return frames


def check_decoding(folder, clips, *extra, label="crf"):
    """FFmpeg and bmpeg decode what bmpeg wrote to the same pixels, and FFmpeg finds no error."""
    for name, source in clips.items():
        mp4 = folder / f"{label}-{name}.mp4"
        bmpeg("-i", source, *extra, mp4)
        raw = ffmpeg("-err_detect", "explode", "-i", mp4, "-fps_mode", "passthrough",
                     "-f", "rawvideo", "-pix_fmt", "yuv420p", "-").stdout
        mine = folder / f"{label}-{name}-bmpeg.y4m"
        bmpeg("-i", mp4, mine)
        decoded = b"".join(y4m_frames(mine))
        assert len(raw) == FRAMES * WIDTH * HEIGHT * 3 // 2, (name, len(raw))
        assert decoded == raw, (label, name, "bmpeg and FFmpeg decode differently")
        # The size and the packet count match the source.
        info = run("ffprobe", "-v", "error", "-count_packets", "-show_entries",
                   "stream=nb_read_packets,codec_name,width,height", "-of", "csv=p=0", mp4)
        assert info.stdout.decode().strip().split(",") == ["h264", str(WIDTH), str(HEIGHT), str(FRAMES)], (name, info.stdout)
    print(f"PASS {label}: FFmpeg (-err_detect explode) and bmpeg decode alike on {len(clips)} clips")


def check_profiles(folder, clips):
    """Presets and profiles pick real features: the profile in the stream says what was used."""
    source = clips["flat"]
    for args, profile in ((("-preset", "ultrafast"), "Constrained Baseline"), (("-preset", "veryfast"), "High"),
                          (("-preset", "medium"), "High"), (("-preset", "slow"), "High"),
                          (("-preset", "veryfast", "-profile:v", "main"), "Main"),
                          (("-preset", "veryslow", "-profile:v", "main"), "Main"),
                          (("-preset", "slow", "-profile:v", "high"), "High"),
                          (("-preset", "medium", "-profile:v", "baseline"), "Constrained Baseline"),
                          (("-profile:v", "main", "-coder", "cabac"), "Main"),
                          (("-preset", "medium", "-coder", "cavlc", "-bframes", "0"), "Constrained Baseline")):
        mp4 = folder / "profile.mp4"
        mp4.unlink(missing_ok=True)
        bmpeg("-i", source, "-crf", "26", *args, mp4)
        info = run("ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=profile",
                   "-of", "csv=p=0", mp4)
        assert info.stdout.decode().strip() == profile, (args, info.stdout)
    print("PASS presets: profiles in the streams follow the preset and the profile cap")


def check_slices(folder):
    """A picture tall enough for several slices has all of them in one packet of every container, in the
    right order in time, and the stream does not depend on the number of threads."""
    count, width, height = 14, 208, 640
    source = folder / "tall.y4m"
    ffmpeg("-f", "lavfi", "-i", f"testsrc2=size={width}x{height}:rate={RATE}", "-frames:v", str(count), "-pix_fmt", "yuv420p", source)
    plain = ffmpeg("-i", source, "-f", "rawvideo", "-pix_fmt", "yuv420p", "-").stdout
    args = ("-i", source, "-crf", "20", "-preset", "medium")
    streams = set()
    for threads in ("1", "2", "4"):
        path = folder / f"tall-{threads}.h264"
        run(binary, *args, "-f", "h264", path, env={**os.environ, "PATH": "/nonexistent", "BLOOD_THREADS": threads})
        streams.add(path.read_bytes())
    assert len(streams) == 1, "the stream depends on the number of threads"
    stream = streams.pop()
    # The first bit after the NAL header is set when the slice starts at macroblock 0: a new picture.
    pictures = []
    for kind, first in re.findall(b"\0\0\1([\x01\x21\x41\x61\x25\x45\x65])(.)", stream, re.DOTALL):
        if first[0] & 0x80:
            pictures.append((kind[0] & 31, 0))
        pictures[-1] = (pictures[-1][0], pictures[-1][1] + 1)
    slices = sum(n for _, n in pictures)
    assert len(pictures) == count, (pictures, "pictures")
    assert pictures[0][0] == 5 and pictures[0][1] > 1, (pictures, "the key picture has one slice")
    assert any(kind == 1 and n > 1 for kind, n in pictures), (pictures, "no later picture has several slices")
    reference = None
    for name in ("tall-1.h264", "tall.mp4", "tall.mkv", "tall.mov", "tall.ts"):
        path = folder / name
        if not path.exists():
            bmpeg(*args, "-c:v", "h264", path)
        raw = ffmpeg("-err_detect", "explode", "-i", path, "-fps_mode", "passthrough",
                     "-f", "rawvideo", "-pix_fmt", "yuv420p", "-").stdout
        assert len(raw) == len(plain), (name, len(raw), len(plain))
        size = len(plain) // count
        for n in range(count):
            # A picture out of its place in time is far from its source.
            pair = zip(raw[n * size:(n + 1) * size:97], plain[n * size:(n + 1) * size:97])
            errors = [(a - b) ** 2 for a, b in pair]
            assert sum(errors) / len(errors) < 12, (name, n, sum(errors) / len(errors))
        if name.endswith((".h264", ".mp4", ".mkv", ".mov")):
            reference = reference or raw
            assert raw == reference, (name, "decodes to other pictures")
        if name.endswith(".h264"):
            continue
        listed = run("ffprobe", "-v", "error", "-show_entries", "packet=pts_time,dts_time", "-of", "csv=p=0", path).stdout.decode().split()
        times = [line.strip(",").split(",") for line in listed]
        assert len(times) == count, (name, len(times), "packets")
        shown = sorted(float(t[0]) for t in times)
        for n, t in enumerate(shown):
            assert abs(t - shown[0] - n / RATE) < 0.0015, (name, n, t)
        if name.endswith((".mp4", ".mov", ".ts")):
            coded = [float(t[1]) for t in times]
            assert all(a < b for a, b in zip(coded, coded[1:])), (name, "decoding times", coded)
            assert all(float(t[1]) <= float(t[0]) + 1e-6 for t in times), (name, "shown before decoded", times)
    print(f"PASS slices: {slices} slices in {count} pictures, alike on 1, 2 and 4 threads and in five containers")


def check_level(folder):
    """The level covers the picture rate, as x264's does."""
    source = folder / "fast.y4m"
    ffmpeg("-f", "lavfi", "-i", "color=c=gray:size=1920x1080:rate=120", "-frames:v", "2", "-pix_fmt", "yuv420p", source)
    for args, level in ((("-preset", "ultrafast"), "51"), (("-preset", "veryfast"), "51")):
        mp4 = folder / f"fast{args[1]}.mp4"
        bmpeg("-i", source, "-crf", "30", *args, mp4)
        info = run("ffprobe", "-v", "error", "-show_entries", "stream=level", "-of", "csv=p=0", mp4)
        assert info.stdout.decode().strip() == level, (args, info.stdout)
    print("PASS level: 1080p at 120 pictures per second is level 5.1")


def packet_bits(path):
    """The bits of each packet, in decoding order."""
    listed = run("ffprobe", "-v", "error", "-show_entries", "packet=size", "-of", "csv=p=0", path).stdout.decode().split()
    return [int(line.strip(",")) * 8 for line in listed]


def lowest(bits, rate, size):
    """How empty a decoder buffer gets that starts 90 % full and fills at `rate`, as a part of `size`."""
    full, least = size * 0.9, size
    for b in bits:
        full -= b
        least = min(least, full)
        full = min(full + rate / RATE, size)
    return least / size


def hard_clip(folder):
    """A still scene, then noise that costs far more, then motion: what rate control finds hard."""
    path = folder / "hard.y4m"
    size = f"{WIDTH}x{HEIGHT}"
    ffmpeg("-filter_complex",
           f"color=c=0x305070:size={size}:rate={RATE},trim=end_frame=60[a];"
           f"testsrc2=size={size}:rate={RATE},noise=alls=20:allf=t+u:all_seed=2,trim=end_frame=40[b];"
           f"mandelbrot=size={size}:rate={RATE}:start_scale=0.3:end_scale=0.05:end_pts=300,trim=end_frame=80,format=yuv420p[c];"
           "[a]format=yuv420p[a1];[b]format=yuv420p[b1];[a1][b1][c]concat=n=3[v]",
           "-map", "[v]", "-pix_fmt", "yuv420p", path)
    return path, 180


def check_rate(folder, clips):
    """Bitrates, decoder buffers and two passes hold what they promise, and FFmpeg decodes the result."""
    hard, count = hard_clip(folder)
    made = 0

    def encode(source, *args, threads="4"):
        nonlocal made
        made += 1
        path = folder / f"rate-{made}.mp4"
        run(binary, "-i", source, *args, path, env={**os.environ, "PATH": "/nonexistent", "BLOOD_THREADS": threads})
        ffmpeg("-err_detect", "explode", "-i", path, "-f", "null", "-")
        return path

    for args, rate, size in ((("-b:v", "400k", "-maxrate", "400k", "-bufsize", "400k"), 4e5, 4e5),
                             (("-b:v", "400k", "-bufsize", "200k", "-preset", "veryfast"), 4e5, 2e5),
                             (("-b:v", "300k", "-maxrate", "600k", "-bufsize", "600k", "-preset", "medium"), 6e5, 6e5),
                             (("-crf", "20", "-maxrate", "500k", "-bufsize", "1M", "-preset", "medium"), 5e5, 1e6),
                             (("-crf", "20", "-maxrate", "500k", "-bufsize", "500k", "-preset", "ultrafast"), 5e5, 5e5)):
        bits = packet_bits(encode(hard, *args))
        assert len(bits) == count, (args, len(bits))
        least = lowest(bits, rate, size)
        assert least >= 0, (args, "the buffer runs empty", least)
    # Without the limits the same clip empties the buffer, so the check above can fail.
    assert lowest(packet_bits(encode(hard, "-crf", "20", "-preset", "medium")), 5e5, 5e5) < 0
    print("PASS buffer: five limits hold on a clip with still, noisy and moving scenes")

    log = folder / "two"
    gains = []
    for name, source in (("hard", hard), ("zoom", clips["zoom"]), ("motion", clips["motion"]), ("life", clips["life"]), ("text", clips["text"])):
        target = 250000
        plan = ("-b:v", str(target), "-preset", "medium", "-passlogfile", log)
        encode(source, *plan, "-pass", "1")
        text = Path(f"{log}-0.log").read_bytes()
        one = encode(source, *plan[:4])
        two = encode(source, *plan, "-pass", "2")
        again = encode(source, *plan, "-pass", "2", threads="1")
        assert two.read_bytes() == again.read_bytes(), "the second pass depends on the number of threads"
        assert Path(f"{log}-0.log").read_bytes() == text, "the second pass changed the log"
        rates = [sum(b) * RATE / len(b) for b in (packet_bits(one), packet_bits(two))]
        if name == "text":
            # A still picture is nearly all in its key picture and cannot use the whole rate. x264 stops at 60 % of it.
            assert rates[0] < rates[1] < target, (name, "two passes", rates)
        else:
            assert abs(rates[1] / target - 1) < 0.05, (name, "two passes", rates)
        gains.append(f"{name} {rates[0] / target - 1:+.1%} then {rates[1] / target - 1:+.1%}")
    print(f"PASS two passes: rate against the target with one and two passes: {', '.join(gains)}")

    source = clips["motion"]
    good = Path(f"{log}-0.log").read_bytes()
    other = folder / "other-0.log"
    two = ("-b:v", "300k", "-pass", "2", "-passlogfile", folder / "other")
    refused = [("-maxrate", "1M"), ("-crf", "23", "-maxrate", "1M"), ("-crf", "23", "-bufsize", "1M"),
               ("-qp", "23", "-maxrate", "1M", "-bufsize", "1M"), ("-b:v", "1M", "-pass", "3"), ("-b:v", "1M", "-pass", "0"),
               ("-crf", "23", "-pass", "1"), ("-b:v", "1M", "-passlogfile", "x"), ("-b:v", "1M", "-pass", "1", "-pass", "1"),
               ("-b:v", "1M", "-bufsize", "1M", "-coder", "cavlc"), ("-b:v", "1M", "-bufsize", "1M", "-profile:v", "baseline"),
               ("-c:v", "ffv1", "-maxrate", "1M", "-bufsize", "1M"), ("-b:v", "1M", "-pass", "2", "-passlogfile", folder / "missing")]
    logs = [b"", b"\n", b"\xff\xfe\x00", good.split(b"\n")[0] + b"\n", good.replace(b"320x180", b"322x180"), good + b"x\n",
            good + b"-1\n", good + b"99999999999999999999999\n", good + b"9000000000000000\n"]
    for args, text in [(a, None) for a in refused] + [(two, t) for t in logs]:
        if text is not None:
            other.write_bytes(text)
        result = subprocess.run([str(a) for a in (binary, "-i", source, *args, folder / "refused.mp4")],
                                capture_output=True, env={**os.environ, "PATH": "/nonexistent"})
        assert result.returncode != 0 and b"bmpeg:" in result.stderr, (args, text and text[-60:], result.stderr)
        assert not (folder / "refused.mp4").exists(), args
    # A log of another clip of the same size plans badly but is no error.
    other.write_bytes(good.split(b"\n")[0] + b"\n0\n1125899906842624\n")
    encode(source, *two)
    print(f"PASS rate refusals: {len(refused)} bad options and {len(logs)} bad logs")


def check_refusals(folder, clips):
    source = clips["motion"]
    for args in (("-crf", "52"), ("-crf", "23", "-qp", "20"), ("-crf", "23", "-b:v", "1M"),
                 ("-crf", "x"), ("-crf", "23", "-bframes", "4"), ("-crf", "23", "-bframes", "1", "-b:v", "1M"),
                 ("-bframes", "1", "-qp", "0"), ("-crf", "23", "-coder", "arith"), ("-qp", "0", "-coder", "cabac"),
                 ("-preset", "turbo"), ("-profile:v", "extended"), ("-profile:v", "baseline", "-coder", "cabac"),
                 ("-profile:v", "baseline", "-bframes", "2"), ("-preset", "medium", "-c:v", "h264_videotoolbox"), ("-crf", "23", "-bframes", "1", "-f", "mpegts")):
        result = subprocess.run([binary, "-i", source, *args, folder / "refused.mp4"],
                                capture_output=True, env={**os.environ, "PATH": "/nonexistent"})
        assert result.returncode != 0 and b"bmpeg:" in result.stderr, (args, result.stderr)
    print("PASS refusals: out-of-range and conflicting -crf options are rejected")


def main():
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        clips = make_clips(folder)
        check_refusals(folder, clips)
        check_decoding(folder, clips, "-crf", "23")
        for between in ("1", "3"):
            check_decoding(folder, clips, "-crf", "23", "-bframes", between, label=f"crf-b{between}")
        # CABAC: pictures of every kind, a quantizer so low that macroblocks fall back to raw samples,
        # a fixed quantizer with short GOPs, and a bitrate target.
        check_decoding(folder, clips, "-crf", "23", "-coder", "cabac", label="cabac")
        check_decoding(folder, clips, "-crf", "23", "-bframes", "2", "-coder", "cabac", label="cabac-b2")
        check_decoding(folder, clips, "-crf", "3", "-bframes", "3", "-coder", "cabac", label="cabac-low")
        check_decoding(folder, clips, "-qp", "30", "-g", "7", "-coder", "cabac", label="cabac-qp")
        check_decoding(folder, clips, "-b:v", "300k", "-coder", "cabac", label="cabac-rate")
        for preset in ("ultrafast", "veryfast", "fast", "medium", "slow", "veryslow"):
            check_decoding(folder, clips, "-crf", "23", "-preset", preset, label=f"preset-{preset}")
        check_decoding(folder, clips, "-preset", "medium", label="preset-qp")
        # The rate-distortion coder with the lowest quantizers, short GOPs and one or no B picture.
        check_decoding(folder, clips, "-crf", "1", "-preset", "medium", label="preset-low")
        check_decoding(folder, clips, "-qp", "2", "-g", "5", "-preset", "slow", "-bframes", "1", label="preset-short")
        check_decoding(folder, clips, "-crf", "30", "-preset", "medium", "-bframes", "0", "-profile:v", "main", label="preset-main")
        check_profiles(folder, clips)
        check_slices(folder)
        check_level(folder)
        check_rate(folder, clips)
        default, same = measure(folder, clips)
        show("Default settings with B pictures and CABAC", default)
        show("The preset of the same name", same)
        if not report_only:
            check_floors("default", default, FLOORS, SSIM_FLOORS)
            check_floors("preset", same, PRESET_FLOORS, PRESET_SSIM_FLOORS)
    print("PASS H.264 encoder against x264")


if __name__ == "__main__":
    main()
