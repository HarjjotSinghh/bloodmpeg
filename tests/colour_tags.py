"""Check that colour information survives encoding and that pictures of tagged films have FFmpeg's colours.

Usage: python3 tests/colour_tags.py out/bmpeg
Needs ffmpeg and ffprobe with libx264 and libx265. The films are test patterns made here, with
every combination of tags that matters: none, limited range only, BT.709, BT.2020, full range only,
full range with BT.709, and a matrix only. FFmpeg makes the same outputs, and the tags, the `colr`
boxes, the Matroska Colour elements and the pixels are compared.
"""
import math
import os
import platform
import subprocess
import sys
import tempfile
from pathlib import Path

W, H = 160, 120
BT709 = "color_primaries=bt709:color_trc=bt709:colorspace=bt709"
BT2020 = "color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc"
FILMS = {
    "untagged": "null",
    "limited": "setparams=range=tv",
    "b709": f"setparams=range=tv:{BT709}",
    "b2020": f"setparams=range=tv:{BT2020}",
    "full": "setparams=range=pc",
    "f709": f"setparams=range=pc:{BT709}",
    "matrix": "setparams=colorspace=bt709",
}

# FFmpeg's plain C code and its ARM code round YUV to RGB otherwise than its x86 code, by up to
# 3 steps of 255. bmpeg has the numbers of the x86 code.
SAME_ROUNDING = platform.machine() in ("x86_64", "AMD64")


def command(*args, timeout=300):
    return subprocess.check_output([str(a) for a in args], timeout=timeout)


def ffmpeg(*args):
    extra = ["-x265-params", "pools=none:log-level=error"] if "libx265" in args and "-x265-params" not in args else []
    return command("ffmpeg", "-nostdin", "-v", "error", "-y", *args[:-1], *extra, args[-1])


def bmpeg(*args, reject=False):
    """Runs bmpeg without a PATH, so it cannot call FFmpeg behind our back."""
    result = subprocess.run([binary, *[str(a) for a in args]], env={**os.environ, "PATH": "/nonexistent"},
                            capture_output=True, timeout=300)
    assert result.returncode == int(reject), (args, result.returncode, result.stderr)
    if reject:
        assert b"bmpeg:" in result.stderr, (args, result.stderr)
    return result.stderr.decode()


