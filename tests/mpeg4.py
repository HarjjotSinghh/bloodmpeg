"""Check the MPEG-4 Part 2 decoder (Xvid and DivX files) against FFmpeg.

Usage: python3 tests/mpeg4.py /absolute/path/to/bmpeg [CHECK]

The pictures have to be identical to those of FFmpeg run with `-cpuflags 0 -threads 1`, and the
times have to agree to a millisecond. Both flags matter. FFmpeg's SSE versions of the half-pel
averages without rounding are off by one next to samples of zero, so its default output is not what
the standard asks for. With more than one thread FFmpeg predicts interlaced B pictures in direct mode
from field vectors that the other thread has not written yet. `default_flags` measures how far
the pictures are from FFmpeg's default output.
"""
from old_tools import (TONE, bmpeg, damage, difference, ffmpeg, frames, main, picture, raw, same_frames, streams,
                       survives)

PLAIN = ["-cpuflags", "0", "-threads", "1"]
OWN = ["-c:v", "mpeg4"]
XVID = ["-c:v", "libxvid"]
STREAMS = {
    "intra": [*OWN, "-q:v", "5", "-g", "1"],
    "predicted": [*OWN, "-q:v", "5"],
    "both": [*OWN, "-q:v", "2", "-bf", "2", "-trellis", "1"],
    "four_vectors": [*OWN, "-b:v", "200k", "-bf", "2", "-flags", "+mv4+aic", "-mbd", "rd"],
    "quarter": [*OWN, "-q:v", "6", "-bf", "2", "-flags", "+qpel+mv4", "-mbd", "rd"],
    "interlaced": [*OWN, "-q:v", "6", "-bf", "2", "-flags", "+ildct+ilme", "-alternate_scan", "1"],
    "interlaced_quarter": [*OWN, "-q:v", "6", "-bf", "2", "-flags", "+ildct+ilme+qpel+mv4", "-mbd", "rd"],
    "matrices": [*OWN, "-q:v", "6", "-bf", "2", "-mpeg_quant", "1"],
    "resync": [*OWN, "-b:v", "500k", "-bf", "2", "-ps", "400"],
    "partitions": [*OWN, "-q:v", "5", "-data_partitioning", "1", "-ps", "300"],
    "partitions_both": [*OWN, "-b:v", "300k", "-bf", "2", "-data_partitioning", "1", "-flags", "+mv4", "-mbd", "rd"],
    "global": [*XVID, "-q:v", "5", "-gmc", "1"],
    "global_both": [*XVID, "-q:v", "5", "-gmc", "1", "-bf", "2"],
    "global_quarter": [*XVID, "-q:v", "5", "-gmc", "1", "-bf", "2", "-flags", "+qpel+mv4"],
    "xvid": [*XVID, "-q:v", "5"],
    "xvid_quarter": [*XVID, "-q:v", "5", "-bf", "2", "-flags", "+qpel+mv4"],
    "xvid_matrices": [*XVID, "-q:v", "5", "-bf", "2", "-mpeg_quant", "1", "-trellis", "1"],
}


def decoded(folder, source, name=None):
    out = folder / "out.mp4"
    out.unlink(missing_ok=True)
    bmpeg("-i", source, "-an", "-qp", "0", out)
    same_frames(frames(out), frames(source, *PLAIN), name or source.name)


def moving(size):
    """A picture that turns and grows, which is what global motion is for."""
    turn = "rotate=0.03*n:c=gray,zoompan=z=1+0.004*in:d=1:s=" + size
    return [*picture("352x288"), "-vf", turn]


def global_motion(folder):
    for name in ("global", "global_both", "global_quarter"):
        source = folder / f"{name}.avi"
        ffmpeg(*moving("176x144"), *STREAMS[name], source)
        kinds = [d[d.index(b"\0\0\1\xb6") + 4] >> 6 for d in chunks_of(source) if b"\0\0\1\xb6" in d]
        assert 3 in kinds, f"{name}: the fixture has no global motion"
        decoded(folder, source)


def chunks_of(source):
    data = source.read_bytes()
    at, found = data.index(b"movi") + 4, []
    while data[at:at + 4] == b"00dc":
        size = int.from_bytes(data[at + 4:at + 8], "little")
        found.append(data[at + 8:at + 8 + size])
        at += 8 + size + size % 2
    return found


def short_header(folder):
    """H.263 without annexes, in its fixed sizes, with groups of macroblocks and changing quantizers."""
    for size, options in (("128x96", ["-q:v", "4"]), ("176x144", ["-b:v", "150k"]), ("352x288", ["-b:v", "300k", "-ps", "500"]),
                          ("704x576", ["-q:v", "9", "-mbd", "rd"]), ("176x144", ["-q:v", "1", "-g", "2"])):
        for kind in ("avi", "mov"):
            source = folder / f"short.{kind}"
            ffmpeg(*picture(size, seconds="0.6"), "-c:v", "h263", *options, source)
            decoded(folder, source, f"H.263 {size} {options} {kind}")


def avi_streams(folder):
    for name, options in STREAMS.items():
        size = "162x98" if name in ("four_vectors", "quarter", "xvid") else "160x96"
        ffmpeg(*picture(size), *options, folder / f"{name}.avi")
        decoded(folder, folder / f"{name}.avi")


def mp4_streams(folder):
    for name in ("predicted", "both", "quarter", "xvid_quarter"):
        for kind in ("mp4", "mov"):
            ffmpeg(*picture(rate="30000/1001"), *STREAMS[name], folder / f"{name}.{kind}")
            decoded(folder, folder / f"{name}.{kind}")


