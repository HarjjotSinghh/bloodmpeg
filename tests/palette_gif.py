"""Check the filters palettegen and paletteuse and the GIF files made with them.

Usage: python3 tests/palette_gif.py out/bmpeg [CHECK]
Needs ffmpeg. FFmpeg makes the clips and, from the same clips, the palettes and pictures to compare with.
"""
import math
import sys

import old_tools as t

RECIPE = "split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse"


def clip(work, size="96x64", seconds="0.8"):
    """A moving picture as H.264, which both programs decode to the same pictures."""
    out = work / f"clip{size}.mp4"
    if not out.exists():
        t.ffmpeg(*t.picture(size, "25", seconds), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20", out)
    return out


def palette_source(src):
    """Give FFmpeg the same RGB samples before quantization on every CPU.

    A one-level shift before palettegen can change every subsequent dither
    choice. Keep the actual H.264 input to bmpeg and compare palettes exactly.
    """
    pixels = t.rgb601(t.planes(src, "yuv420p"), 96, 64)
    native = t.planes(src, "rgb24")
    t.check_rgb601(pixels, native)
    if pixels == native:
        return src
    raw = src.with_suffix(".rgb")
    raw.write_bytes(pixels)
    movie = src.with_suffix(".nut")
    t.ffmpeg("-f", "rawvideo", "-pixel_format", "rgb24", "-video_size", "96x64", "-framerate", "25",
             "-i", raw, "-c:v", "copy", movie)
    assert t.planes(movie, "rgb24") == pixels
    return movie


def rgba(path):
    return t.planes(path, "rgba")


def sheets(path):
    """The 256 colours of a palette picture. FFmpeg writes the same bytes for equal pictures."""
    data = rgba(path)
    assert len(data) == 1024, (path, len(data))
    return [data[i:i + 4] for i in range(0, 1024, 4)]


def times(path):
    return [row[0] for row in t.frames(path, exact=True)]


def psnr(a, b):
    """Without the alpha bytes, which are equal here."""
    worst, error = t.difference(a, b)
    return 99.0 if worst == 0 else 10 * math.log10(65025 / (error * 4 / 3))


def check_palettes(work):
    """The palette picture is the one of FFmpeg, colour by colour."""
    src, got, want = clip(work), work / "got.png", work / "want.png"
    ref = palette_source(src)
    for options in ["", "=max_colors=16", "=max_colors=256:reserve_transparent=0", "=stats_mode=diff", "=max_colors=2:reserve_transparent=0",
                    "=transparency_color=red:max_colors=40", "=max_colors=5:stats_mode=diff"]:
        t.ffmpeg("-i", ref, "-vf", f"palettegen{options}", "-frames:v", "1", want)
        t.bmpeg("-y", "-i", src, "-vf", f"palettegen{options}", got)
        assert sheets(got) == sheets(want), options


def check_dithers(work):
    """Every way to spread the error gives the pictures of FFmpeg from the same palette file."""
    src, sheet, got, want = clip(work), work / "sheet.png", work / "got.gif", work / "want.gif"
    ref = palette_source(src)
    t.ffmpeg("-i", ref, "-vf", "palettegen=max_colors=24", "-frames:v", "1", sheet)
    for options in ["", "=none", "=bayer", "=bayer:bayer_scale=0", "=dither=bayer:bayer_scale=5", "=floyd_steinberg", "=sierra2", "=sierra2_4a",
                    "=heckbert", "=sierra3", "=burkes", "=atkinson", "=diff_mode=rectangle", "=dither=none:diff_mode=rectangle"]:
        graph = f"paletteuse{options}".replace("=none", "=dither=none").replace("=dither=dither", "=dither")
        t.ffmpeg("-i", ref, "-i", sheet, "-filter_complex", graph, want)
        t.bmpeg("-y", "-i", src, "-i", sheet, "-filter_complex", graph, got)
        assert rgba(got) == rgba(want), graph
        assert times(got) == times(want), (graph, times(got), times(want))


def check_recipe(work):
    """The usual one-line recipe, as -vf and as -filter_complex, exact as long as nothing is scaled."""
    src, got, want = clip(work), work / "got.gif", work / "want.gif"
    ref = palette_source(src)
    for flag, graph in [("-vf", RECIPE), ("-vf", "fps=10," + RECIPE), ("-filter_complex", "[0:v]fps=10," + RECIPE),
                        ("-filter_complex", "[0:v]split[a][b];[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=bayer:diff_mode=rectangle"),
                        ("-vf", "split[a][b];[a]palettegen=stats_mode=single[p];[b][p]paletteuse=new=1")]:
        t.ffmpeg("-i", ref, flag, graph, want)
        t.bmpeg("-y", "-i", src, flag, graph, got)
        assert rgba(got) == rgba(want), graph
        assert times(got) == times(want), (graph, times(got), times(want))
        assert got.stat().st_size < want.stat().st_size * 1.25, (graph, got.stat().st_size, want.stat().st_size)


def check_scaled(work):
    """With `scale` FFmpeg turns the pictures into RGB while it scales, so they are only close.

    For an odd width FFmpeg also keeps one chroma sample for each pixel; ours stay 4:2:0."""
    src, got, want = clip(work, "192x108"), work / "got.gif", work / "want.gif"
    for graph, dots, mean in [("fps=10,scale=96:-1:flags=lanczos," + RECIPE, 21, 32), ("fps=10,scale=95:-1," + RECIPE, 17, 27)]:
        t.ffmpeg("-i", src, "-vf", graph, want)
        t.bmpeg("-y", "-i", src, "-vf", graph, got)
        assert times(got) == times(want), (graph, times(got), times(want))
        near = psnr(rgba(got), rgba(want))
        # Both are dithered, so a small change of a colour moves dots. The averages have to agree.
        soft = psnr(blurred(got), blurred(want))
        assert near > dots and soft > mean, (graph, near, soft)


def blurred(path):
    return t.ffmpeg("-i", path, "-map", "0:v:0", "-vf", "format=rgba,boxblur=3", "-fps_mode", "passthrough", "-pix_fmt", "rgba", "-f", "rawvideo", "-")


def check_loops(work):
    """-loop after the input is the number of repeats in the file; -1 leaves the block out."""
    src, out = clip(work), work / "out.gif"
    for flags in [["-vf", "fps=10," + RECIPE], ["-vf", "fps=10"]]:
        for loop, block in [(None, b"\x03\x01\x00\x00\x00"), (0, b"\x03\x01\x00\x00\x00"), (3, b"\x03\x01\x03\x00\x00"), (65535, b"\x03\x01\xff\xff\x00"), (-1, None)]:
            t.bmpeg("-y", "-i", src, *flags, *([] if loop is None else ["-loop", loop]), out)
            data = out.read_bytes()
            at = data.find(b"NETSCAPE2.0")
            assert (at < 0) if block is None else data[at + 11:at + 16] == block, (flags, loop)
    for loop, word in [("-2", "-loop"), ("65536", "-loop"), ("x", "'x'")]:
        t.bmpeg("-y", "-i", src, "-loop", loop, out, reject=word)
    t.bmpeg("-y", "-i", src, "-loop", "3", work / "out.mp4", reject="-loop")


def check_transparent(work):
    """Pixels below the alpha limit use the transparent entry."""
    # The original 188 RGBA entries share only 15 RGB colours. Also give each
    # column its own red value so differing opacities never tie in RGB space.
    transparent(work, "r(X,Y)", tied=True)
    transparent(work, "bitand(r(X,Y),192)+X", tied=False)


def transparent(work, red, tied):
    src, sheet, got, want = work / "a.png", work / "sheet.png", work / "got.gif", work / "want.gif"
    expr = f"testsrc2=size=64x48,format=rgba,geq=r='{red}':g='g(X,Y)':b='b(X,Y)':a='X*4'"
    t.ffmpeg("-f", "lavfi", "-i", expr, "-frames:v", "1", src)
    for name in ["palettegen", "palettegen=max_colors=8"]:
        t.ffmpeg("-i", src, "-vf", name, "-frames:v", "1", want.with_suffix(".png"))
        t.bmpeg("-y", "-i", src, "-vf", name, "-update", "1", sheet)
        if tied and name == "palettegen=max_colors=8":
            # Equal RGB entries have unequal weights. Their sort order can
            # change the median cut on macOS. Keep every byte of the Linux
            # FFmpeg 9.1 reference, including padding and the transparent slot.
            colors = bytes.fromhex("003230ff 2839cbff 33092cff 3f3f00ff 91ff8eff 9a4000ff fd737bff")
            expected = colors + colors[-4:] * 248 + bytes.fromhex("00ff0000")
            assert rgba(sheet) == expected, name
            if sys.platform != "darwin":
                assert rgba(want.with_suffix(".png")) == expected, name
        else:
            assert sheets(sheet) == sheets(want.with_suffix(".png")), (name, red)
        for limit in [0, 128, 255]:
            graph = f"paletteuse=alpha_threshold={limit}"
            t.ffmpeg("-i", src, "-i", sheet, "-filter_complex", graph, want)
            t.bmpeg("-y", "-i", src, "-i", sheet, "-filter_complex", graph, "-frames:v", "1", got)
            assert rgba(got) == rgba(want), (name, limit)


def check_pictures(work):
    """A picture of paletteuse can go to PNG and on through other filters."""
    src, got, want = clip(work), work / "got.png", work / "want.png"
    ref = palette_source(src)
    t.ffmpeg("-i", ref, "-vf", RECIPE, "-frames:v", "1", want)
    t.bmpeg("-y", "-i", src, "-vf", RECIPE, "-frames:v", "1", got)
    assert t.planes(got, "rgb24") == t.planes(want, "rgb24")
    t.bmpeg("-y", "-i", src, "-vf", RECIPE + ",hflip", work / "flip.mp4")
    assert len(times(work / "flip.mp4")) == len(times(src))


def check_refusals(work):
    src, sheet, out = clip(work), work / "small.png", work / "out.gif"
    t.ffmpeg("-f", "lavfi", "-i", "color=red:size=16x8", "-frames:v", "1", sheet)
    t.bmpeg("-i", src, "-i", sheet, "-filter_complex", "paletteuse", out, reject="256 pixels")
    for graph, word in {"palettegen=max_colors=1": "max_colors", "palettegen=max_colors=257": "max_colors", "palettegen=max_colors=2": "reserve_transparent",
                        "palettegen=stats_mode=all": "stats_mode", "palettegen=colors=3": "colors", "palettegen=reserve_transparent=2": "reserve_transparent",
                        RECIPE + "=dither=foo": "dither", RECIPE + "=bayer_scale=6": "bayer_scale", RECIPE + "=diff_mode=x": "diff_mode",
                        RECIPE + "=alpha_threshold=256": "alpha_threshold", RECIPE + "=debug_kdtree=a.dot": "debug_kdtree"}.items():
        t.bmpeg("-i", src, "-vf", graph, out, reject=word)
        assert not out.exists(), graph


if __name__ == "__main__":
    t.main([check_palettes, check_dithers, check_recipe, check_scaled, check_loops, check_transparent, check_pictures, check_refusals], __doc__)
