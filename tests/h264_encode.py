"""Measure bmpeg's H.264 encoder against libx264 and check that what it writes decodes everywhere.

Usage: python3 tests/h264_encode.py /absolute/path/to/bmpeg [--report]

FFmpeg and libx264 are only the oracle here: the encoder under test never calls them. Clips are
made locally. Every clip is encoded by bmpeg and by x264 at four rate factors, and each stream is
decoded by FFmpeg with `-err_detect explode` to get its PSNR and SSIM. The Bjontegaard rate
difference of bmpeg against each x264 preset has a floor, so a change that makes the encoder
worse fails the suite. `--report` prints the table and applies no floors.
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
    bmpeg("-i", source, "-crf", factor, "-bframes", BFRAMES, "-coder", CODER, *extra, "-f", "h264", stream)
    return time.perf_counter() - start


def encode_x264(source, preset, factor, stream):
    ffmpeg("-y", "-i", source, "-c:v", "libx264", "-preset", preset, "-crf", str(factor),
           "-threads", "1", "-f", "h264", stream)


def curve(source, folder, name, encode):
    points = []
    for factor in FACTORS:
        stream = folder / f"{name}-{factor}.h264"
        encode(factor, stream)
        score = quality(stream, source)
        points.append((stream.stat().st_size * 8 * RATE / FRAMES, score["psnr"],
                       -10 * math.log10(max(1 - score["ssim"], 1e-6))))
    return points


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
    table = {}
    seconds = {}
    for name, source in clips.items():
        mine_time = [0.0]

        def encode(factor, stream):
            mine_time[0] += encode_bmpeg(source, factor, stream)

        mine = curve(source, folder, f"{name}-bmpeg", encode)
        seconds[name] = mine_time[0]
        for preset in PRESETS:
            other = curve(source, folder, f"{name}-{preset}",
                          lambda factor, stream, p=preset: encode_x264(source, p, factor, stream))
            table[(name, preset)] = (bd_rate(other, mine, 1), bd_rate(other, mine, 2), mine, other)
    return table, seconds


def show(table, seconds):
    print(f"{'clip':8} {'vs x264':10} {'BD-rate PSNR':>13} {'BD-rate SSIM':>13}")
    for (name, preset), (psnr, ssim, mine, other) in table.items():
        print(f"{name:8} {preset:10} {psnr:+12.1f}% {ssim:+12.1f}%")
    for preset in PRESETS:
        rows = [v for (n, p), v in table.items() if p == preset]
        print(f"{'mean':8} {preset:10} {sum(r[0] for r in rows) / len(rows):+12.1f}% "
              f"{sum(r[1] for r in rows) / len(rows):+12.1f}%")
    for name, (psnr_ssim) in seconds.items():
        print(f"bmpeg encode time {name}: {psnr_ssim:.2f}s for {len(FACTORS)} factors")
    for (name, preset), (_, _, mine, other) in table.items():
        if preset == "medium":
            print(name, "bmpeg  ", [(round(r), round(p, 2), round(s, 2)) for r, p, s in mine])
            print(name, "medium ", [(round(r), round(p, 2), round(s, 2)) for r, p, s in other])


def check_floors(table):
    for preset in PRESETS:
        rows = [v for (n, p), v in table.items() if p == preset]
        psnr = sum(r[0] for r in rows) / len(rows)
        ssim = sum(r[1] for r in rows) / len(rows)
        assert psnr <= FLOORS[preset], f"PSNR BD-rate against {preset}: {psnr:.1f}% over {FLOORS[preset]}%"
        assert ssim <= SSIM_FLOORS[preset], f"SSIM BD-rate against {preset}: {ssim:.1f}% over {SSIM_FLOORS[preset]}%"
    # Quality must rise steadily as the factor falls, on every clip.
    for (name, preset), (_, _, mine, _) in table.items():
        if preset == "medium":
            sizes = [p[0] for p in mine]
            psnrs = [p[1] for p in mine]
            assert sizes == sorted(sizes, reverse=True), (name, "size must fall as the factor rises", sizes)
            assert psnrs == sorted(psnrs, reverse=True), (name, "PSNR must fall as the factor rises", psnrs)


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
    for args, profile in ((("-preset", "ultrafast"), "Constrained Baseline"), (("-preset", "veryfast"), "Main"),
                          (("-preset", "medium"), "Main"), (("-preset", "slow"), "Main"),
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
        for preset in ("ultrafast", "veryfast", "fast", "medium", "slow"):
            check_decoding(folder, clips, "-crf", "23", "-preset", preset, label=f"preset-{preset}")
        check_decoding(folder, clips, "-preset", "medium", label="preset-qp")
        check_profiles(folder, clips)
        table, seconds = measure(folder, clips)
        show(table, seconds)
        if not report_only:
            check_floors(table)
    print("PASS H.264 encoder against x264")


if __name__ == "__main__":
    main()
