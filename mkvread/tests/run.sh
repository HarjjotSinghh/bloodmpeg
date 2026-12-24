#!/bin/sh
# Makes the FFmpeg fixtures in a private directory, runs the Blood tests on them, then has
# FFmpeg demux the VFW file that the tests wrote. FFmpeg is used here only, never by the module.
set -eu
here=$(cd "$(dirname "$0")/.." && pwd)
f=$(mktemp -d "${TMPDIR:-/tmp}/mkvread.XXXXXXXX")
trap 'rm -rf "$f"' EXIT
export MKVREAD_FIXTURES="$f"
export BLOOD_NO_VERDICT_CACHE=1
blood=${BLOOD:-$here/../.tools/blood}

ff() { ffmpeg -v error -nostdin -y "$@"; }
v3="-an -c:v ffv1 -level 3 -pix_fmt yuv420p"

ff -f lavfi -i testsrc2=size=64x48:rate=25 -frames:v 5 $v3 "$f/real.mkv"
ff -f lavfi -i testsrc2=size=322x242:rate=30000/1001 -frames:v 40 $v3 -slices 4 -coder range_tab \
   -cluster_time_limit 200 "$f/clusters.mkv"
ff -f lavfi -i testsrc2=size=64x48:rate=25 -frames:v 30 $v3 -cluster_time_limit 200 -live 1 \
   -f matroska pipe:1 > "$f/live.mkv"

# What the module must return, according to FFmpeg.
for n in real clusters live; do
    ff -i "$f/$n.mkv" -map 0:v -c copy -f data "$f/$n.packets"
    ffprobe -v error -show_entries packet=pts,size -of csv=p=0 "$f/$n.mkv" > "$f/$n.index"
    ffprobe -v error -show_streams -show_data "$f/$n.mkv" | grep -E '^[0-9a-f]{8}: ' | xxd -r > "$f/$n.config"
done

# What the module must refuse.
src="-f lavfi -i testsrc2=size=64x48:rate=25"
ff $src -frames:v 2 -c:v ffv1 -level 3 -pix_fmt yuv444p "$f/no-444.mkv"
ff $src -frames:v 2 -c:v ffv1 -level 3 -pix_fmt yuva420p "$f/no-alpha.mkv"
ff $src -frames:v 2 -c:v ffv1 -level 3 -pix_fmt yuv420p10le "$f/no-10bit.mkv"
ff $src -frames:v 2 -c:v ffv1 -level 1 -pix_fmt yuv420p "$f/no-level1.mkv"
ff $src -frames:v 2 -c:v ffvhuff -pix_fmt yuv420p "$f/no-codec.mkv"
ff $src -f lavfi -i anullsrc -t 0.1 -c:v ffv1 -level 3 -pix_fmt yuv420p "$f/no-audio.mkv"


cd "$here/.."
"$blood" test "$@"

# The VFW file must hold the same stream as real.mkv in FFmpeg's eyes, down to the pixels.
for n in real vfw; do ff -i "$f/$n.mkv" -f framemd5 "$f/$n.md5"; done
cmp "$f/real.md5" "$f/vfw.md5"
ffprobe -v error -show_entries stream=codec_name,codec_tag_string -of csv=p=0 "$f/vfw.mkv"
echo "ok: FFmpeg decodes the VFW fixture to the same frames"
