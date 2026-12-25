"""Decode interlaced H.264 streams and compare every picture with FFmpeg.

x264 writes frames with field macroblock pairs (MBAFF). Streams with field pictures (PAFF) come from
`h264_interlaced_maker.py`. FFmpeg is only used to make fixtures and as the oracle.

    python3 tests/h264_interlaced.py /path/to/bmpeg [--only TEXT] [--report] [--fixtures]

`--report` prints one line per case and always exits 0. `--fixtures` only makes the streams and prints
what FFmpeg has to say about them. Damaged and cut streams must either decode or be refused with a
clean message, never crash.
"""
import random
import subprocess
import sys
import tempfile
from pathlib import Path

import h264_streams as base
from h264_interlaced_maker import B, I, P, Maker, Source, mp4, some_marks, x264

only = sys.argv[sys.argv.index("--only") + 1] if "--only" in sys.argv else ""
report = "--report" in sys.argv
fixtures = "--fixtures" in sys.argv

W, H = 128, 96
sources = {}

# x264 options of the pictures that PAFF streams are made of.
FIELDS = "cabac=0:ref=3:bframes=2:b-adapt=0:8x8dct=1:partitions=all:weightp=0:keyint=8:scenecut=0:threads=1"
FRAMES = {
    "plain": FIELDS,
    "cabac": FIELDS.replace("cabac=0", "cabac=1"),
    "mbaff": FIELDS + ":interlaced=1",
    "cabac mbaff": FIELDS.replace("cabac=0", "cabac=1") + ":interlaced=1",
}


def source(height, options, frames=24, name="testsrc2"):
    key = (height, options)
    if key not in sources:
        sources[key] = Source(x264(W, height, frames, options, source=name))
    return sources[key]


