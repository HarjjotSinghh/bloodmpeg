#!/bin/sh
# Encodes test patterns with FFmpeg, converts them both ways with convert.blood, then compares what
# FFmpeg reads from the results with the sources. FFmpeg is used here only, never by the module.
set -eu
here=$(cd "$(dirname "$0")/.." && pwd)
f=$(mktemp -d "${TMPDIR:-/tmp}/webm.XXXXXXXX")
trap 'rm -rf "$f"' EXIT
blood=${BLOOD:-$here/../.tools/blood}

export SVT_LOG=1 # errors only
ff() { ffmpeg -v error -nostdin -y "$@"; }
die() { echo "FAIL $name: $*" >&2; exit 1; }

# One line per packet: its hash and whether it is a keyframe.
packets() {
    ffprobe -v error -select_streams v -show_data_hash md5 -show_entries packet=flags,data_hash \
        -of csv=p=0 "$1" | sed 's/K[^,]*/K/; s/__[^,]*/_/'
}
# One line per decoded frame, without its time.
pictures() { ff -i "$1" -map 0:v -f framemd5 - | grep -v '^#' | sed 's/.*,//'; }
# Packet times in ms, counted from the first.
times() {
    ffprobe -v error -select_streams v -show_entries packet=pts_time -of csv=p=0 "$1" |
        awk -F, 'NR == 1 { a = $1 } { printf "%d\n", ($1 - a) * 1000 + 0.5 }'
}
field() { ffprobe -v error -select_streams v -show_entries "$1" -of csv=p=0 "$2" | tr -d ',\n'; }
quiet() {
    ffmpeg -v warning -nostdin -i "$1" -f null - 2> "$f/log"
    [ ! -s "$f/log" ] || die "FFmpeg warns about $1: $(cat "$f/log")"
}
refuse() {
    name=$1
    if "$f/convert" "$2" "$3" "$f/refused" 2> "$f/log"; then die "accepted"; fi
    [ "$(cat "$f/log")" = "$4" ] || die "refused with: $(cat "$f/log")"
    [ ! -e "$f/refused" ] || die "left an output file"
    echo "ok: $name is refused"
}

w="$f/work"
mkdir -p "$w/webm/src" "$w/convert"
cp "$here/package.blood" "$w/webm/"
for s in webm rate ivf codec demux mux; do cp "$here/src/$s.blood" "$w/webm/src/"; done
cp "$here/tests/convert.blood" "$w/convert/"
echo 'Workspace { toolchain: "0.0.21", members: ["webm", "convert"] }' > "$w/workspace.blood"
echo 'Package { name: "convert", entry: "convert.main", deps: [Dep { name: "webm" }] }' > "$w/convert/package.blood"
(cd "$w" && "$blood" build convert.main --release -o "$f/convert")

