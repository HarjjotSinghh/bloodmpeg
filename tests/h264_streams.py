"""Decode the H.264 streams people really have and compare with FFmpeg.

Every case encodes a clip with x264 (or rewrites its headers), decodes it with
bmpeg into Y4M, and compares the MD5 of every frame with FFmpeg's `framemd5`.
FFmpeg is only used to make fixtures and as the oracle.

    python3 tests/h264_streams.py /path/to/bmpeg [--only TEXT] [--report]

`--report` prints one line per case and always exits 0. Without it, a case that
is not listed in REFUSED must match FFmpeg, and a case listed there must be
refused by bmpeg with a clean `bmpeg:` error.
"""
import hashlib
import os
import random
import subprocess
import sys
import tempfile
from pathlib import Path

from h264_rewrite import Movie, Rewriter

binary = Path(sys.argv[1]).resolve()
only = sys.argv[sys.argv.index("--only") + 1] if "--only" in sys.argv else ""
report = "--report" in sys.argv

WIDTH, HEIGHT, FRAMES = 192, 112, 30

# Cases bmpeg refuses on purpose. Keep this list short; each entry is a limit.
REFUSED = {
    "interlaced ildct": "macroblock-adaptive frame and field coding is not supported",
    "interlaced mbaff": "macroblock-adaptive frame and field coding is not supported",
    "high 10": "profile is not Baseline, Main or High",
    "high 422": "profile is not Baseline, Main or High",
    "high 444": "only 4:2:0 chroma is supported",
    "lossless 444": "only 4:2:0 chroma is supported",
    # FFmpeg conceals these. They are damaged, and bmpeg says where.
    "damaged list names a missing picture": "reference picture 15 is missing",
    "damaged list names a missing long-term picture": "long-term reference picture 3 is missing",
    "damaged marking of a missing picture": "reference picture 15 is missing",
}


def run(*args, check=True, env=None, timeout=300):
    result = subprocess.run(args, capture_output=True, timeout=timeout, env=env)
    if check and result.returncode:
        raise RuntimeError((args, result.returncode, result.stderr[-600:]))
    return result


def ffmpeg(*args):
    return run("ffmpeg", "-nostdin", "-y", "-v", "error", "-xerror", *args).stdout


def frame_md5(path):
    """MD5 of every decoded frame in presentation order, as FFmpeg sees it.

    `-flags unaligned` makes FFmpeg crop exactly as the stream says. Without it FFmpeg keeps
    some of a left or top crop to hold its buffers aligned, so its picture is larger than the
    one the stream describes."""
    out = ffmpeg("-flags", "unaligned", "-i", path, "-fps_mode", "passthrough", "-f", "framemd5", "-").decode()
    return [line.split(",")[-1].strip() for line in out.splitlines() if line and not line.startswith("#")]


def make_source(directory, width=WIDTH, height=HEIGHT, frames=FRAMES, name="source"):
    """Moving test pattern with noise so that residuals and motion are rich."""
    path = directory / f"{name}_{width}x{height}_{frames}.y4m"
    if not path.exists():
        ffmpeg("-f", "lavfi", "-i", f"testsrc2=size={width}x{height}:rate=30000/1001",
               "-vf", "noise=alls=9:allf=t:all_seed=3,format=yuv420p",
               "-frames:v", str(frames), str(path))
    return path


def encode(source, target, extra=(), bsf=None):
    args = ["-i", str(source), "-c:v", "libx264", *extra]
    if bsf:
        # The bitstream filter rewrites the SPS only. Remux so that the MP4 sample entry
        # carries the cropped size, as a real muxer's output would.
        raw = Path(target).with_suffix(".h264")
        raw.unlink(missing_ok=True)
        ffmpeg(*args, "-bsf:v", bsf, "-an", "-f", "h264", str(raw))
        ffmpeg("-f", "h264", "-framerate", "30000/1001", "-i", str(raw), "-c:v", "copy",
               "-movflags", "+faststart", str(target))
        return
    ffmpeg(*args, "-an", "-movflags", "+faststart", str(target))


