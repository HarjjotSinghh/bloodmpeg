#!/bin/sh
# Makes the FFmpeg fixtures in a private directory, has roundtrip.blood pass AAC tracks through
# mkvwrite and mkvread, runs the Blood tests, then has FFmpeg demux the VFW file that they wrote.
# FFmpeg is used here only, never by the module.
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
ff $src -f lavfi -i anullsrc -t 0.1 -c:v ffv1 -level 3 -pix_fmt yuv420p -c:a ac3 "$f/no-audio.mkv"
silence="-f lavfi -i anullsrc=r=48000:cl=stereo"
printf '1\n00:00:00,000 --> 00:00:00,050\ntext\n' > "$f/text.srt"
ff $src $silence -t 0.1 -c:v ffv1 -level 3 -pix_fmt yuv420p -c:a aac "$f/aac.mkv"
ff -i "$f/aac.mkv" -map 0:a -c copy "$f/no-video.mkv"
ff -i "$f/aac.mkv" -map 0:v -map 0:v -c copy "$f/no-two-videos.mkv"
ff -i "$f/aac.mkv" -map 0:a -map 0:a -c copy "$f/no-two-sounds.mkv"
ff -i "$f/aac.mkv" -map 0:v -map 0:a -map 0:a -c copy "$f/no-three.mkv"
ff -i "$f/real.mkv" -i "$f/text.srt" -map 0:v -map 1:s -c:v copy -c:s srt "$f/no-text.mkv"

# NAME FRAMES RATE LAYOUT SILENT_SAMPLES [FFMPEG_OPTIONS]: silence in an MP4, and FFV1 video.
mkdir "$f/aac"
cases=
make_aac_fixture() {
    name=$1 frames=$2 rate=$3 layout=$4 samples=$5
    shift 5
    # A limit on the frames would end the sound with them.
    ff $src -f lavfi -i "anullsrc=r=$rate:cl=$layout" \
        -filter_complex "[0:v]trim=end_frame=$frames[v];[1:a]atrim=end_sample=$samples[a]" \
        -map '[v]' -map '[a]' -c:v libx264 -pix_fmt yuv420p -c:a aac "$@" "$f/aac/$name.mp4"
    ff $src -frames:v "$frames" $v3 -g 1 "$f/aac/$name.video.mkv"
    cases="$cases $name"
}
make_aac_fixture stereo 5 48000 stereo 9600
make_aac_fixture mono 25 44100 mono 44101
make_aac_fixture low 10 8000 mono 3200
make_aac_fixture high 10 96000 stereo 38000
make_aac_fixture surround 10 48000 5.1 19000
make_aac_fixture long 5 48000 stereo 300000
make_aac_fixture untrimmed 6 48000 stereo 11264 -use_editlist 0

# The driver is an application, so it gets a workspace of its own beside copies of the modules.
w="$f/workspace"
mkdir -p "$w/roundtrip"
for n in mkvread mkvwrite mp4read avchead; do
    mkdir -p "$w/$n/src"
    cp "$here/../$n/package.blood" "$w/$n/"
    # Every source file of the module, because mp4read has more than one. The tests stay out.
    for src in "$here/../$n/src/"*.blood; do
        case $src in *_tests.blood) ;; *) cp "$src" "$w/$n/src/" ;; esac
    done
done
cp "$here/../package.lock" "$w/"
cp "$here/tests/roundtrip.blood" "$w/roundtrip/"
echo 'Workspace { toolchain: "0.0.21", members: ["mkvread", "mkvwrite", "mp4read", "avchead", "roundtrip"] }' > "$w/workspace.blood"
echo 'Package { name: "roundtrip", entry: "roundtrip.main", deps: [Dep { name: "mkvread" }, Dep { name: "mkvwrite" }, Dep { name: "mp4read" }] }' \
    > "$w/roundtrip/package.blood"
(cd "$w" && "$blood" build roundtrip.main --release -o "$f/driver")

# mkvread has to agree with mp4read, which the driver checks, and with FFmpeg on the same file.
cd "$f/aac"
"$f/driver" $cases
for n in $cases; do
    probe="ffprobe -v error -select_streams a -of csv=p=0"
    ff -i "$n.mkv" -map 0:a -c copy -f data "$n.packets"
    ffprobe -v error -select_streams a -show_streams -show_data "$n.mkv" | grep -E '^[0-9a-f]{8}: ' | xxd -r > "$n.config"
    $probe -show_entries stream=sample_rate,channels "$n.mkv" > "$n.format"
    # FFmpeg has subtracted the delay already.
    $probe -show_entries packet=pts,size "$n.mkv" | awk -F, 'NR == 1 { first = $1 } { print $1 - first "," $2 }' > "$n.index"
    $probe -show_entries packet_side_data=skip_samples,discard_padding "$n.mkv" |
        awk -F, '{ start += $1; end += $2 } END { print start + 0, end + 0 }' > "$n.trim"
    for part in packets config format index trim; do cmp "$n.$part" "$n.got.$part"; done
    echo "ok: $n, $(wc -l < "$n.index" | tr -d ' ') AAC packets, samples trimmed: $(cat "$n.trim")"
done
cp stereo.mkv "$f/sound.mkv"

cd "$here/.."
"$blood" test "$@"

# The VFW file must hold the same stream as real.mkv in FFmpeg's eyes, down to the pixels.
for n in real vfw; do ff -i "$f/$n.mkv" -f framemd5 "$f/$n.md5"; done
cmp "$f/real.md5" "$f/vfw.md5"
ffprobe -v error -show_entries stream=codec_name,codec_tag_string -of csv=p=0 "$f/vfw.mkv"
echo "ok: FFmpeg decodes the VFW fixture to the same frames"