def with_sound(folder):
    source, out = folder / "a.avi", folder / "a.mp4"
    ffmpeg(*picture("320x192"), *TONE, "-map", "0:v", "-map", "1:a", *STREAMS["both"], "-c:a", "libmp3lame", source)
    bmpeg("-i", source, "-vf", "scale=160:96", "-crf", "20", out)
    kinds = [(s["codec_name"], s.get("width")) for s in streams(out)]
    assert kinds == [("h264", 160), ("aac", None)], kinds
    got, want = frames(out), frames(source, *PLAIN)
    assert len(got) == len(want)
    assert all(abs(a[0] - b[0]) <= 1.01 for a, b in zip(got[1:], want[1:])), (got[:3], want[:3])


def default_flags(folder):
    """Against FFmpeg's default output the errors stay small, though they add up over a group."""
    ffmpeg(*picture(), *STREAMS["predicted"], folder / "p.avi")
    bmpeg("-i", folder / "p.avi", folder / "p.y4m")
    worst, square = difference(raw(folder / "p.y4m"), raw(folder / "p.avi"))
    assert worst <= 4 and square < 0.05, (worst, square)


def packed(folder):
    """DivX packs a P and a B picture in one chunk and puts a placeholder in the next one."""
    ffmpeg(*picture(), *OWN, "-q:v", "4", "-bf", "1", "-g", "300", "-sc_threshold", "1000000000", folder / "plain.avi")
    data = bytearray((folder / "plain.avi").read_bytes())
    start = data.index(b"movi") + 4
    chunks, at = [], start
    while data[at:at + 4] == b"00dc":
        size = int.from_bytes(data[at + 4:at + 8], "little")
        chunks.append(bytes(data[at + 8:at + 8 + size]))
        at += 8 + size + size % 2

    def kind(chunk):
        return chunk[chunk.index(b"\x00\x00\x01\xb6") + 4] >> 6

    placeholder = b"\x00\x00\x01\xb6\x5d\x00"
    made, i = [], 0
    while i < len(chunks):
        if i + 1 < len(chunks) and kind(chunks[i]) != 2 and kind(chunks[i + 1]) == 2:
            made += [chunks[i] + chunks[i + 1], placeholder]
            i += 2
        else:
            made.append(chunks[i])
            i += 1
    assert made.count(placeholder) > 5, "the fixture has no packed chunks"
    # DivX marks such files in the user data, which FFmpeg asks for before it looks for a second picture.
    made[0] = made[0].replace(b"\x00\x00\x01\xb2Lavc", b"\x00\x00\x01\xb2DivX503b1393p\x00\x00\x01\xb2Lavc", 1)
    assert b"DivX503b1393p" in made[0]
    body, index = b"movi", b""
    for n, c in enumerate(made):
        index += b"00dc" + (16 if n == 0 else 0).to_bytes(4, "little") + len(body).to_bytes(4, "little") + len(c).to_bytes(4, "little")
        body += b"00dc" + len(c).to_bytes(4, "little") + c + b"\0" * (len(c) % 2)
    header = bytes(data[12:start - 12]).replace(b"indx", b"JUNK")
    rest = header + b"LIST" + len(body).to_bytes(4, "little") + body + b"idx1" + len(index).to_bytes(4, "little") + index
    (folder / "packed.avi").write_bytes(b"RIFF" + (len(rest) + 4).to_bytes(4, "little") + b"AVI " + rest)
    out = folder / "packed.mp4"
    bmpeg("-i", folder / "packed.avi", "-qp", "0", out)
    want = frames(folder / "packed.avi", *PLAIN)
    same_frames(frames(out), want, "packed")
    plain = frames(folder / "plain.avi", *PLAIN)
    assert [f[1] for f in want] == [f[1] for f in plain], "FFmpeg reads the packed file differently"


def refusals(folder):
    ffmpeg(*picture("176x144"), "-c:v", "h263p", "-umv", "1", "-obmc", "1", folder / "plus.avi")
    bmpeg("-i", folder / "plus.avi", folder / "x.mp4", reject="H.263")
    ffmpeg(*picture(), "-c:v", "msmpeg4", folder / "ms.avi")
    bmpeg("-i", folder / "ms.avi", folder / "x.mp4", reject="bmpeg:")
    ffmpeg(*picture(), *OWN, folder / "good.avi")
    bmpeg("-i", folder / "good.avi", "-c:v", "copy", folder / "x.mp4", reject="bmpeg:")


def damaged(folder):
    ffmpeg(*picture(seconds="0.4"), *STREAMS["both"], folder / "a.avi")
    codes = [survives(folder / "bad.avi", folder / "x.mp4", "-qp", "30") for _ in damage(folder / "a.avi", folder / "bad.avi", 60, 1, first=5600)]
    codes += [survives(folder / "bad.avi", folder / "x.mp4", "-qp", "30") for _ in damage(folder / "a.avi", folder / "bad.avi", 60, 2, last=5800)]
    for name in ("partitions", "global"):
        ffmpeg(*picture(seconds="0.4"), *STREAMS[name], folder / "a.avi")
        codes += [survives(folder / "bad.avi", folder / "x.mp4", "-qp", "30") for _ in damage(folder / "a.avi", folder / "bad.avi", 40, 3, first=5600)]
    ffmpeg(*picture("176x144", seconds="0.4"), "-c:v", "h263", folder / "a.avi")
    codes += [survives(folder / "bad.avi", folder / "x.mp4", "-qp", "30") for _ in damage(folder / "a.avi", folder / "bad.avi", 40, 4, first=5600)]
    assert 0 < sum(codes), "no damaged file was refused"


if __name__ == "__main__":
    main([avi_streams, global_motion, short_header, mp4_streams, with_sound, default_flags, packed, refusals, damaged], __doc__)
