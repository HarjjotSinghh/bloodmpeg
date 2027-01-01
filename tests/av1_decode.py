"""Check the pure Blood AV1 decoder against FFmpeg's libdav1d, picture for picture.

Usage: python3 tests/av1_decode.py /absolute/path/to/bmpeg [filter ...]

FFmpeg makes the streams with libaom and SVT-AV1 and decodes the reference pictures. The converter
runs without FFmpeg on its PATH.
A filter keeps the cases whose name contains it. AV1_SEED=n picks the noise in the pictures.
"""
import os
import random
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

binary = Path(sys.argv[1]).resolve()
only = sys.argv[2:]
work = Path(tempfile.mkdtemp(prefix="av1_decode_"))
SEED = int(os.environ.get("AV1_SEED", "7"))
counts = {"pass": 0, "fail": 0}
MOVING = "testsrc2=s={size}:r=25,rotate=0.03*n,noise=alls=8:allf=t:all_seed=" + str(SEED)
STILL = "testsrc2=s={size}:r=25"
# One small noisy picture twelve times, side by side, so that copies inside a picture pay off.
REPEATED = "testsrc2=s={size}:r=25,noise=alls=40:all_seed=5,loop=-1:1:0,tile=4x3,setpts=N/25/TB,settb=1/25"
FRACTAL = "mandelbrot=s={size}:r=25"


def ffmpeg(*args):
    return subprocess.run(["ffmpeg", "-nostdin", "-v", "error", *args], capture_output=True, timeout=600)


def wanted(name):
    return not only or any(word in name for word in only)


def verdict(name, problem):
    counts["fail" if problem else "pass"] += 1
    print(f"{'FAIL' if problem else 'ok  '} {name}{': ' + problem if problem else ''}", flush=True)


def aom(name, params="", source=MOVING, size="176x144", frames=10, extra=(), pixels="yuv420p", cut=None):
    """`cut` scales the source at the end, since libaom gets odd sizes from few sources."""
    path = work / f"{name}.ivf"
    params = ["-aom-params", params] if params else []
    pictures = source.format(size=size) + (f",format={pixels},scale={cut}:flags=neighbor" if cut else "")
    result = ffmpeg("-f", "lavfi", "-i", pictures, "-frames:v", str(frames), "-c:v", "libaom-av1",
                    "-cpu-used", "3", "-crf", "32", "-pix_fmt", pixels, *extra, *params, str(path))
    assert result.returncode == 0, (name, result.stderr[-500:])
    return path


def svt(name, preset, params="", source=MOVING, size="240x160", frames=20, pixels="yuv420p", crf=35):
    path = work / f"{name}.ivf"
    params = ["-svtav1-params", params] if params else []
    result = ffmpeg("-f", "lavfi", "-i", source.format(size=size), "-frames:v", str(frames), "-c:v", "libsvtav1",
                    "-preset", str(preset), "-crf", str(crf), "-pix_fmt", pixels, *params, str(path))
    assert result.returncode == 0, (name, result.stderr[-500:])
    return path


def uses(path, field):
    """Whether any header of the stream sets `field`, as FFmpeg's header trace names it."""
    result = subprocess.run(["ffmpeg", "-nostdin", "-v", "trace", "-i", str(path), "-c", "copy", "-bsf:v", "trace_headers",
                             "-f", "null", "-"], capture_output=True, timeout=600)
    return any(field.encode() in line and not line.rstrip().endswith(b"= 0") for line in result.stderr.splitlines())


def convert(source, target, *options):
    env = {"PATH": "/nonexistent", "HOME": str(work)}
    return subprocess.run([str(binary), "-i", str(source), *options, str(target)], capture_output=True, env=env, timeout=600)


def reference(path, pixels, extra=()):
    result = ffmpeg("-c:v", "libdav1d", "-i", str(path), *extra, "-fps_mode", "passthrough", "-pix_fmt", pixels,
                    "-f", "rawvideo", "-")
    assert result.returncode == 0, result.stderr[-500:]
    return result.stdout