def decode_native(path, target):
    """Run bmpeg with no FFmpeg on PATH. Returns (exit status, last line of its messages)."""
    result = subprocess.run([str(binary), "-i", str(path), str(target)],
                            capture_output=True, timeout=300,
                            env={**os.environ, "PATH": "/nonexistent"})
    return result.returncode, result.stderr.decode(errors="replace").strip().splitlines()[-1:]


def check(name, path, directory):
    """Returns a status string: match, refused: MESSAGE, mismatch: DETAIL, crash: DETAIL."""
    out = directory / "native.y4m"
    out.unlink(missing_ok=True)
    try:
        code, message = decode_native(path, out)
    except subprocess.TimeoutExpired:
        return "crash: timeout"
    if code:
        text = " ".join(message)
        if code != 1 or "bmpeg:" not in text:
            return f"crash: exit {code} {text[:160]}"
        return "crash: output left behind" if out.exists() else "refused: " + text[:160]
    want = frame_md5(path)
    got = frame_md5(out)
    if not want:
        return "mismatch: FFmpeg decoded no frames"
    if want == got:
        return "match"
    if len(want) != len(got):
        return f"mismatch: {len(got)} frames, FFmpeg {len(want)}"
    first = next(i for i, (a, b) in enumerate(zip(want, got)) if a != b)
    bad = sum(a != b for a, b in zip(want, got))
    return f"mismatch: {bad}/{len(want)} frames differ, first {first}"


PRESETS = ["ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow"]
TUNES = ["film", "animation", "grain", "stillimage", "psnr", "ssim", "fastdecode", "zerolatency"]


