"""Check the pure Blood HEVC decoder on P and B pictures against FFmpeg, byte for byte.

Usage: python3 tests/hevc_inter.py /absolute/path/to/bmpeg [filter ...]

FFmpeg and libx265 make the fixtures and the reference pictures. The converter runs without FFmpeg on
its PATH. A filter keeps the cases whose name contains it. Every case compares all decoded pictures
with what FFmpeg writes for the same file (equal bytes, which also means equal `framemd5` lines).
Streams are decoded from raw `.hevc` and from MP4. Damaged and cut streams must end in an error or in
pictures, never in a crash. HEVC_SPEED=1 times the decoder next to FFmpeg's. HEVC_SEED=n picks the noise
that fills the pictures (default 7).
"""
import hashlib
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

binary = Path(sys.argv[1]).resolve()
only = sys.argv[2:]
work = Path(tempfile.mkdtemp(prefix="hevc_inter_"))
SEED = int(os.environ.get("HEVC_SEED", "7"))
failures = []
counts = {"pass": 0, "fail": 0}


def ffmpeg(*args):
    return subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", *args],
                          capture_output=True, timeout=600)


def wanted(name):
    return not only or any(f in name for f in only)


class EncoderCrash(Exception):
    """The reference encoder died, which says nothing about bmpeg."""


def make(name, size, frames, x265, source="testsrc2", noise=6, vf="", rate=25):
    """Encodes a fixture with libx265 at default GOP settings plus `x265` and returns its path."""
    path = work / f"{name}.hevc"
    filters = [f for f in (f"noise=alls={noise}:allf=t:all_seed={SEED}" if noise else "", vf) if f]
    result = ffmpeg("-f", "lavfi", "-i", f"{source}=size={size}:rate={rate}", "-frames:v", str(frames),
                    "-vf", ",".join(filters) or "null", "-pix_fmt", "yuv420p", "-c:v", "libx265",
                    "-x265-params", f"pools=none:frame-threads=1:log-level=error:{x265}", "-f", "hevc", str(path))
    if result.returncode < 0:
        raise EncoderCrash(f"x265 died with signal {-result.returncode} on {name}")
    assert result.returncode == 0, (result.returncode, result.stderr)
    return path


def reference(path):
    result = ffmpeg("-i", str(path), "-map", "0:v:0", "-fps_mode", "passthrough",
                    "-pix_fmt", "yuv420p", "-f", "rawvideo", "-")
    assert result.returncode == 0, result.stderr
    return result.stdout


def run(*args, timeout=600):
    env = {**os.environ, "PATH": "/nonexistent"}
    return subprocess.run([binary, *args], env=env, capture_output=True, timeout=timeout)


def y4m_pictures(data):
    """The raw pictures of a Y4M file, and its width and height."""
    line = data[:data.index(b"\n")]
    fields = line.split()
    width = int(next(f for f in fields if f.startswith(b"W"))[1:])
    height = int(next(f for f in fields if f.startswith(b"H"))[1:])
    step = width * height * 3 // 2
    at = len(line) + 1
    out = bytearray()
    while at < len(data):
        end = data.index(b"\n", at)
        assert data[at:end] == b"FRAME", data[at:end]
        out += data[end + 1:end + 1 + step]
        at = end + 1 + step
    assert at == len(data)
    return bytes(out), width, height


def decode(path):
    target = work / (path.stem + ".y4m")
    result = run("-i", str(path), str(target))
    assert result.returncode == 0, result.stderr[-400:]
    return y4m_pictures(target.read_bytes())


def first_difference(a, b):
    for i in range(min(len(a), len(b))):
        if a[i] != b[i]:
            return i
    return min(len(a), len(b))


def compare(path):
    """Decodes `path` with bmpeg and FFmpeg and raises if they differ."""
    expected = reference(path)
    actual, w, h = decode(path)
    if actual != expected:
        step = w * h * 3 // 2
        at = first_difference(actual, expected)
        plane = "Y" if at % step < w * h else "C"
        raise AssertionError(f"differs at byte {at} (picture {at // step}, offset {at % step}, plane {plane}); "
                             f"sizes {len(actual)} vs {len(expected)}")
    step = w * h * 3 // 2
    return len(expected) // step