def maker(frames=None, slices=1, qp=26, extra="", **options):
    tail = f":slices={slices}:qp={qp}{extra}"
    whole = source(H, FRAMES[frames] + tail) if frames else None
    return Maker(source(H // 2, FIELDS + tail), whole, **options)


# The scenarios. Each one writes about a dozen frames.

def intra(m):
    for i in range(6):
        m.pair(I, I, i, idr=i % 3 == 0)


def forward(m, count=12, marks=(None, None)):
    m.pair(I, P, 0, idr=True)
    for i in range(1, count):
        m.pair(P, P, i, marks=marks)


def both(m, groups=5, second=B, keep=False):
    m.pair(I, P, 0, idr=True)
    m.pair(P, P, 1)
    for g in range(groups):
        at = 2 + 3 * g
        m.pair(P, P, at + 2)
        m.pair(B, second, at, ref=keep)
        m.pair(B, B, at + 1, ref=False)


def mixed(m, count=16, b=True, marks=None):
    """Frames and field pairs in random order."""
    rng = random.Random(count)
    m.pair(I, P, 0, idr=True)
    at = 1
    while at < count:
        gap = rng.randrange(3) if b else 0
        kinds = [(P, at + gap, True)] + [(B, at + i, rng.random() < 0.3) for i in range(gap)]
        for kind, place, ref in kinds:
            mark = marks if ref else None
            if rng.random() < 0.5:
                m.frame(kind, place, ref=ref, marks=mark)
            else:
                m.pair(kind, kind, place, ref=ref, marks=(mark, mark))
        at += gap + 1


def missing(m, bottom=False):
    """Fields without a partner, between whole frames."""
    m.pair(I, P, 0, idr=True)
    m.pair(P, P, 1)
    m.single(P, 2, bottom=bottom)
    m.pair(P, P, 3)
    m.pair(P, P, 5)
    # FFmpeg does not take the top field of a reference after the bottom field of a picture that is none.
    m.single(B, 4, bottom=bottom, ref=bottom)
    m.pair(P, P, 6)


def halves(m, bottom=False):
    """Nothing but fields of one parity."""
    m.single(I, 0, bottom=bottom, idr=True)
    for i in range(1, 7):
        m.single(P, i, bottom=bottom)


def reset(m):
    """All references dropped by a marking command in the second field of a frame."""
    m.pair(I, P, 0, idr=True)
    m.pair(P, P, 1)
    m.pair(P, P, 2, marks=(None, ((5,),)))
    m.epoch += 1
    for i in range(1, 5):
        m.pair(P, P, i)


def idr_pair(m):
    """IDR fields with an intra second field, and several IDR pictures in a row."""
    for g in range(3):
        m.pair(I, I if g % 2 else P, 0, idr=True)
        m.pair(P, P, 1)


def paff():
    yield "intra fields", lambda: maker(), intra
    yield "P fields", lambda: maker(), forward
    yield "P fields, bottom first", lambda: maker(order_flip=True), forward
    yield "P fields, one reference frame", lambda: maker(refs=1), forward
    yield "P fields, reordered lists", lambda: maker(reorder=0.7, seed=2), forward
    yield "P fields, weights", lambda: maker(weights=1, seed=3), forward
    yield "P fields, slices", lambda: maker(slices=3, reorder=0.3), forward
    yield "P fields, order count type 1", lambda: maker(poc_type=1), forward
    yield "P fields, order count type 2", lambda: maker(poc_type=2), forward
    yield "P fields, low quality", lambda: maker(qp=44), forward
    yield "P fields, high quality", lambda: maker(qp=8), forward
    yield "IDR field pairs", lambda: maker(), idr_pair
    yield "marks", lambda: maker(refs=5, seed=4, turn=256), lambda m: forward(m, 24, (some_marks(), some_marks()))
    yield "marks, reordered lists", lambda: maker(refs=5, seed=5, reorder=0.6, turn=256), \
        lambda m: forward(m, 24, (some_marks(), some_marks()))
    # A single bottom field that leaves the sliding window makes FFmpeg print an error: no window here.
    yield "marks that reset", lambda: maker(refs=8), reset
    for seed in range(3):
        yield f"B fields {seed}", lambda seed=seed: maker(seed=seed), both
        yield f"B fields, reordered {seed}", lambda seed=seed: maker(seed=seed, reorder=0.6), both
        yield f"B fields as references {seed}", lambda seed=seed: maker(seed=seed), lambda m: both(m, keep=True)
    yield "B fields, bottom first", lambda: maker(order_flip=True), both
    yield "B fields, weights", lambda: maker(bipred=1, seed=6), both
    yield "B fields, implicit weights", lambda: maker(bipred=2, seed=7), both
    yield "B and P fields in a frame", lambda: maker(seed=8), lambda m: both(m, second=P)
    yield "missing bottom fields", lambda: maker(), missing
    yield "missing bottom fields everywhere", lambda: maker(refs=8), halves
    yield "missing top fields everywhere", lambda: maker(refs=8), lambda m: halves(m, True)
    yield "missing top fields", lambda: maker(refs=8), lambda m: missing(m, True)
    for kind in FRAMES:
        yield f"fields and {kind} frames", lambda kind=kind: maker(kind, seed=9), lambda m: mixed(m, b=False)
        for seed in range(2):
            yield f"fields and {kind} frames with B {seed}", lambda kind=kind, seed=seed: maker(kind, seed=seed), mixed
        yield f"fields and {kind} frames, reordered", lambda kind=kind: maker(kind, seed=10, reorder=0.6), mixed
        yield f"fields and {kind} frames, implicit", lambda kind=kind: maker(kind, seed=11, bipred=2), mixed
        yield f"fields and {kind} frames, weights", lambda kind=kind: maker(kind, seed=12, bipred=1, weights=1), mixed
        yield f"fields and {kind} frames, marks", lambda kind=kind: maker(kind, seed=13, refs=5, turn=256), \
            lambda m: mixed(m, 24, marks=some_marks())
        yield f"fields and {kind} frames, bottom first", lambda kind=kind: maker(kind, order_flip=True), mixed
        yield f"fields and {kind} frames, slices", lambda kind=kind: maker(kind, slices=3), mixed


def mbaff():
    common = "keyint=12:threads=1"
    for coder in ("cabac=1", "cabac=0"):
        both_ = f"interlaced=1:{coder}:{common}"
        for name, options in {
            "intra": "keyint=1",
            "P": "bframes=0:weightp=0",
            "P one reference": "bframes=0:ref=1:weightp=0",
            "P weights": "bframes=0:weightp=2",
            "P no 8x8 transform": "bframes=0:8x8dct=0:partitions=all",
            "B temporal": "bframes=3:direct=temporal:weightb=0",
            "B spatial": "bframes=3:direct=spatial:weightb=0",
            "B implicit": "bframes=3:direct=auto:weightb=1",
            "B pyramid": "bframes=5:b-pyramid=normal:ref=5:direct=auto:b-adapt=2",
            "all partitions": "bframes=3:partitions=all:subme=9:ref=6:me=umh:trellis=2" if coder == "cabac=1"
            else "bframes=3:partitions=all:subme=9:ref=6:me=umh",
            "bottom first": "bff=1:bframes=2",
            "slices": "slices=4:bframes=2",
            "no deblocking": "no-deblock=1:bframes=2",
            "strong deblocking": "deblock=4,4:bframes=2:qp=38",
            "constrained intra": "constrained-intra=1:bframes=2",
            "low quality": "qp=48:bframes=2",
            "lossless": "qp=0:bframes=2",
            "open GOP": "open-gop=1:bframes=3",
            "intra refresh": "intra-refresh=1:bframes=2",
            "chroma offset": "chroma-qp-offset=7:bframes=2",
            "matrices": "cqm=jvt:bframes=2",
            "zones": "bframes=2:aq-mode=2:aq-strength=2",
        }.items():
            yield f"MBAFF {coder} {name}", f"{both_}:{options}"
    yield "marked interlaced only", f"fake-interlaced=1:bframes=3:{common}"


def deep():
    """Streams with other samples than 8-bit 4:2:0: frames, and frames with field macroblock pairs."""
    fields = "interlaced=1:"
    for pix in ("yuv420p10le", "yuv422p", "yuv422p10le", "yuv444p", "yuv444p10le"):
        for coder in ("cabac=1", "cabac=0"):
            common = f"{coder}:keyint=12:threads=1"
            for name, options in {
                "intra": "keyint=1",
                "P": "bframes=0:weightp=0",
                "P weights": "bframes=0:weightp=2",
                "B": "bframes=3:direct=auto:ref=4",
                "no 8x8 transform": "8x8dct=0:bframes=2:partitions=all",
                "low quality": "qp=50:bframes=2",
                "high quality": "qp=3:bframes=2",
                "matrices": "cqm=jvt:bframes=2",
                "chroma offset": "chroma-qp-offset=-9:bframes=2",
                "lossless": "qp=0:bframes=2",
                "constrained intra": "constrained-intra=1:bframes=2",
                "slices": "slices=3:bframes=2",
            }.items():
                yield f"{pix} {coder} {name}", pix, f"{common}:{options}"
                if name in ("intra", "P weights", "B", "no 8x8 transform", "lossless", "matrices", "constrained intra"):
                    yield f"{pix} {coder} {name}, MBAFF", pix, f"{fields}{common}:{options}"
    yield "yuv420p10le intra profile", "yuv420p10le", "keyint=1:avcintra-class=0:threads=1"


def cut(data, at):
    return data[:at]


def damage(data, rng):
    """Flips bits in the picture data, behind the file type box and the headers."""
    data = bytearray(data)
    end = data.rfind(b"moov") - 8
    for _ in range(rng.randint(1, 12)):
        data[rng.randrange(60, end)] ^= 1 << rng.randrange(8)
    return bytes(data)


def interlaced_clip(target):
    """A moving clip whose two fields are half a frame apart."""
    base.ffmpeg("-f", "lavfi", "-i", "testsrc2=size=176x112:rate=50,noise=alls=10:allf=t", "-f", "lavfi", "-i",
                "mandelbrot=size=176x112:rate=50", "-filter_complex",
                "[0][1]blend=all_expr='if(gt(X,W/2),A,B)',format=yuv420p,interlace=lowpass=0", "-frames:v", "30",
                "-c:v", "ffv1", str(target))


def speak(path):
    """What FFmpeg complains about while it decodes a file."""
    done = subprocess.run(["ffmpeg", "-v", "warning", "-i", str(path), "-fps_mode", "passthrough", "-f", "null", "-"],
                          capture_output=True, text=True)
    return " | ".join(done.stderr.strip().splitlines()[:3])[:300] or "clean"


def field_order(tool, path):
    """The `field_order` line of a video stream as ffprobe, or bmpeg in its place, prints it."""
    done = base.run(tool, "-v", "error", "-show_streams", str(path)) if tool == "ffprobe" else \
        base.run(tool, "-show_streams", str(path))
    return [line for line in done.stdout.decode().splitlines() if line.startswith("field_order=")]


def orders(directory, clip):
    """The field order in the stream details, in every container."""
    streams = {
        "top first": "interlaced=1:tff=1",
        "bottom first": "interlaced=1:bff=1",
        "top first, HRD": "interlaced=1:tff=1:nal-hrd=vbr:vbv-maxrate=2000:vbv-bufsize=2000",
        "without messages": "interlaced=1:tff=1:pic-struct=0",
        "marked interlaced": "fake-interlaced=1:pic-struct=1",
        "progressive": "bframes=2",
    }
    paths = {}
    for name, options in streams.items():
        paths[name] = directory / f"order_{len(paths)}.mp4"
        base.ffmpeg("-i", str(clip), "-frames:v", "8", "-c:v", "libx264", "-x264-params", options, "-an", str(paths[name]))
    for flip in (False, True):
        m = maker(order_flip=flip)
        forward(m, 4)
        for apart in (False, True):
            name = f"fields{' in samples of their own' if apart else ''}, {'bottom' if flip else 'top'} first"
            paths[name] = directory / f"order_{len(paths)}.mp4"
            paths[name].write_bytes(mp4(m, W, H, apart=apart))
    results = []
    for name, path in paths.items():
        for kind in ("mp4", "ts", "mkv"):
            copy = path.with_suffix("." + kind)
            if kind != "mp4":
                base.ffmpeg("-i", str(path), "-c", "copy", str(copy))
            want, got = field_order("ffprobe", copy), field_order(str(base.binary), copy)
            good = want == got and len(want) == 1
            results.append((f"field order, {name}, {kind}", good))
            print(f"field order, {name}, {kind}: {'match' if good else f'{got}, FFmpeg {want}'}", flush=True)
    return results


def run(directory):
    results = []

    def note(name, path):
        # FFmpeg shows a field without its other half from the second one on, and each of its decoder
        # threads counts for itself. One thread is the only count that does not depend on the machine:
        # five threads, the default on four cores, change the last picture of "missing fields in ts".
        alone = ("-threads", "1") if "missing" in name else ()
        status = speak(path) if fixtures else base.check(name, path, directory, *alone)
        good = status in ("clean", "match")
        results.append((name, good))
        print(f"{name:52} {status}", flush=True)

    kept = []
    for name, make, scenario in paff():
        if only not in name:
            continue
        m = make()
        scenario(m)
        path = directory / "paff.mp4"
        path.write_bytes(mp4(m, W, H))
        kept.append(path.read_bytes())
        note(name, path)
    clip = directory / "clip.mkv"
    interlaced_clip(clip)
    for name, options in mbaff():
        if only not in name:
            continue
        path = directory / "mbaff.mp4"
        base.ffmpeg("-i", str(clip), "-c:v", "libx264", "-x264-params", options, "-an", str(path))
        kept.append(path.read_bytes())
        note(name, path)
    for name, pix, options in deep():
        if only not in name:
            continue
        path = directory / "deep.mp4"
        base.ffmpeg("-i", str(clip), "-frames:v", "14", "-pix_fmt", pix, "-c:v", "libx264", "-x264-params", options,
                    "-an", str(path))
        kept.append(path.read_bytes())
        note(name, path)
    if only in "fields in samples of their own":
        for name, make, scenario in (("P fields", maker, forward), ("B fields", maker, both),
                                     ("fields and frames", lambda: maker("mbaff"), mixed),
                                     ("missing fields", maker, missing)):
            m = make()
            scenario(m)
            one = directory / "one.mp4"
            one.write_bytes(mp4(m, W, H))
            for kind in ("ts", "mkv"):
                path = directory / f"apart.{kind}"
                base.ffmpeg("-i", str(one), "-c", "copy", str(path))
                note(f"{name} in {kind}", path)
            one.write_bytes(mp4(m, W, H, apart=True))
            note(f"{name} in samples of their own, mp4", one)
            path = directory / "apart.mkv"
            base.ffmpeg("-i", str(one), "-c", "copy", str(path))
            note(f"{name} in samples of their own, mkv", path)
            if name == "P fields" and not fixtures:
                hidden = directory / "hidden.mp4"
                base.ffmpeg("-ss", "0.1", "-i", str(one), "-c", "copy", str(hidden))
                note(f"{name} behind an edit list", hidden)
                results.append((f"{name} in a filter graph", graph(directory / "apart.ts", directory)))
    if not fixtures and only in "field order":
        results += orders(directory, clip)
    if not fixtures and only in "damaged streams":
        results.append(("damaged streams", hostile(directory, kept)))
    return results


def graph(path, directory):
    """The pictures of separate fields after a filter graph, which has a reader of its own."""
    out = directory / "graph.y4m"
    spec = ("-filter_complex", "[0:v]hflip[out]", "-map", "[out]")
    want = [line.split(",")[-1].strip() for line in base.ffmpeg(
        "-i", str(path), *spec, "-fps_mode", "passthrough", "-f", "framemd5", "-").decode().splitlines()
        if not line.startswith("#")]
    result = subprocess.run([str(base.binary), "-i", str(path), *spec, str(out)], capture_output=True, timeout=300)
    got = base.frame_md5(out) if result.returncode == 0 else [result.stderr.decode()[-200:]]
    print(f"separate fields in a filter graph: {'match' if want == got else f'{len(got)} {got[:1]}, FFmpeg {len(want)}'}", flush=True)
    return want == got


def hostile(directory, streams):
    """Damaged and cut streams end with a message or a picture count, not with a crash."""
    rng = random.Random(7)
    ends = {"decoded": 0, "refused": 0}
    good = True
    for i in range(160):
        data = rng.choice(streams)
        path = directory / "bad.mp4"
        path.write_bytes(damage(data, rng) if i % 8 else cut(data, rng.randrange(40, len(data))))
        target = directory / "bad.y4m"
        target.unlink(missing_ok=True)
        code, message = base.decode_native(path, target)
        text = " ".join(message)
        if code == 0:
            ends["decoded"] += 1
        elif code == 1 and "bmpeg:" in text and not target.exists():
            ends["refused"] += 1
        else:
            good = False
            Path(f"/tmp/h264_interlaced_bad_{i}.mp4").write_bytes(path.read_bytes())
            print(f"FAIL damaged stream {i}: exit {code} {text[:200]}")
    print(f"damaged streams: {ends['decoded']} decoded, {ends['refused']} refused")
    return good


def main():
    with tempfile.TemporaryDirectory() as raw:
        results = run(Path(raw))
    bad = [name for name, good in results if not good]
    print("FAIL" if bad else "PASS", f"{len(results) - len(bad)}/{len(results)}")
    return 1 if (bad or not results) and not report else 0


if __name__ == "__main__":
    sys.exit(main())