def y4m_pictures(data):
    """The size of a picture in a 4:2:0 Y4M file, its pixel format, and the samples of every picture."""
    end = data.index(b"\n")
    fields = data[:end].decode().split()
    width, height = (next(int(f[1:]) for f in fields[1:] if f[0] == key) for key in "WH")
    deep = "C420p10" in fields
    size = (width * height + 2 * ((width + 1) // 2) * ((height + 1) // 2)) * (2 if deep else 1)
    at, out = end + 1, []
    while at < len(data):
        assert data[at:at + 6] == b"FRAME\n"
        out.append(data[at + 6:at + 6 + size])
        at += 6 + size
    return size, "yuv420p10le" if deep else "yuv420p", out


def same(name, path, container=None, options=(), extra=(), keep=slice(None), whole=False):
    """Decodes one stream with the converter, and compares every picture with FFmpeg's.

    `options` go to the converter and `extra` to FFmpeg; `keep` cuts the pictures of FFmpeg. With
    `whole` FFmpeg reads the container too, not the bare stream."""
    source = path
    if container:
        source = work / f"{name}.{container}"
        result = ffmpeg("-i", str(path), "-c", "copy", str(source))
        assert result.returncode == 0, result.stderr[-500:]
    target = work / f"{name}.y4m"
    result = convert(source, target, *options)
    if result.returncode:
        return verdict(name, f"exit {result.returncode}: {result.stderr[-300:]!r}")
    size, pixels, got = y4m_pictures(target.read_bytes())
    raw = reference(source if whole else path, pixels, extra)
    want = [raw[i:i + size] for i in range(0, len(raw), size)][keep]
    target.unlink()
    if len(got) != len(want):
        return verdict(name, f"{len(got)} pictures, FFmpeg has {len(want)}")
    wrong = [i for i in range(len(got)) if got[i] != want[i]]
    verdict(name, f"picture {wrong[0]} differs, {len(wrong)} of {len(got)} in all" if wrong else None)


def remade(name, source, before=(), after=("-c", "copy")):
    """A copy of `source` that FFmpeg makes with options before and after the input."""
    path = work / f"{name}.mp4"
    result = ffmpeg(*before, "-i", str(source), *after, str(path))
    assert result.returncode == 0, result.stderr[-500:]
    return path


def packets(path, stream, field):
    result = subprocess.run(["ffprobe", "-v", "error", "-select_streams", stream, "-show_entries", field, "-of", "csv=p=0",
                             str(path)], capture_output=True, timeout=600)
    return [line.strip(",") for line in result.stdout.decode().split() if line.strip(",")]


def mp4_cases():
    stream = aom("mp4", frames=40, extra=("-g", "12"))
    if wanted("in_mp4"):
        same("in_mp4", stream, "mp4", whole=True)
        # FFmpeg does not write AV1 to MOV, but reads an MP4 with that name.
        same("in_mov", remade("in_mov", svt("in_mov", 8)).rename(work / "in_mov.mov"), whole=True)
        same("in_mp4_10bit", svt("in_mp4_10bit", 8, pixels="yuv420p10le"), "mp4", whole=True)
        same("in_mp4_fragments", remade("fragments", stream, after=("-c", "copy", "-movflags", "frag_keyframe+empty_moov")), whole=True)
    plain = remade("plain", stream)
    if wanted("trim_mp4"):
        same("trim_mp4", stream, "mp4", options=("-ss", "1", "-t", "0.4"), keep=slice(25, 35))
    if wanted("mp4_edit"):
        # The copy starts at a key frame, and its edit list hides the pictures up to the asked time.
        cut = remade("cut", plain, before=("-ss", "0.6"))
        shown = len(reference(cut, "yuv420p")) // (176 * 144 * 3 // 2)
        if shown >= len(packets(cut, "v", "packet=pts")):
            verdict("mp4_edit", "the edit list hides nothing")
        else:
            same("mp4_edit", cut, whole=True)
    if wanted("mp4_turned"):
        for angle in (90, 180):
            same(f"mp4_turned_{angle}", remade(f"turned{angle}", plain, before=("-display_rotation", str(angle))), whole=True)
    if wanted("mp4_sound"):
        sound = remade("sound", plain, before=("-f", "lavfi", "-i", "sine=440:d=1.6"), after=("-c:v", "copy", "-c:a", "aac"))
        same("mp4_sound", sound, whole=True)
        target = work / "mp4_sound_out.mp4"
        result = convert(sound, target)
        if result.returncode:
            return verdict("mp4_sound_out", f"exit {result.returncode}: {result.stderr[-300:]!r}")
        got = sorted(float(t) for t in packets(target, "v", "packet=pts_time"))
        late = [i for i, t in enumerate(got) if abs(t - got[0] - i / 25) > 0.001]
        bad = len(got) != 40 or late or not packets(target, "a", "packet=pts")
        verdict("mp4_sound_out", f"{len(got)} pictures, wrong times at {late[:3]}" if bad else None)


def refused(name, source, word):
    """The converter must stop with a message that holds `word`, and leave no output."""
    target = work / f"{name}.y4m"
    result = convert(source, target)
    text = (result.stdout + result.stderr).decode(errors="replace")
    if result.returncode != 1:
        verdict(name, f"exit {result.returncode} instead of 1: {text[-300:]}")
    elif word.lower() not in text.lower():
        verdict(name, f"no {word!r} in {text[-300:]!r}")
    else:
        verdict(name, "left an output file" if target.exists() else None)


def survives(name, source):
    """Damaged input may decode or be refused, but must not end in a crash or a trap."""
    target = work / f"{name}.y4m"
    result = convert(source, target)
    if result.returncode not in (0, 1):
        return f"{name}: exit {result.returncode}: {result.stderr[-200:]!r}"
    if target.exists():
        target.unlink()
    return None


PLAIN = "enable-cdef=0:enable-restoration=0"
AOM = {
    "aom_intra": dict(params="enable-palette=0", source=FRACTAL, frames=2, extra=("-g", "1")),
    "aom_intra_noise": dict(size="200x120", frames=3, extra=("-g", "1", "-crf", "12")),
    "aom_screen": dict(params="tune-content=screen", source=STILL, frames=6),
    "aom_intrabc": dict(params="tune-content=screen:enable-palette=0", source=REPEATED, size="80x64", frames=2,
                        extra=("-g", "1", "-crf", "15", "-cpu-used", "1")),
    "aom_lossless": dict(params="lossless=1", size="96x80", frames=3),
    "aom_matrices": dict(params="enable-qm=1:deltaq-mode=2", frames=6),
    "aom_sb64": dict(params="sb-size=64:" + PLAIN, frames=6),
    "aom_sb128": dict(params="sb-size=128", size="320x200", frames=6),
    "aom_uneven": dict(cut="178:146", frames=6),
    "aom_tiny": dict(cut="34:18", size="64x64", frames=6),
    "aom_low_delay": dict(params="enable-order-hint=0", extra=("-lag-in-frames", "0"), frames=8),
    "aom_compound": dict(frames=24, extra=("-lag-in-frames", "19")),
    "aom_reduced": dict(params="reduced-tx-type-set=1:enable-tx64=0:enable-rect-partitions=0"),
    "aom_resilient": dict(params="error-resilient=1", frames=8),
    "aom_frame_parallel": dict(params="frame-parallel=1", frames=8),
    "aom_tiles": dict(size="640x320", frames=5, extra=("-tiles", "4x2")),
    "aom_aq": dict(params="aq-mode=1", frames=8),
    "aom_cyclic": dict(params="aq-mode=3", frames=8, extra=("-usage", "realtime", "-cpu-used", "6")),
    "aom_grain": dict(params="film-grain-test=1", frames=8),
    "aom_grain_overlap": dict(params="film-grain-test=7", cut="202:98", frames=8),
    "aom_grain_denoise": dict(extra=("-denoise-noise-level", "25"), frames=8),
    "aom_10bit": dict(pixels="yuv420p10le", frames=10),
    "aom_10bit_grain": dict(pixels="yuv420p10le", params="film-grain-test=3", frames=8),
}
SVT = {
    **{f"svt_preset{p}": dict(preset=p) for p in (2, 4, 6, 8, 10, 12)},
    "svt_tiles": dict(preset=8, params="tile-columns=2:tile-rows=1", size="640x384"),
    "svt_grain": dict(preset=8, params="film-grain=20", frames=12),
    "svt_screen": dict(preset=6, params="scm=1", source=STILL),
    "svt_overlays": dict(preset=6, params="enable-overlays=1", frames=40),
    "svt_10bit": dict(preset=6, pixels="yuv420p10le"),
    "svt_10bit_grain": dict(preset=8, pixels="yuv420p10le", params="film-grain=12", frames=12),
    "svt_high_quality": dict(preset=5, crf=10),
    "svt_superres": dict(preset=8, crf=40, params="superres-mode=1:superres-denom=13:superres-kf-denom=11"),
    "svt_superres_half": dict(preset=8, crf=40, size="322x182", params="superres-mode=1:superres-denom=16:superres-kf-denom=16"),
}


# What a stream must hold for its case to mean anything.
TOOLS = {
    "aom_intrabc": "allow_intrabc",
    "aom_matrices": "using_qmatrix",
    "aom_grain": "apply_grain",
    "aom_grain_overlap": "overlap_flag",
    "aom_10bit_grain": "apply_grain",
    "svt_grain": "apply_grain",
    "svt_superres": "use_superres",
    "svt_superres_half": "use_superres",
}


def patched(name, data):
    path = work / f"{name}.ivf"
    path.write_bytes(data)
    return path


def damaged(streams, rounds=60):
    """Flips bytes in the payload, cuts files, and drops frames."""
    rng = random.Random(SEED)
    problems = []
    for i in range(rounds):
        data = bytearray(rng.choice(streams).read_bytes())
        if i % 3 == 2:
            del data[rng.randrange(44, len(data)):]
        else:
            for _ in range(rng.choice([1, 3, 20])):
                data[rng.randrange(44, len(data))] = rng.randrange(256)
        problems.append(survives("damaged", patched("damaged_in", bytes(data))))
    for i in range(6):
        problems.append(survives("dropped", patched("dropped_in", without_frame(streams[i % len(streams)], i))))
    return [p for p in problems if p]


def without_frame(path, index):
    data = path.read_bytes()
    at, out, n = 32, [data[:32]], 0
    while at < len(data):
        size = 12 + struct.unpack_from("<I", data, at)[0]
        if n != index:
            out.append(data[at:at + size])
        at, n = at + size, n + 1
    return b"".join(out)


def main():
    for table, maker in ((AOM, aom), (SVT, svt)):
        for name, how in table.items():
            if wanted(name):
                stream = maker(name, **how)
                tool = TOOLS.get(name)
                if tool and not uses(stream, tool):
                    verdict(name, f"the encoder did not use {tool}")
                else:
                    same(name, stream)
    for container in ("webm", "mkv"):
        if wanted(f"in_{container}"):
            same(f"in_{container}", svt(f"in_{container}", 8), container)
    if wanted("trim"):
        cut = aom("trim", frames=40, extra=("-g", "12"))
        same("trim", cut, options=("-ss", "1", "-t", "0.4"), keep=slice(25, 35))
        same("trim_mkv", cut, "mkv", options=("-ss", "1", "-t", "0.4"), keep=slice(25, 35))
    if any(wanted(n) for n in ("in_mp4", "in_mov", "trim_mp4", "mp4_edit", "mp4_turned", "mp4_sound")):
        mp4_cases()
    if wanted("to_8bit"):
        deep = svt("to_8bit", 8, pixels="yuv420p10le", frames=6)
        same("to_8bit", deep, options=("-vf", "hflip"), extra=("-vf", "format=yuv420p,hflip"))
    if wanted("refuse_444"):
        refused("refuse_444", aom("refuse_444", pixels="yuv444p", frames=2), "4:2:0")
    if wanted("refuse_12bit"):
        refused("refuse_12bit", aom("refuse_12bit", pixels="yuv420p12le", frames=2), "bit")
    if wanted("refuse_gray"):
        refused("refuse_gray", aom("refuse_gray", pixels="gray", frames=2), "monochrome")
    if wanted("refuse_odd"):
        refused("refuse_odd", aom("refuse_odd", cut="177:145", frames=2), "must be even")
    if wanted("refuse_resized"):
        # The key frame has the full size and the frames after it two thirds of that.
        resized = svt("refuse_resized", 8, "resize-mode=1:resize-denom=12:resize-kf-denom=8", size="320x192", frames=6)
        refused("refuse_resized", resized, "changes inside")
    if wanted("refuse_cut"):
        whole = svt("refuse_cut", 8, frames=6).read_bytes()
        refused("refuse_cut", patched("cut", whole[:-5]), "truncated")
    if wanted("damaged"):
        streams = [svt("d_svt", 6, frames=8, size="96x80"), aom("d_aom", frames=6, size="96x80"),
                   aom("d_screen", "tune-content=screen", STILL, "96x80", 4)]
        verdict("damaged", "; ".join(damaged(streams)[:3]) or None)
    print(f"{counts['pass']} passed, {counts['fail']} failed")
    return 1 if counts["fail"] else 0


sys.exit(main())