def cases():
    for preset in PRESETS:
        yield f"preset {preset}", dict(extra=["-preset", preset, "-x264-params", "threads=1"])
    for preset in ["ultrafast", "medium", "veryslow"]:
        yield f"preset {preset} threads 4", dict(extra=["-preset", preset, "-x264-params", "threads=4"])
    for tune in TUNES:
        yield f"tune {tune}", dict(extra=["-preset", "fast", "-tune", tune, "-x264-params", "threads=1"])
    yield "slices 4", dict(x264="slices=4:threads=1")
    yield "slices 2 cavlc", dict(x264="slices=2:cabac=0:threads=1")
    yield "slices 4 cavlc bframes", dict(x264="slices=4:cabac=0:bframes=3:threads=1")
    yield "slices 4 8x8", dict(x264="slices=4:8x8dct=1:threads=1")
    yield "slices 3 weightp", dict(x264="slices=3:weightp=2:threads=1")
    yield "slices 4 bframes direct spatial", dict(x264="slices=4:bframes=3:direct=spatial:threads=1")
    yield "slices 4 bframes direct temporal", dict(x264="slices=4:bframes=3:direct=temporal:threads=1")
    yield "slices 4 no deblock", dict(x264="slices=4:no-deblock=1:threads=1")
    yield "slices 4 deblock strong", dict(x264="slices=4:deblock=3,3:threads=1")
    yield "slices 4 constrained intra", dict(x264="slices=4:constrained-intra=1:threads=1")
    yield "slice max mbs 5", dict(x264="slice-max-mbs=5:threads=1")
    yield "slice max size", dict(x264="slice-max-size=250:threads=1")
    yield "sliced threads", dict(x264="sliced-threads=1:threads=4")
    yield "zerolatency sliced", dict(extra=["-tune", "zerolatency", "-x264-params", "threads=4"])
    yield "8x8 transform off", dict(x264="8x8dct=0:threads=1")
    yield "8x8 transform on", dict(x264="8x8dct=1:partitions=all:threads=1")
    yield "weightp 1", dict(x264="weightp=1:bframes=0:threads=1")
    yield "weightp 2", dict(x264="weightp=2:bframes=0:ref=4:threads=1")
    yield "weightb", dict(x264="weightb=1:bframes=3:threads=1")
    yield "weightp fade", dict(x264="weightp=2:bframes=0:threads=1", fade=True)
    yield "constrained intra", dict(x264="constrained-intra=1:threads=1")
    yield "constrained intra bframes", dict(x264="constrained-intra=1:bframes=3:cabac=0:threads=1")
    yield "constrained intra baseline", dict(extra=["-profile:v", "baseline", "-x264-params", "constrained-intra=1:threads=1"])
    yield "open gop", dict(x264="open-gop=1:keyint=10:bframes=3:threads=1")
    yield "open gop pyramid", dict(x264="open-gop=1:keyint=12:bframes=5:b-pyramid=normal:threads=1")
    yield "intra refresh", dict(x264="intra-refresh=1:keyint=8:bframes=0:threads=1")
    yield "cabac off bframes", dict(x264="cabac=0:bframes=4:threads=1")
    yield "b-pyramid strict", dict(x264="b-pyramid=strict:bframes=4:threads=1")
    yield "ref 16", dict(x264="ref=16:bframes=3:threads=1")
    yield "weight direct 8x8 inference off", dict(x264="direct=temporal:bframes=3:partitions=all:threads=1")
    yield "cqm flat", dict(x264="cqm=flat:threads=1")
    yield "cqm jvt", dict(x264="cqm=jvt:threads=1")
    yield "cqm jvt cavlc", dict(x264="cqm=jvt:cabac=0:bframes=3:threads=1")
    yield "cqm jvt no 8x8", dict(x264="cqm=jvt:8x8dct=0:threads=1")
    yield "cqm jvt slices", dict(x264="cqm=jvt:slices=3:weightp=2:threads=1")
    yield "cqm jvt qp low", dict(x264="cqm=jvt:qp=10:threads=1")
    yield "cqm jvt qp high", dict(x264="cqm=jvt:qp=44:threads=1")
    yield "cqm custom", dict(x264="threads=1", cqm=lambda k: [16 + (i * 3 + k * 5) % 40 for i in range(64)])
    # Weights of 1 make levels so large that CAVLC needs level_prefix above 15. Weights near 255
    # are left out: x264 then builds streams whose sums exceed 16 bits, and FFmpeg's own SIMD and C
    # code disagree on them (bmpeg matches the C code, which follows the standard exactly).
    yield "cqm custom extremes", dict(x264="cabac=0:threads=1", cqm=lambda k: [1 if (i + k) % 3 else 200 for i in range(64)])
    yield "cqm custom no 8x8", dict(x264="8x8dct=0:bframes=0:threads=1", cqm=lambda k: [8 + (i * 7 + k) % 90 for i in range(64)])
    yield "chroma qp offset", dict(x264="chroma-qp-offset=4:threads=1")
    yield "chroma qp offset negative", dict(x264="chroma-qp-offset=-5:threads=1")
    # Noise at a low QP makes x264 store samples as they are. After CABAC data it leaves bits that
    # are not 0 before them.
    yield "stored samples", dict(x264="qp=1:psy=0:threads=1", noise=True)
    yield "stored samples cavlc", dict(x264="qp=1:psy=0:cabac=0:slices=3:threads=1", noise=True)
    yield "lossless", dict(x264="qp=0:threads=1")
    yield "lossless cavlc slices", dict(x264="qp=0:cabac=0:slices=3:bframes=3:threads=1")
    yield "lossless 8x8", dict(x264="qp=0:8x8dct=1:partitions=all:bframes=2:threads=1", extra=["-preset", "veryslow"])
    yield "lossless no 8x8", dict(x264="qp=0:8x8dct=0:threads=1")
    yield "lossless intra", dict(x264="qp=0:keyint=1:threads=1")
    yield "lossless intra cavlc", dict(x264="qp=0:keyint=1:cabac=0:threads=1")
    yield "lossless flat", dict(x264="qp=0:threads=1", plain=True)
    yield "lossless 444", dict(extra=["-pix_fmt", "yuv444p", "-x264-params", "qp=0:threads=1"])
    yield "crop right bottom", dict(size=(190, 110), x264="threads=1")
    yield "crop odd", dict(size=(186, 106), x264="threads=1", extra=["-preset", "fast"])
    yield "crop left top", dict(size=(192, 112), x264="bframes=0:threads=1", bsf="h264_metadata=crop_left=8:crop_top=6:crop_right=2:crop_bottom=4")
    yield "crop left only", dict(size=(192, 112), x264="slices=3:bframes=0:threads=1", bsf="h264_metadata=crop_left=16")
    yield "baseline", dict(extra=["-profile:v", "baseline", "-x264-params", "threads=1"])
    yield "main", dict(extra=["-profile:v", "main", "-x264-params", "threads=1"])
    yield "level 1.3 small", dict(size=(176, 144), x264="threads=1")
    yield "wide 640x360", dict(size=(640, 360), frames=8, x264="threads=1")
    yield "one macroblock row", dict(size=(320, 16), x264="threads=1")
    yield "slice per row", dict(size=(176, 144), x264="slice-max-mbs=11:threads=1")
    yield "sps change at idr", dict(kind="spschange")
    yield "pps change at idr", dict(kind="ppschange")
    # x264 uses none of these, so the headers of its streams are rewritten.
    plain = "bframes=0:ref=3:weightp=0:keyint=infinite:threads=1"
    reordered = "bframes=3:b-adapt=0:ref=3:weightp=0:keyint=infinite:threads=1"
    for seed in range(4):
        yield f"long-term {seed}", dict(x264=plain, frames=48, rewrite=dict(marks=0.6, lists=0.5), seed=seed)
        yield f"long-term reset {seed}", dict(x264=plain, frames=48, rewrite=dict(marks=0.7, lists=0.5, reset=True), seed=seed)
        yield f"long-term bframes {seed}", dict(x264=reordered + ":direct=spatial", frames=48,
                                                rewrite=dict(marks=0.6, lists=0.4), seed=seed)
    yield "long-term slices", dict(x264=plain + ":slices=3", frames=48, rewrite=dict(marks=0.6, lists=0.7, reset=True), seed=5)
    yield "long-term cavlc", dict(x264=plain + ":cabac=0", frames=48, rewrite=dict(marks=0.6, lists=1.0, reset=True), seed=6)
    yield "long-term cavlc bframes", dict(x264=reordered + ":cabac=0:direct=spatial:slices=2", frames=48,
                                          rewrite=dict(marks=0.6, lists=1.0), seed=7)
    yield "long-term pyramid", dict(x264=reordered + ":b-pyramid=normal:direct=spatial", frames=48,
                                    rewrite=dict(marks=0.5, lists=0.5), seed=8)
    yield "long-term temporal", dict(x264="bframes=1:b-adapt=0:ref=1:weightp=0:b-pyramid=none:direct=temporal:keyint=infinite:threads=1", frames=48,
                                     rewrite=dict(marks=0.6), seed=9)
    yield "long-term implicit weights", dict(x264=reordered + ":weightb=1:direct=spatial", frames=48,
                                             rewrite=dict(marks=0.6, lists=0.8), seed=10)
    yield "long-term explicit weights", dict(x264="weightp=2:bframes=0:ref=3:keyint=infinite:threads=1", fade=True,
                                             rewrite=dict(marks=0.6, lists=0.8), seed=11)
    yield "long-term idr", dict(x264="bframes=2:ref=3:keyint=12:weightp=0:direct=spatial:threads=1", frames=40,
                                rewrite=dict(marks=0.5, lists=0.5, long_idr=True), seed=12)
    yield "long-term sixteen", dict(x264=reordered + ":direct=spatial", frames=60,
                                    rewrite=dict(marks=0.5, lists=0.5, capacity=16), seed=13)
    yield "references past the end", dict(x264=reordered + ":direct=spatial", rewrite=dict(spare=3), seed=14)
    for order in (0, 1):
        yield f"order type {order}", dict(x264=plain, frames=48, rewrite=dict(order=order, marks=0.5, lists=0.3, reset=True), seed=15)
        yield f"order type {order} temporal", dict(x264="bframes=3:b-adapt=0:b-pyramid=none:weightp=0:direct=temporal:keyint=20:threads=1", frames=48,
                                                   rewrite=dict(order=order), seed=16)
        yield f"order type {order} weights", dict(x264="bframes=3:b-pyramid=normal:weightb=1:direct=spatial:threads=1", frames=48,
                                                  rewrite=dict(order=order), seed=17)
    for seed in range(3):
        yield f"gaps {seed}", dict(x264=plain, frames=48, rewrite=dict(gaps=0.3, lists=0.5), seed=seed)
        yield f"gaps bframes {seed}", dict(x264=reordered + ":direct=spatial", frames=48,
                                           rewrite=dict(gaps=0.3, lists=0.5, marks=0.4), seed=seed)
    # Not together with command 5: FFmpeg drops pictures at a gap after it.
    yield "gaps order type 1", dict(x264=plain, frames=48, rewrite=dict(gaps=0.3, marks=0.5, order=1), seed=20)
    yield "damaged list names a missing picture", dict(x264=plain, damage="list")
    yield "damaged list names a missing long-term picture", dict(x264=plain, damage="long")
    yield "damaged marking of a missing picture", dict(x264=plain, damage="mark")
    # FFmpeg fills these gaps too, although the stream says that it has none.
    yield "lost pictures", dict(x264=plain, damage="lost")
    yield "interlaced ildct", dict(extra=["-flags", "+ildct+ilme", "-x264-params", "tff=1:threads=1"], interlaced="paff")
    yield "interlaced mbaff", dict(x264="tff=1:interlaced=1:threads=1")
    yield "interlaced fake", dict(x264="fake-interlaced=1:threads=1")
    yield "high 10", dict(extra=["-pix_fmt", "yuv420p10le", "-profile:v", "high10", "-x264-params", "threads=1"])
    yield "high 422", dict(extra=["-pix_fmt", "yuv422p", "-profile:v", "high422", "-x264-params", "threads=1"])
    yield "high 444", dict(extra=["-pix_fmt", "yuv444p", "-profile:v", "high444", "-x264-params", "threads=1"])