def case(name, fn):
    if not wanted(name):
        return
    try:
        pictures = fn()
        counts["pass"] += 1
        print(f"ok   {name}" + (f" ({pictures} pictures)" if pictures else ""))
    except Exception as error:
        counts["fail"] += 1
        failures.append(name)
        print(f"FAIL {name}: {error}")


def require_slices(path):
    """Fails unless some picture has a second slice: x265 drops the option without a word."""
    data, at, more = path.read_bytes(), 0, 0
    while (at := data.find(b"\0\0\1", at) + 3) > 2 and at + 2 < len(data):
        more += (data[at] >> 1) & 63 < 32 and data[at + 2] < 0x80
    assert more, "the fixture has one slice per picture"


def check(name, size, frames, x265, **kw):
    def run_case():
        path = make(name, size, frames, x265, **kw)
        if name.startswith("slices_"):
            require_slices(path)
        return compare(path)

    case(name, run_case)


# ---- Annex B surgery for the random access cases --------------------------------------------------------


def nal_units(data):
    """Splits an Annex B stream into NAL units (with their header, without start codes)."""
    starts = []
    i = 0
    while True:
        i = data.find(b"\x00\x00\x01", i)
        if i < 0:
            break
        starts.append(i + 3)
        i += 3
    units = []
    for k, s in enumerate(starts):
        end = (starts[k + 1] - 3) if k + 1 < len(starts) else len(data)
        units.append(data[s:end].rstrip(b"\x00") if k + 1 < len(starts) else data[s:end])
    return units


def kind(unit):
    return (unit[0] >> 1) & 63


def join(units):
    return b"".join(b"\x00\x00\x00\x01" + u for u in units)


def from_second_irap(path, name):
    """The parameter sets, then everything from the second random access picture on. A CRA there makes its
    leading pictures undecodable; both decoders must leave them out."""
    units = nal_units(path.read_bytes())
    heads = [u for u in units if kind(u) in (32, 33, 34)]
    irap = [i for i, u in enumerate(units) if 16 <= kind(u) <= 21]
    firsts = [i for i in irap if i == 0 or not (16 <= kind(units[i - 1]) <= 21) or kind(units[i - 1]) in (32, 33, 34)]
    assert len(firsts) >= 2, "fixture has one random access point"
    body = [u for u in units[firsts[1]:] if kind(u) not in (32, 33, 34)]
    out = work / f"{name}.hevc"
    out.write_bytes(join(heads + body))
    return out


def open_gop_start():
    path = make("cra_source", "96x64", 24, "keyint=8:min-keyint=8:scenecut=0:bframes=3:open-gop=1")
    kinds = [kind(u) for u in nal_units(path.read_bytes())]
    assert 21 in kinds, f"no CRA picture in the fixture: {kinds}"
    return compare(from_second_irap(path, "cra_start"))


def drops_waiting(name, x265, change, left):
    """A new sequence can drop the pictures that still wait for their turn. `change` edits one unit of
    the stream into a list of units, and `left` pictures of the 24 remain."""
    def body():
        path = make(f"{name}_source", "96x64", 24, f"keyint=8:min-keyint=8:scenecut=0:bframes=4:b-adapt=0:{x265}")
        out = work / f"{name}.hevc"
        units = nal_units(path.read_bytes())
        out.write_bytes(join([v for i, u in enumerate(units) for v in change(i, u)]))
        shown = compare(out)
        assert shown == left, f"{shown} pictures"
        return shown
    case(name, body)


def dropped_pictures():
    # no_output_of_prior_pics_flag is the second bit behind the unit header of a random access picture.
    drops_waiting("idr_drops_waiting", "open-gop=0",
                  lambda i, u: [u[:2] + bytes([u[2] | 0x40]) + u[3:] if kind(u) in (19, 20) else u], 20)
    # A CRA picture behind an end of sequence drops them without a flag, and loses its leading pictures.
    drops_waiting("eos_drops_waiting", "open-gop=1",
                  lambda i, u: [b"\x48\x01", u] if kind(u) == 32 and i else [u], 16)