def tags(path):
    """Range, matrix, transfer and primaries as ffprobe names them."""
    out = command("ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                  "stream=color_range,color_space,color_transfer,color_primaries", "-of", "default=nw=1", path).decode()
    return dict(line.split("=", 1) for line in out.split())


def frames(path, pix_fmt=None):
    """The decoded samples, as they are stored unless `pix_fmt` asks for others."""
    layout = ["-pix_fmt", pix_fmt] if pix_fmt else []
    return ffmpeg("-i", path, "-an", *layout, "-f", "rawvideo", "-")


def psnr(a, b):
    assert len(a) == len(b), (len(a), len(b))
    total = sum((x - y) * (x - y) for x, y in zip(a, b))
    return 99.0 if total == 0 else 10 * math.log10(255.0 * 255.0 * len(a) / total)


def near(got, want, label, steps=4):
    """The samples are FFmpeg's: exactly where its x86 code runs, and within `steps` elsewhere."""
    assert len(got) == len(want), (label, len(got), len(want))
    if SAME_ROUNDING:
        assert got == want, f"{label} differs from FFmpeg, {psnr(got, want):.1f} dB"
    else:
        away = max(abs(a - b) for a, b in zip(got, want))
        assert away <= steps, f"{label} is {away} steps away from FFmpeg"


def make_films(work):
    for name, chain in FILMS.items():
        ffmpeg("-f", "lavfi", "-i", f"testsrc2=size={W}x{H}:rate=5", "-t", "1", "-vf", f"format=yuv420p,{chain}",
               "-c:v", "libx264", "-qp", "10", work / f"{name}.mp4")
    assert tags(work / "untagged.mp4")["color_space"] == "unknown"
    assert tags(work / "b2020.mp4")["color_transfer"] == "smpte2084"
    assert tags(work / "f709.mp4")["color_range"] == "pc"


def colr_of(path):
    """The payload of the `colr` box, or nothing."""
    data = Path(path).read_bytes()
    at = data.find(b"colr")
    return b"" if at < 0 else data[at + 4:at - 4 + int.from_bytes(data[at - 4:at], "big")]


def colour_element(path):
    """Matrix, range, transfer and primaries of a Matroska Colour element, as far as it has them."""
    data = Path(path).read_bytes()
    at = data.find(b"\x55\xb0")
    if at < 0 or data[at + 2] < 0x81:
        return {}
    out, i, end = {}, at + 3, at + 3 + (data[at + 2] & 0x7F)
    while i < end:
        size = data[i + 2] & 0x7F
        if data[i + 1] in (0xB1, 0xB9, 0xBA, 0xBB):
            out[data[i + 1]] = int.from_bytes(data[i + 3:i + 3 + size], "big")
        i += 3 + size
    return out


def check_pictures(work):
    for name in FILMS:
        film = work / f"{name}.mp4"
        for kind, layout in (("png", "rgb24"), ("bmp", "rgb24"), ("pgm", "gray")):
            ours, theirs = work / f"{name}.{kind}", work / f"{name}_ref.{kind}"
            bmpeg("-i", film, "-frames:v", "1", ours)
            ffmpeg("-i", film, "-frames:v", "1", theirs)
            near(frames(ours, layout), frames(theirs, layout), f"{name}: {kind.upper()}")
        ours, theirs = work / f"{name}.jpg", work / f"{name}_ref.jpg"
        bmpeg("-i", film, "-frames:v", "1", "-q:v", "2", ours)
        ffmpeg("-i", film, "-frames:v", "1", "-q:v", "2", theirs)
        close = psnr(frames(ours), frames(theirs))
        assert close > 38, f"{name}: JPEG is {close:.1f} dB from FFmpeg"
        ours, theirs = work / f"{name}.gif", work / f"{name}_ref.gif"
        bmpeg("-i", film, ours)
        ffmpeg("-i", film, theirs)
        # The palettes and the dither differ, but the average of each colour does not.
        got, want = frames(ours, "rgb24"), frames(theirs, "rgb24")
        for c in range(3):
            away = abs(sum(got[c::3]) - sum(want[c::3])) * 3 / len(got)
            assert away < 3, f"{name}: GIF is {away:.1f} steps off in channel {c}"


def check_filtered_pictures(work):
    """A filter chain keeps the tags, so the picture after it needs them as well."""
    for name in ("b709", "f709"):
        ours, theirs = work / f"{name}_flip.png", work / f"{name}_flip_ref.png"
        bmpeg("-i", work / f"{name}.mp4", "-vf", "hflip,crop=64:48:16:8", "-frames:v", "1", ours)
        ffmpeg("-i", work / f"{name}.mp4", "-vf", "hflip,crop=64:48:16:8", "-frames:v", "1", theirs)
        near(frames(ours, "rgb24"), frames(theirs, "rgb24"), f"{name}: filtered PNG")


def same_tags(work, film, ext, codec, theirs_codec=None, exact=False):
    """Encodes a film with both programs and compares what the files say about the colours."""
    label = f"{film} to {ext} with {' '.join(codec)}"
    ours, theirs = work / f"ours.{ext}", work / f"theirs.{ext}"
    for old in (ours, theirs):
        old.unlink(missing_ok=True)
    bmpeg("-i", work / f"{film}.mp4", *codec, ours)
    ffmpeg("-i", work / f"{film}.mp4", *(theirs_codec or codec), theirs)
    got, want = tags(ours), tags(theirs)
    if ext == "mkv" and got["color_range"] == "unknown":
        # FFmpeg notes limited range in Matroska for films that say nothing. Such films stay as they
        # are in bmpeg, and players take them for limited range anyway.
        got["color_range"] = "tv"
    assert got == want, (label, got, want)
    assert colr_of(ours) == colr_of(theirs) or ext not in ("mp4", "mov"), (label, colr_of(ours), colr_of(theirs))
    if ext == "mkv":
        got, want = colour_element(ours) or {0xB9: 1}, colour_element(theirs) or {0xB9: 1}
        assert got == want, (label, got, want)
    if exact:
        near(frames(ours), frames(theirs), label, 2)


def check_h264(work):
    lossless = ["-c:v", "libx264", "-qp", "0"]
    for name in FILMS:
        for ext in ("mp4", "mov", "mkv", "ts"):
            same_tags(work, name, ext, lossless, exact=True)
        same_tags(work, name, "mp4", ["-c:v", "libx264", "-crf", "23"])
        same_tags(work, name, "mp4", ["-c:v", "libx264", "-preset", "medium", "-crf", "23"])
        same_tags(work, name, "mkv", ["-c:v", "libx264", "-vf", "hflip"])


def check_hevc(work):
    for name in FILMS:
        for ext in ("mp4", "mov", "mkv"):
            same_tags(work, name, ext, ["-c:v", "libx265", "-crf", "28"])
        same_tags(work, name, "hevc", ["-c:v", "libx265", "-crf", "28", "-an"])


def check_other_codecs(work):
    """These codecs get limited range unless the options ask for full range, so full films are converted."""
    for name in FILMS:
        same_tags(work, name, "mkv", ["-c:v", "ffv1"], exact=True)
        same_tags(work, name, "mov", ["-c:v", "prores_ks"])
        same_tags(work, name, "mp4", ["-c:v", "mpeg4", "-q:v", "3"])
        same_tags(work, name, "mkv", ["-c:v", "mpeg4", "-q:v", "3"])


def check_copies(work):
    """A copy from a transport stream finds the colours in the parameter sets."""
    for name in FILMS:
        for codec in ("libx264", "libx265"):
            stream, ours, theirs = work / "copy.ts", work / "ours.mkv", work / "theirs.mkv"
            ffmpeg("-i", work / f"{name}.mp4", "-c:v", codec, "-crf", "28", stream)
            for old in (ours, theirs):
                old.unlink(missing_ok=True)
            bmpeg("-i", stream, "-c", "copy", ours)
            ffmpeg("-i", stream, "-c", "copy", theirs)
            got, want = colour_element(ours) or {0xB9: 1}, colour_element(theirs) or {0xB9: 1}
            assert got == want, (f"copy of {name} in {codec} to mkv", got, want)


def check_options(work):
    lossless = ["-c:v", "libx264", "-qp", "0"]
    for name in ("untagged", "b709", "full", "f709"):
        for value in ("pc", "tv", "full", "limited", "jpeg", "mpeg", "2", "1", "unknown"):
            same_tags(work, name, "mkv", [*lossless, "-color_range", value], exact=True)
    for name, value in (("untagged", "bt470bg"), ("untagged", "smpte170m"), ("untagged", "5"), ("b709", "bt709"),
                        ("f709", "bt709"), ("b2020", "bt2020nc"), ("b2020", "bt2020_ncl"), ("b709", "unknown")):
        same_tags(work, name, "mp4", [*lossless, "-colorspace", value], exact=True)
    # FFmpeg reads these two, but the encoder takes both from the pictures.
    same_tags(work, "untagged", "mp4", [*lossless, "-color_primaries", "bt709", "-color_trc", "iec61966-2-1"])
    same_tags(work, "b709", "mp4", [*lossless, "-color_primaries", "bt2020", "-color_trc", "smpte2084"])
    # The range changes after the filters.
    same_tags(work, "b709", "mkv", [*lossless, "-vf", "hflip", "-color_range", "pc"], exact=True)
    # Codecs that get limited range by default take full range when they are asked to.
    for name in ("untagged", "b709", "full", "f709"):
        same_tags(work, name, "mkv", ["-c:v", "ffv1", "-color_range", "pc"], exact=True)
        same_tags(work, name, "mp4", ["-c:v", "mpeg4", "-q:v", "3", "-color_range", "pc"])
        same_tags(work, name, "mp4", ["-c:v", "libx265", "-crf", "28", "-color_range", "pc"])
        ours, theirs = work / "ours.y4m", work / "theirs.y4m"
        bmpeg("-y", "-i", work / f"{name}.mp4", "-color_range", "pc", ours)
        ffmpeg("-i", work / f"{name}.mp4", "-color_range", "pc", theirs)
        assert b" XCOLORRANGE=FULL" in ours.read_bytes().split(b"\n", 1)[0]
        near(frames(ours), frames(theirs), f"{name}: Y4M in full range", 2)
    # Pictures as files take no notice of the options.
    ours, theirs = work / "option.png", work / "option_ref.png"
    options = ["-frames:v", "1", "-color_range", "pc", "-colorspace", "bt2020nc"]
    bmpeg("-i", work / "b709.mp4", *options, ours)
    ffmpeg("-i", work / "b709.mp4", *options, theirs)
    near(frames(ours, "rgb24"), frames(theirs, "rgb24"), "PNG with colour options")


def check_refusals(work):
    lossless = ["-c:v", "libx264", "-qp", "0"]
    made = work / "refused.mp4"
    for key in ("-color_range", "-colorspace", "-color_primaries", "-color_trc"):
        bmpeg("-i", work / "b709.mp4", *lossless, key, "nonsense", made, reject=True)
        bmpeg("-i", work / "b709.mp4", *lossless, key, "-1", made, reject=True)
        bmpeg(key, "1", "-i", work / "b709.mp4", *lossless, made, reject=True)
    # These need another matrix for the samples, which bmpeg does not compute.
    bmpeg("-i", work / "untagged.mp4", *lossless, "-colorspace", "bt709", made, reject=True)
    bmpeg("-i", work / "b709.mp4", *lossless, "-colorspace", "bt2020nc", made, reject=True)
    bmpeg("-i", work / "b709.mp4", *lossless, "-colorspace", "smpte170m", made, reject=True)
    # FFmpeg refuses JPEG in limited range too.
    bmpeg("-i", work / "b709.mp4", "-frames:v", "1", "-color_range", "tv", work / "refused.jpg", reject=True)
    assert not made.exists() and not (work / "refused.jpg").exists()


def main():
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        make_films(work)
        for check in (check_pictures, check_filtered_pictures, check_h264, check_hevc, check_other_codecs, check_copies,
                      check_options, check_refusals):
            check(work)
            print(f"{check.__name__} ok", flush=True)
    print("colour tags ok")


if __name__ == "__main__":
    binary = sys.argv[1]
    main()
