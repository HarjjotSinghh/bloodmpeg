"""Check what filter graphs read next to one plain AAC track: MP4 and MOV with other kinds of sound, edited
and turned films, files of sound alone, and the nullsink and anullsink filters. All against FFmpeg.

Usage: python3 tests/graph_sound_in.py /absolute/path/to/bmpeg
Needs ffmpeg and ffprobe on PATH. Fixtures are generated test patterns and sine tones.

Both programs write FFV1 and AAC in MKV. The packet times and pixels must be equal. The sound must have the
same length to one AAC frame and be at least 20 dB above its difference from FFmpeg's.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import graphs
import multi_input as base

# The name of the file and how FFmpeg encodes its sound.
SOUNDS = {
    "s16.mov": ("-c:a", "pcm_s16le"), "s16be.mov": ("-c:a", "pcm_s16be"), "s24.mov": ("-c:a", "pcm_s24le"),
    "f32.mov": ("-c:a", "pcm_f32le"), "u8.mov": ("-c:a", "pcm_u8"), "mono.mov": ("-c:a", "pcm_s16le", "-ac", "1"),
    "s16.mp4": ("-c:a", "pcm_s16le"), "mp3.mp4": ("-c:a", "libmp3lame"), "ac3.mp4": ("-c:a", "ac3"),
    "eac3.mp4": ("-c:a", "eac3"), "alac.mp4": ("-c:a", "alac"), "alac24.mov": ("-c:a", "alac", "-sample_fmt", "s32p"),
    "opus.mp4": ("-c:a", "libopus"), "flac.mp4": ("-c:a", "flac", "-sample_fmt", "s16"),
    "flac24.mp4": ("-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24"), "ac3.mov": ("-c:a", "ac3"),
}
BOTH = ("-map", "[v]", "-map", "[a]")
SPLIT = "[0:a]volume=0.5[a];[0:v]hflip[v]"


def fixtures():
    base.make("t.mp4", 0, rate=25, seconds=1.4, bframes=2, tone=440)
    base.make("b.mp4", 1, rate=25, seconds=1.0, tone=660)
    sweep = "aevalsrc='0.4*sin(2*PI*(300*t+200*t*t))|0.3*sin(2*PI*500*t)':s=48000:d=1.4"
    for name, options in SOUNDS.items():
        base.ffmpeg("-i", "t.mp4", "-f", "lavfi", "-i", sweep, "-map", "0:v", "-map", "1:a", "-c:v", "copy",
                    *options, "-strict", "-2", name)
    for name, options in {"x.flac": (), "x24.flac": ("-sample_fmt", "s32"), "x24.wav": ("-c:a", "pcm_s24le"), "x.ac3": (),
                          "x.eac3": (), "x.m4a": ("-c:a", "alac"), "x.ogg": ("-c:a", "libvorbis"), "x.opus": ()}.items():
        base.ffmpeg("-f", "lavfi", "-i", sweep, *options, name)
    # Starts in the middle of a group of pictures, so an edit list hides the first ones. The ALAC cut
    # is where a packet starts, because FFmpeg does not cut inside the packets of that codec.
    base.ffmpeg("-ss", "1.28", "-i", "alac.mp4", "-c", "copy", "cut.mp4")
    base.ffmpeg("-ss", "0.6", "-i", "t.mp4", "-c", "copy", "cutaac.mp4")
    base.ffmpeg("-i", "t.mp4", "-itsoffset", "0.3", "-i", "s16.mov", "-map", "0:v", "-map", "1:a", "-c", "copy", "late.mov")
    base.ffmpeg("-display_rotation", "90", "-i", "s16.mov", "-c", "copy", "turned.mov")
    base.ffmpeg("-i", "t.mp4", "-i", "s16.mov", "-map", "0:v", "-map", "1:a", "-map", "0:a", "-c", "copy", "two.mov")
    base.ffmpeg("-i", "t.mp4", "-f", "lavfi", "-i", "sine=d=1", "-map", "0:v", "-map", "1:a", "-c:v", "copy",
                "-c:a", "pcm_s16le", "-ac", "6", "six.mov")


def codecs():
    graphs.table("sound of every kind in MP4 and MOV", [
        (name.replace(".", "_"), base.inputs(name), SPLIT, {"extra": BOTH, "sound": True}) for name in SOUNDS])


def joined():
    pair = base.inputs("s16.mov", "opus.mp4")
    graphs.table("other sound in joins, mixes and cuts", [
        ("concat", pair, "[0:v][0:a][1:v][1:a]concat=n=2:v=1:a=1[v][a]", {"extra": BOTH, "sound": True}),
        ("mix", base.inputs("flac.mp4", "b.mp4"), "[0:v][1:v]hstack[v];[0:a][1:a]amix[a]", {"extra": BOTH, "sound": True}),
        ("default", base.inputs("alac.mp4", "b.mp4"), "[0:v][1:v]hstack", {"sound": True}),
        ("mapped", base.inputs("ac3.mp4"), "[0:v]hflip[v]", {"extra": ("-map", "[v]", "-map", "0:a"), "sound": True}),
        ("unread", base.inputs("s24.mov", "b.mp4"), "[0:v][1:v]hstack[v]", {"extra": ("-map", "[v]", "-map", "1:a"), "sound": True}),
        ("window", ["-ss", "0.4", "-t", "0.6", *base.inputs("s16.mov")], SPLIT, {"extra": BOTH, "sound": True}),
        ("silent", base.inputs("six.mov", "b.mp4"), "[0:v][1:v]hstack[v]", {"extra": ("-map", "[v]")}),
    ])


def edited():
    graphs.table("films with edits, turns and several tracks", [
        # With several decoder threads FFmpeg loses ALAC packets here in some runs.
        ("cut", base.inputs("cut.mp4"), SPLIT, {"extra": BOTH, "sound": True, "reference": ("-threads", "1")}),
        ("cutaac", base.inputs("cutaac.mp4"), SPLIT, {"extra": BOTH, "sound": True}),
        ("turned", base.inputs("turned.mov"), SPLIT, {"extra": BOTH, "sound": True}),
        ("turned_pair", base.inputs("turned.mov", "turned.mov"), "[0:v][1:v]hstack", {}),
        ("two", base.inputs("two.mov"), SPLIT, {"extra": BOTH, "sound": True}),
    ])


def late():
    """FFmpeg starts the sound packets late, and bmpeg writes silence up to there."""
    args = (*base.inputs("late.mov"), "-filter_complex", SPLIT, *BOTH)
    base.ffmpeg(*args, "-c:v", "ffv1", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "ref_late.mkv")
    base.convert(*args, "-c:v", "ffv1", "out_late.mkv")
    base.same_video("late", "out_late.mkv", "ref_late.mkv")
    base.ffmpeg("-i", "ref_late.mkv", "-map", "0:a", "-af", "aresample=async=1:first_pts=0", "ref_late.wav")
    base.same_sound("late", "out_late.mkv", "ref_late.wav")
    print("PASS sound that starts after the pictures")


def files():
    graphs.table("files of sound alone", [
        (name.replace(".", "_"), base.inputs("t.mp4", name), "[0:v]hflip[v];[1:a]volume=0.5[a]", {"extra": BOTH, "sound": True})
        for name in ("x.flac", "x24.flac", "x24.wav", "x.ac3", "x.eac3", "x.m4a", "x.ogg", "x.opus")])


def sinks():
    graphs.table("nullsink and anullsink", [
        ("video", base.inputs("t.mp4"), "[0:v]split[v][x];[x]nullsink", {"extra": ("-map", "[v]")}),
        ("sound", base.inputs("t.mp4"), "[0:a]anullsink;[0:v]hflip[v]", {"extra": ("-map", "[v]")}),
        ("both", base.inputs("t.mp4", "b.mp4"), "[1:v]negate,nullsink;[1:a]anullsink;[0:v]vflip[v];[0:a]volume=0.5[a]",
         {"extra": BOTH, "sound": True}),
        ("half", base.inputs("t.mp4"), "[0:a]asplit[a][x];[x]volume=2,anullsink;[0:v]hflip[v]", {"extra": BOTH, "sound": True}),
    ])


def refusals():
    cases = [
        ("six.mov", SPLIT, BOTH, "more channels"),
        ("t.mp4", "[0:v]split[v][x];[x]nullsink=1", ("-map", "[v]"), "takes no options"),
        ("t.mp4", "[0:v]nullsink", (), "no output"),
        ("t.mp4", "[0:v]split[v][x];[x]nullsink[y]", ("-map", "[v]"), "outputs"),
        ("t.mp4", "[0:v]split[v][x];[x]anullsink", ("-map", "[v]"), "needs sound"),
        ("t.mp4", "[0:a]nullsink;[0:v]hflip[v]", ("-map", "[v]"), "needs video"),
    ]
    for name, graph, extra, reason in cases:
        base.refuse("-i", name, "-filter_complex", graph, *extra, "refused.mkv", output="refused.mkv", text=reason)
    print(f"PASS {len(cases)} refusals of sound inputs and sinks")


if __name__ == "__main__":
    graphs.fixtures = fixtures
    graphs.main((codecs, joined, edited, late, files, sinks, refusals))