def to_mp4(path, name):
    out = work / f"{name}.mp4"
    result = ffmpeg("-i", str(path), "-c:v", "copy", "-use_editlist", "0", "-f", "mp4", str(out))
    assert result.returncode == 0, result.stderr
    return out


def matrix():
    """Presets from the fastest to the slowest."""
    for preset in ["ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower"]:
        for qp in [18, 32]:
            check(f"preset_{preset}_qp{qp}", "96x64", 10, f"preset={preset}:qp={qp}:ctu=32")
    # Sizes: multiples of 8 and not, smaller and larger than a coding tree block.
    for ctu in [16, 32, 64]:
        for size in ["64x64", "72x40", "200x120", "202x118", "136x72"]:
            if ctu == 64 and size == "72x40":
                size = "72x72"  # x265 wants at least one coding tree block
            check(f"size_ctu{ctu}_{size}", size, 8, f"ctu={ctu}:qp=28:min-cu-size=8")
    # GOP structures.
    check("p_only", "96x64", 12, "bframes=0:qp=28:keyint=250")
    check("p_only_ref1", "96x64", 12, "bframes=0:ref=1:qp=28")
    check("p_only_ref5", "96x64", 12, "bframes=0:ref=5:qp=28")
    check("b_adapt0", "96x64", 12, "bframes=3:b-adapt=0:qp=28")
    check("b_adapt2", "96x64", 16, "bframes=6:b-adapt=2:qp=28")
    check("b_pyramid", "96x64", 16, "bframes=5:b-pyramid=1:ref=4:qp=28")
    check("no_pyramid", "96x64", 16, "bframes=5:b-pyramid=0:ref=4:qp=28")
    check("bframes_16", "96x64", 20, "bframes=16:b-adapt=0:ref=4:qp=28:rc-lookahead=20")
    check("keyint_6", "96x64", 20, "keyint=6:min-keyint=6:scenecut=0:bframes=2:qp=28")
    check("open_gop", "96x64", 24, "keyint=8:min-keyint=8:scenecut=0:bframes=3:open-gop=1:qp=28")
    check("closed_gop", "96x64", 24, "keyint=8:min-keyint=8:scenecut=0:bframes=3:no-open-gop=1:qp=28")
    check("scenecut", "96x64", 24, "keyint=40:scenecut=60:bframes=3:qp=28", source="mandelbrot", noise=0)
    check("repeat_headers", "96x64", 16, "keyint=8:min-keyint=8:scenecut=0:repeat-headers=1:qp=28")
    check("temporal_layers", "96x64", 16, "temporal-layers=3:bframes=3:qp=28")
    case("cra_start", open_gop_start)
    dropped_pictures()
    # Coding tools.
    check("rect_amp", "96x64", 8, "rect=1:amp=1:rd=4:qp=26")
    check("no_rect", "96x64", 8, "no-rect=1:no-amp=1:qp=26")
    check("no_tmvp", "96x64", 12, "no-tmvp=1:qp=28")
    check("tmvp", "96x64", 12, "tmvp=1:qp=28")
    for merge in [1, 2, 3, 5]:
        check(f"max_merge{merge}", "96x64", 8, f"max-merge={merge}:qp=28")
    for me in ["dia", "hex", "umh", "star", "full"]:
        check(f"me_{me}", "96x64", 6, f"me={me}:subme=5:merange=32:qp=26")
    check("subme7", "96x64", 6, "subme=7:qp=24:rd=6")
    check("tu_inter_depth", "96x64", 8, "tu-inter-depth=3:tu-intra-depth=3:qp=26:rd=5")
    check("tu_inter_depth1", "96x64", 8, "tu-inter-depth=1:qp=26")
    check("early_skip_off", "96x64", 8, "no-early-skip=1:qp=30")
    check("lossless", "64x64", 6, "lossless=1")
    check("cu_lossless", "64x64", 6, "cu-lossless=1:rd=4:qp=30")
    check("constrained_intra", "96x64", 10, "constrained-intra=1:qp=30")
    check("sign_hiding_off", "96x64", 8, "no-signhide=1:qp=26")
    check("tskip", "96x64", 8, "tskip=1:qp=22")
    check("rdoq", "96x64", 8, "rdoq-level=2:psy-rdoq=1.0:qp=26")
    check("aq3_cutree", "96x64", 12, "aq-mode=3:cutree=1:qp=26")
    check("cu_qp_delta", "96x64", 10, "aq-mode=1:crf=24")
    check("crf_high", "96x64", 10, "crf=40")
    check("scaling_default", "96x64", 8, "scaling-list=default:qp=24")
    # Loop filters across inter blocks.
    for flag in ["no-deblock=1", "no-sao=1", "no-deblock=1:no-sao=1", "deblock=-3,-3", "deblock=3,3", "sao-non-deblock=1"]:
        check(f"loop_{flag}", "96x64", 8, f"{flag}:qp=32")
    # Weighted prediction needs fades.
    fade = "fade=in:0:12,fade=out:12:12"
    check("weightp", "96x64", 16, "weightp=1:bframes=0:ref=3:qp=26", vf=fade, noise=0)
    check("weightb", "96x64", 16, "weightp=1:weightb=1:bframes=3:ref=3:qp=26", vf=fade, noise=0)
    check("weightp_off", "96x64", 16, "no-weightp=1:bframes=0:qp=26", vf=fade, noise=0)
    # Slices and wavefronts.
    check("wpp", "200x120", 8, "wpp=1:ctu=16:qp=28")
    check("wpp_ctu32", "200x120", 8, "wpp=1:ctu=32:qp=28")
    check("slices_ctu32", "200x120", 8, "slices=3:wpp=1:ctu=32:qp=28:pools=2")
    check("slices_ctu16", "200x120", 8, "slices=3:wpp=1:ctu=16:qp=28:pools=2")
    check("slices_ctu64", "200x136", 8, "slices=2:wpp=1:ctu=64:qp=28:pools=2")
    # Content: smooth, fast and still.
    check("fast_motion", "96x64", 10, "qp=28:merange=64", source="mandelbrot", noise=0)
    check("still", "96x64", 10, "qp=28", source="color", noise=0)
    check("noisy", "96x64", 10, "qp=24", noise=30)
    check("gradient", "160x96", 8, "qp=22", source="gradients", noise=0)
    check("odd_crop", "202x118", 10, "qp=28:ctu=32")
    check("larger", "320x180", 12, "preset=medium:qp=28:ctu=64")
    check("hd", "1280x720", 6, "preset=veryfast:qp=30:ctu=64:wpp=1")