vp9="-c:v libvpx-vp9 -deadline realtime -cpu-used 8"
av1="-c:v libsvtav1 -preset 12"
# NAME RATE FRAMES SIZE FFMPEG_OPTIONS
while read -r name rate frames size options; do
    d="$f/$name"
    ff -f lavfi -i "testsrc2=size=$size:rate=$rate" -frames:v "$frames" $options "$d.webm"
    ff -i "$d.webm" -c copy "$d.copy.ivf"
    "$f/convert" to_ivf "$d.webm" "$d.ivf" || die "to_ivf refused it"
    "$f/convert" from_ivf "$d.ivf" "$d.made.webm" || die "from_ivf refused our IVF"
    "$f/convert" from_ivf "$d.copy.ivf" "$d.other.webm" || die "from_ivf refused FFmpeg's IVF"
    "$f/convert" to_ivf "$d.made.webm" "$d.back.ivf" || die "to_ivf refused our WebM"
    cmp "$d.ivf" "$d.back.ivf" || die "the way back changed it"

    # IVF: the packets that FFmpeg itself writes, the exact rate, and the frame count.
    packets "$d.copy.ivf" > "$f/want"
    packets "$d.ivf" > "$f/got"
    cmp "$f/want" "$f/got" || die "IVF packets differ"
    [ "$(wc -l < "$f/got")" -eq "$frames" ] || die "wrong number of frames"
    [ "$(field stream=r_frame_rate "$d.ivf")" = "$rate" ] || die "IVF rate is $(field stream=r_frame_rate "$d.ivf")"
    # WebM: the packets, keyframes and times of the source.
    packets "$d.webm" > "$f/want"
    times "$d.webm" > "$f/want.ms"
    pictures "$d.webm" > "$f/want.md5"
    [ "$(wc -l < "$f/want.md5")" -eq "$frames" ] || die "source does not decode"
    for made in made other; do
        packets "$d.$made.webm" > "$f/got"
        cmp "$f/want" "$f/got" || die "WebM packets differ ($made)"
        times "$d.$made.webm" > "$f/got.ms"
        paste "$f/want.ms" "$f/got.ms" | awk '{ e = $1 - $2; if (e * e > 1) exit 1 }' || die "times differ ($made)"
        [ "$(field stream=avg_frame_rate "$d.$made.webm")" = "$rate" ] || die "WebM rate is $(field stream=avg_frame_rate "$d.$made.webm")"
        awk -v got="$(field format=duration "$d.$made.webm")" -v n="$frames" -v r="$rate" \
            'BEGIN { split(r, p, "/"); e = got - n * p[2] / p[1]; exit !(e < 0.0011 && e > -0.0011) }' || die "wrong duration ($made)"
    done
    for made in ivf made.webm other.webm; do
        quiet "$d.$made"
        pictures "$d.$made" | cmp "$f/want.md5" - || die "pictures differ ($made)"
        same="stream=codec_name,profile,width,height,pix_fmt"
        [ "$(field $same "$d.$made")" = "$(field $same "$d.webm")" ] || die "stream differs ($made)"
    done
    # Cues lead to the same frames as in FFmpeg's file.
    for at in 0.3 1.1; do
        ff -ss "$at" -i "$d.webm" -frames:v 5 -f framemd5 - | grep -v '^#' | sed 's/.*,//' > "$f/want"
        ff -ss "$at" -i "$d.made.webm" -frames:v 5 -f framemd5 - | grep -v '^#' | sed 's/.*,//' > "$f/got"
        [ -s "$f/want" ] || die "nothing at $at"
        cmp "$f/want" "$f/got" || die "seeking to $at shows other frames"
    done
    echo "ok: $name, $frames frames at $rate"
done <<END
vp9 30000/1001 60 64x48 $vp9 -deadline good -g 20 -auto-alt-ref 1 -lag-in-frames 10
vp9long 25/1 325 64x48 $vp9 -g 300
vp9deep 24000/1001 48 64x48 $vp9 -g 20 -pix_fmt yuv420p10le
vp9full 60/1 100 66x50 $vp9 -g 20 -pix_fmt yuv444p
av1 30/1 60 64x64 $av1 -g 20
av1deep 24000/1001 48 130x98 $av1 -g 20 -pix_fmt yuv420p10le
END

# The same video as without audio, on request only.
name=sound
ff -f lavfi -i testsrc2=size=64x48:rate=24 -f lavfi -i anullsrc=r=48000:cl=mono -t 1 $vp9 -c:a libopus "$f/sound.webm"
ff -i "$f/sound.webm" -map 0:v -c copy "$f/mute.webm"
"$f/convert" to_ivf_without_audio "$f/sound.webm" "$f/sound.ivf" || die "refused"
"$f/convert" to_ivf "$f/mute.webm" "$f/mute.ivf" || die "refused without audio"
cmp "$f/sound.ivf" "$f/mute.ivf" || die "video differs"
echo "ok: audio is dropped on request"
refuse "audio" to_ivf "$f/sound.webm" "file has an audio track, use -an to drop it"

ff -f lavfi -i testsrc2=size=64x48:rate=25 -vf "select=not(eq(n\,9))" -fps_mode vfr -frames:v 30 $vp9 "$f/gap.webm"
refuse "a dropped frame" to_ivf "$f/gap.webm" "frame rate is not constant"
ff -i "$f/gap.webm" -c copy "$f/gap.ivf"
refuse "a dropped frame in IVF" from_ivf "$f/gap.ivf" "frame rate is not constant"
ff -f lavfi -i testsrc2=size=64x48:rate=25 -frames:v 5 -c:v libvpx "$f/vp8.webm"
refuse "VP8" to_ivf "$f/vp8.webm" "codec is not VP9 or AV1"