def build(directory, spec):
    """Create the MP4 for one case and return its path."""
    size = spec.get("size", (WIDTH, HEIGHT))
    source = make_source(directory, *size, frames=spec.get("frames", FRAMES))
    target = directory / "case.mp4"
    target.unlink(missing_ok=True)
    kind = spec.get("kind")
    if kind in ("spschange", "ppschange"):
        return build_changed(directory, source, kind)
    if spec.get("fade"):
        faded = directory / "fade.y4m"
        ffmpeg("-i", str(source), "-vf", "fade=in:0:20,format=yuv420p", str(faded))
        source = faded
    extra = list(spec.get("extra", []))
    x264 = spec.get("x264")
    if spec.get("plain"):
        ffmpeg("-f", "lavfi", "-i", f"testsrc2=size={size[0]}x{size[1]}:rate=30000/1001", "-frames:v", str(FRAMES),
               "-pix_fmt", "yuv420p", "-y", str(directory / "plain.y4m"))
        source = directory / "plain.y4m"
    if spec.get("noise"):
        noisy = directory / "noisy.y4m"
        ffmpeg("-i", str(source), "-vf", "noise=alls=100:allf=t:all_seed=7,format=yuv420p", str(noisy))
        source = noisy
    if spec.get("cqm"):
        x264 = write_cqm(directory, spec["cqm"], x264)
    if x264:
        extra += ["-x264-params", x264]
    # Merge several -x264-params values into one option.
    merged, kept, i = [], [], 0
    while i < len(extra):
        if extra[i] == "-x264-params":
            merged.append(extra[i + 1])
            i += 2
        else:
            kept.append(extra[i])
            i += 1
    if not any("keyint" in m for m in merged):
        merged.insert(0, "keyint=15")
    kept += ["-x264-params", ":".join(merged)]
    if "rewrite" in spec or "damage" in spec:
        return build_rewritten(directory, source, kept, spec)
    encode(source, target, kept, spec.get("bsf"))
    return target