def containers():
    """The same pictures out of an MP4 file."""
    for name, size, frames, x265 in [
        ("mp4_p_only", "96x64", 10, "bframes=0:qp=28"),
        ("mp4_b_frames", "96x64", 16, "bframes=4:b-pyramid=1:qp=28"),
        ("mp4_open_gop", "96x64", 24, "keyint=8:min-keyint=8:scenecut=0:bframes=3:open-gop=1:qp=28"),
        ("mp4_crop", "202x118", 10, "qp=28"),
    ]:
        case(name, lambda name=name, size=size, frames=frames, x265=x265:
             compare(to_mp4(make(name + "_src", size, frames, x265), name)))


# ---- Refusals -------------------------------------------------------------------------------------------


def finishes(name, data, may_decode=True):
    """A damaged stream must finish within the limit, with an error message or with pictures, and never crash."""
    def body():
        path = work / f"{name}.hevc"
        path.write_bytes(data)
        result = run("-i", str(path), str(work / f"{name}.y4m"), timeout=120)
        assert result.returncode in ((0, 1) if may_decode else (1,)), (result.returncode, result.stderr[-300:])
        assert b"panic" not in result.stderr and b"trap" not in result.stderr, result.stderr[-300:]
        if result.returncode == 1:
            assert b"bmpeg:" in result.stderr, result.stderr[-300:]
        return 0
    case(name, body)


