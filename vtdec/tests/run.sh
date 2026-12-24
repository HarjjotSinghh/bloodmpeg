#!/bin/sh
# Encodes clips with FFmpeg in a private directory, decodes them with vtdec on the Mac's video
# hardware, and compares every sample with FFmpeg's software decoder. Then runs the Blood tests.
# FFmpeg is used here only, never by the module.
set -eu
here=$(cd "$(dirname "$0")/.." && pwd)
f=$(mktemp -d "${TMPDIR:-/tmp}/vtdec.XXXXXXXX")
trap 'rm -rf "$f"' EXIT
blood=${BLOOD:-$here/../.tools/blood}

# The driver is an application, so it gets a workspace of its own beside copies of the modules.
w="$f/workspace"
mkdir -p "$w/decode" "$w/mp4read/src" "$w/vtdec/src" "$w/vtdec/c"
cp "$here/../mp4read/package.blood" "$w/mp4read/"
cp "$here/../mp4read/src/mp4read.blood" "$w/mp4read/src/"
cp "$here/package.blood" "$w/vtdec/"
cp "$here/src/vtdec.blood" "$here/src/vtdec_tests.blood" "$w/vtdec/src/"
cp "$here/c/vtdec.c" "$w/vtdec/c/"
cp "$here/tests/decode.blood.in" "$w/decode/decode.blood"
echo 'Workspace { toolchain: "0.0.21", members: ["mp4read", "vtdec", "decode"] }' > "$w/workspace.blood"
echo 'Package { name: "decode", entry: "decode.main", deps: [Dep { name: "mp4read" }, Dep { name: "vtdec", allow_ffi: true }] }' \
    > "$w/decode/package.blood"
(cd "$w" && "$blood" check && "$blood" test vtdec && "$blood" build decode.main --release -o "$f/driver")

if [ "$(uname -s)" != Darwin ]; then
    echo "skipped: the hardware tests need macOS"
    exit 0
fi

ff() { ffmpeg -v error -nostdin -y "$@"; }
# clip NAME SIZE SECONDS FORMAT ENCODER-OPTIONS...
clip() {
    name=$1 size=$2 seconds=$3 format=$4
    shift 4
    ff -f lavfi -i "testsrc2=size=$size:rate=30:duration=$seconds,noise=alls=12:allf=t" \
        -pix_fmt "$format" -c:v libx264 "$@" "$f/$name.mp4"
}
clip high 642x362 2 yuv420p -profile:v high -bf 3 -b_strategy 0 -g 24 \
    -x264-params b-pyramid=normal:ref=4:weightb=1:weightp=2
clip main 642x362 2 yuv420p -profile:v main -bf 2 -b_strategy 0 -g 24 -x264-params ref=3
clip baseline 642x362 1 yuv420p -profile:v baseline
clip hd 1920x1080 0.5 yuv420p -profile:v high -bf 3 -b_strategy 0
clip full-range 642x362 1 yuvj420p -profile:v high -bf 2
clip slices 642x362 1 yuv420p -profile:v high -bf 2 -x264-params slices=4:cqm=jvt
# crop NAME LEFT TOP RIGHT BOTTOM, remuxed from Annex B, because a plain copy would leave the old
# size in the MP4 header.
crop() {
    ff -i "$f/baseline.mp4" -c copy -f h264 \
        -bsf:v "h264_mp4toannexb,h264_metadata=crop_left=$2:crop_top=$3:crop_right=$4:crop_bottom=$5" "$f/$1.h264"
    ff -framerate 30 -i "$f/$1.h264" -c copy "$f/$1.mp4"
}
crop cropped 0 0 20 22
crop cropped-left 6 0 20 22
crop cropped-top 0 10 20 22

for n in high main baseline hd full-range slices cropped; do
    "$f/driver" "$f/$n.mp4" "$f/$n.got"
    ff -i "$f/$n.mp4" -fps_mode passthrough -f rawvideo "$f/$n.want"
    cmp "$f/$n.want" "$f/$n.got"
    kinds=$(ffprobe -v error -show_entries frame=pict_type -of csv=p=0 "$f/$n.mp4" | tr -d ',\n' | cut -c1-12)
    echo "ok: $n, $(wc -c < "$f/$n.got" | tr -d ' ') bytes match FFmpeg ($kinds...)"
done

# refused NAME PATTERN
refused() {
    if reason=$("$f/driver" "$f/$1.mp4" "$f/$1.got" 2>&1); then echo "$1 was not refused" >&2; exit 1; fi
    case $reason in $2) ;; *) echo "$1: unexpected reason: $reason" >&2; exit 1 ;; esac
    echo "ok: $1 is refused: $reason"
}
# VideoToolbox would return the wrong part of these.
refused cropped-left "cropping at the left or top is not supported"
refused cropped-top "cropping at the left or top is not supported"
# Apple silicon has no hardware decoder for interlaced H.264, so the software one must not step in.
clip interlaced 640x480 1 yuv420p -profile:v high -bf 2 -flags +ilme+ildct -x264-params tff=1
refused interlaced "no hardware decoder is available for this video*"