def build_rewritten(directory, source, options, spec):
    """A stream whose headers `h264_rewrite` changes."""
    original, target = directory / "original.mp4", directory / "case.mp4"
    original.unlink(missing_ok=True)
    ffmpeg("-i", str(source), "-c:v", "libx264", *options, "-an", str(original))
    movie = Movie(original)
    if "damage" in spec:
        pictures = list(movie.pictures())
        if spec["damage"] == "lost":
            lose(pictures)
        else:
            damage(spec["damage"], pictures[8][1])
    else:
        rewriter = Rewriter(movie, random.Random(spec["seed"]), **spec["rewrite"])
        pictures = rewriter.run()
        # The options must have had an effect, or the case would test nothing.
        for option, effect in [("marks", "long"), ("reset", "reset"), ("gaps", "filler"), ("lists", "list"), ("spare", "past end")]:
            if spec["rewrite"].get(option) and not rewriter.seen[effect]:
                raise RuntimeError(f"no {effect} in the rewritten stream")
    movie.write(target, pictures)
    return target


def damage(kind, slices):
    """Damages picture 8 of a stream where every picture is a reference and no more than 3 are kept."""
    for s in slices:
        if kind == "list":
            s.mods[0] = [(0, 8)]
        elif kind == "long":
            s.mods[0] = [(2, 3)]
        elif kind == "mark":
            s.marks = [(1, 8)]