def refusals():
    if not any(wanted(n) for n in ("refuse", "damaged")):
        return
    good = make("damage_source", "96x64", 12, "keyint=30:bframes=3:ref=3:qp=26:weightp=1").read_bytes()
    units = nal_units(good)
    slices = [i for i, u in enumerate(units) if kind(u) < 32]
    heads = [u for u in units if kind(u) in (32, 33, 34)]
    # Without its first picture the stream has nothing to start from.
    finishes("refuse_no_start", join(heads + [u for u in units[slices[1]:] if kind(u) < 32]), may_decode=False)
    # Without a thread pool x265 still takes `slices` but loses all blocks after the first slice, which has no
    # end. FFmpeg reports errors and shows noise in their place. On macOS x265 crashes instead.
    try:
        lossy = make("slices_lost_source", "320x240", 4, "slices=3:pools=none:qp=28")
        require_slices(lossy)
        finishes("refuse_unended_slice", lossy.read_bytes(), may_decode=False)
    except EncoderCrash as crash:
        print(f"skip refuse_unended_slice: {crash}")
    # A picture removed from the middle leaves references missing: the decoder invents grey pictures or refuses.
    finishes("damaged_missing_picture", join(units[:slices[4]] + units[slices[5]:]))
    finishes("damaged_missing_ref_picture", join(units[:slices[1]] + units[slices[2]:]))
    for i, cut in enumerate([len(good) // 5, len(good) // 3, len(good) // 2, len(good) * 4 // 5, len(good) - 3]):
        finishes(f"damaged_cut{i}", good[:cut])
    # Corrupt slice data at several places, then every NAL header in turn.
    for i, frac in enumerate([0.2, 0.35, 0.5, 0.65, 0.8, 0.95]):
        data = bytearray(good)
        at = int(len(good) * frac)
        for k in range(10):
            data[at + k] ^= 0xFF
        finishes(f"damaged_flip{i}", bytes(data))
    for i in range(6):
        data = bytearray(good)
        digest = hashlib.sha256(f"{SEED}-{i}".encode()).digest()
        for k in range(8):
            data[(int.from_bytes(digest[k * 4:k * 4 + 4], "big") % (len(good) - 200)) + 100] ^= digest[k + 16] | 1
        finishes(f"damaged_noise{i}", bytes(data))
    # Slice header fields that point at pictures that do not exist.
    finishes("damaged_header_bits", join(
        [bytes([u[0], u[1], u[2] ^ 0x3F]) + u[3:] if i in slices[1:4] else u for i, u in enumerate(units)]))
    finishes("damaged_header_tail", join(
        [u[:3] + bytes([u[3] ^ 0xFF]) + u[4:] if i in slices[2:6] else u for i, u in enumerate(units)]))
    # A parameter set cut short.
    finishes("damaged_sps", join([u[:8] if kind(u) == 33 else u for u in units]), may_decode=False)
    finishes("damaged_pps", join([u[:4] if kind(u) == 34 else u for u in units]))


def speed():
    if os.environ.get("HEVC_SPEED") != "1":
        return
    for size, frames in [("320x180", 60), ("1280x720", 20)]:
        path = make(f"speed_{size}", size, frames, "preset=medium:qp=28:ctu=64:wpp=1:bframes=3")
        start = time.time()
        ffmpeg("-i", str(path), "-f", "null", "-")
        theirs = time.time() - start
        start = time.time()
        decode(path)
        ours = time.time() - start
        print(f"speed {size} x{frames}: bmpeg {ours:.2f}s, ffmpeg {theirs:.2f}s")


matrix()
containers()
refusals()
speed()
print(f"{counts['pass']} passed, {counts['fail']} failed")
if failures:
    print("failed:", ", ".join(failures))
    sys.exit(1)
if not counts["pass"]:
    print("no case has a name with any of:", ", ".join(only))
    sys.exit(1)
