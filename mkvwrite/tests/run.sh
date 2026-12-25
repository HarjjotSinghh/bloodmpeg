#!/bin/sh
# Encodes silence and a test pattern with FFmpeg, has silence.blood mux them, then compares what
# FFmpeg reads from the results with the sources. FFmpeg is used here only, never by the module.
set -eu
here=$(cd "$(dirname "$0")/.." && pwd)
f=$(mktemp -d "${TMPDIR:-/tmp}/mkvwrite.XXXXXXXX")
trap 'rm -rf "$f"' EXIT
blood=${BLOOD:-$here/../.tools/blood}

ff() { ffmpeg -v error -nostdin -y "$@"; }
die() { echo "FAIL $name: $*" >&2; exit 1; }
ns() { echo $((($1 * 1000000000 + rate / 2) / rate)); }

# Writes DIR/KIND.data, .sizes and .config for the only stream in FILE.
extract() {
    ff -i "$1" -map 0 -c copy -f data "$2.data"
    ffprobe -v error -show_entries packet=size -of csv=p=0 "$1" | tr -dc '0-9\n' > "$2.sizes"
    ffprobe -v error -show_streams -show_data "$1" | grep -E '^[0-9a-f]{8}: ' | xxd -r > "$2.config"
}

# NAME FPS FRAMES RATE CHANNELS SILENT_SAMPLES DELAY PADDING, the last two in samples.
# A padding of "auto" keeps exactly SILENT_SAMPLES, as an MP4 edit list would.
make() {
    name=$1 fps=$2 frames=$3 rate=$4 channels=$5 delay=$7 padding=$8
    d="$f/$name"
    mkdir "$d"
    ff -f lavfi -i "testsrc2=size=64x48:rate=$fps" -frames:v "$frames" -c:v ffv1 -level 3 -g 1 -pix_fmt yuv420p "$d/v.mkv"
    ff -f lavfi -i "anullsrc=r=$rate:cl=$([ "$channels" = 1 ] && echo mono || echo stereo)" \
        -af "atrim=end_sample=$6" -c:a aac "$d/a.mp4"
    extract "$d/v.mkv" "$d/v"
    extract "$d/a.mp4" "$d/a"
    coded=$(($(wc -l < "$d/a.sizes") * 1024))
    [ "$padding" != auto ] || padding=$((coded - delay - $6))
    frame_ns=$(awk "BEGIN { printf \"%d\", 1000000000 / ($fps) }")
    echo "$name $frame_ns $rate $channels 1024 $(ns "$delay") $(ns "$padding")" >> "$f/cases"
    echo "$name $rate $channels $((coded - delay - padding)) $frames $frame_ns $delay" >> "$f/expected"
}

make stereo 25 80 48000 2 153600 1024 auto
make mono 30000/1001 90 44100 1 132000 1024 auto
make longtrim 25 50 44100 2 88200 2112 1500
make untrimmed 25 50 48000 2 96000 0 0
make longaudio 25 5 48000 2 576000 1024 auto

# The driver is an application, so it gets a workspace of its own beside copies of the
# module and of avchead, which it needs.
w="$f/workspace"
mkdir -p "$w/silence"
for n in mkvwrite avchead; do
    mkdir -p "$w/$n/src"
    cp "$here/../$n/package.blood" "$w/$n/"
    for src in "$here/../$n/src/"*.blood; do
        case $src in *_tests.blood) ;; *) cp "$src" "$w/$n/src/" ;; esac
    done
done
cp "$here/tests/silence.blood" "$w/silence/"
echo 'Workspace { toolchain: "0.0.21", members: ["mkvwrite", "avchead", "silence"] }' > "$w/workspace.blood"
echo 'Package { name: "silence", entry: "silence.main", deps: [Dep { name: "mkvwrite" }] }' > "$w/silence/package.blood"
(cd "$w" && "$blood" build silence.main --release -o "$f/driver")
"$f/driver" "$f"

while read -r name rate channels samples frames frame_ns delay; do
    d="$f/$name"
    [ -s "$d/both.mkv" ] || die "no output file"
    ffmpeg -v warning -nostdin -i "$d/both.mkv" -map 0 -f null - 2> "$d/log"
    [ ! -s "$d/log" ] || die "FFmpeg warns: $(cat "$d/log")"

    # The same packets, byte for byte, and the same video times as without audio.
    hashes="-show_data_hash md5 -show_entries packet=size,data_hash -of csv=p=0"
    ffprobe -v error $hashes "$d/a.mp4" | cut -d, -f1,2 > "$d/a.want"
    ffprobe -v error -select_streams a $hashes "$d/both.mkv" | cut -d, -f1,2 > "$d/a.got"
    cmp "$d/a.want" "$d/a.got" || die "audio packets changed"
    ff -i "$d/video.mkv" -f framemd5 "$d/v.want"
    ff -i "$d/both.mkv" -map 0:v -f framemd5 "$d/v.got"
    cmp "$d/v.want" "$d/v.got" || die "video changed"
    [ "$(grep -vc '^#' "$d/v.got")" = "$frames" ] || die "wrong number of frames"

    # Exactly the audible samples come out, all silent, starting at zero.
    ff -i "$d/both.mkv" -map 0:a -f s16le "$d/pcm"
    [ "$(wc -c < "$d/pcm")" -eq $((samples * channels * 2)) ] ||
        die "$(($(wc -c < "$d/pcm") / channels / 2)) samples, not $samples"
    [ "$(tr -d '\000' < "$d/pcm" | wc -c)" -eq 0 ] || die "not silent"
    # FFmpeg reports the first kept frame, whose time is rounded to 1 ms.
    ffprobe -v error -select_streams a -show_entries frame=pts_time -of csv=p=0 "$d/both.mkv" |
        awk -F, 'NR == 1 { exit !($1 >= -0.001 && $1 <= 0.001) }' || die "audio does not start at zero"

    # The duration is that of the longer track, give or take the 1 ms clock.
    ffprobe -v error -show_entries format=duration -of csv=p=0 "$d/both.mkv" |
        awk -v a="$samples" -v r="$rate" -v v="$frames" -v n="$frame_ns" '
            { want = a / r > v * n / 1e9 ? a / r : v * n / 1e9; e = $1 - want; exit !(e < 0.0015 && e > -0.0015) }' ||
        die "wrong duration"

    # Seeking lands on the same pictures, with audio from there to the end. FFmpeg skips the
    # priming again after a seek, on top of up to one packet. It does so with its own files too.
    for at in 0.5 1.0 1.79; do
        [ "$name" != longaudio ] || break
        for n in video both; do
            ff -copyts -ss "$at" -i "$d/$n.mkv" -map 0:v -f framemd5 "$d/$n.seek"
        done
        cmp "$d/video.seek" "$d/both.seek" || die "seeking to $at shows other frames"
        ff -ss "$at" -i "$d/both.mkv" -map 0:a -f s16le "$d/pcm"
        awk -v b="$(wc -c < "$d/pcm")" -v c="$channels" -v r="$rate" -v s="$samples" -v at="$at" -v d="$delay" \
            'BEGIN { e = b / c / 2 - (s - at * r); exit !(e < 0.0015 * r && e >= -1024 - d) }' ||
            die "seeking to $at loses audio"
    done
    echo "ok: $name, $samples samples at $rate Hz and $frames frames"
done < "$f/expected"