def lose(pictures):
    """Counts the pictures from number 8 to the next IDR picture as if two were lost before them."""
    for _, slices in pictures[8:]:
        if slices[0].idr:
            break
        for s in slices:
            s.frame_num = (s.frame_num + 2) % 16


CQM_LISTS = ["INTRA4X4_LUMA", "INTRA4X4_CHROMA", "INTER4X4_LUMA", "INTER4X4_CHROMA",
             "INTRA8X8_LUMA", "INTER8X8_LUMA"]


def write_cqm(directory, make, params):
    """x264 quantiser matrix file in zigzag order, with its own weights for every list, and the
    parameter string that names it."""
    lines = []
    for k, name in enumerate(CQM_LISTS):
        size = 16 if name.startswith(("INTRA4", "INTER4")) else 64
        lines.append(f"{name} = " + ",".join(str(v) for v in make(k)[:size]))
    path = directory / "matrix.cqm"
    path.write_text("\n".join(lines) + "\n")
    return f"{params}:cqmfile={path}" if params else f"cqmfile={path}"


def build_changed(directory, source, kind):
    """Two encodes with different parameter sets joined at an IDR picture, kept in the stream (the
    avc1 tag keeps the second set of parameter sets in the samples). Neither has B pictures,
    because FFmpeg cannot give the reordered pictures at the join monotonic timestamps."""
    first, second = directory / "a.h264", directory / "b.h264"
    first.unlink(missing_ok=True)
    second.unlink(missing_ok=True)
    if kind == "spschange":
        a = ["-profile:v", "main", "-x264-params", "ref=2:bframes=0:keyint=10:threads=1"]
        b = ["-profile:v", "high", "-x264-params", "ref=4:bframes=0:keyint=10:8x8dct=1:threads=1"]
    else:
        a = ["-x264-params", "cabac=1:keyint=10:bframes=0:threads=1"]
        b = ["-x264-params", "cabac=0:keyint=10:bframes=0:weightp=0:threads=1"]
    ffmpeg("-i", str(source), "-c:v", "libx264", *a, "-an", "-f", "h264", str(first))
    ffmpeg("-i", str(source), "-c:v", "libx264", *b, "-an", "-f", "h264", str(second))
    joined = directory / "joined.h264"
    joined.write_bytes(first.read_bytes() + second.read_bytes())
    target = directory / "case.mp4"
    ffmpeg("-f", "h264", "-framerate", "30000/1001", "-i", str(joined), "-c:v", "copy",
           "-tag:v", "avc1", "-movflags", "+faststart", str(target))
    return target


def main():
    results = []
    if not any(only in name for name, _ in cases()):
        print(f"FAIL no case is named {only}")
        return 1
    with tempfile.TemporaryDirectory() as raw:
        directory = Path(raw)
        for name, spec in cases():
            if only and only not in name:
                continue
            try:
                path = build(directory, spec)
                status = check(name, path, directory)
            except RuntimeError as error:
                status = f"fixture failed: {str(error)[:600]}"
            results.append((name, status))
            print(f"{name:36} {status}", flush=True)
    matched = sum(status == "match" for _, status in results)
    print(f"{matched}/{len(results)} cases match FFmpeg frame for frame")
    if report:
        return 0
    failed = 0
    for name, status in results:
        want = REFUSED.get(name)
        if want:
            ok = status.startswith("refused") and want in status
        else:
            ok = status == "match"
        if not ok:
            failed += 1
            print("FAIL", name, status)
    if not results:
        print("FAIL no case matches --only", only)
        return 1
    print("FAIL" if failed else "PASS", f"{len(results) - failed}/{len(results)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
