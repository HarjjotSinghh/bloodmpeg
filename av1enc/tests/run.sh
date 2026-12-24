#!/bin/sh
# Runs the Blood tests with SVT-AV1, then decodes streams from av1enc with FFmpeg and compares them
# with their source. Also checks builds that lack the SVT-AV1 headers or the library.
# FFmpeg is used here only, never by the module. It needs libdav1d.
set -eu
here=$(cd "$(dirname "$0")/.." && pwd)
f=$(mktemp -d "${TMPDIR:-/tmp}/av1enc.XXXXXXXX")
trap 'rm -rf "$f"' EXIT
blood=${BLOOD:-$here/../.tools/blood}

# workspace NAME SED-SCRIPT: a driver built from a copy of the module, with native/svtav1.c edited.
workspace() {
    w="$f/$1"
    mkdir -p "$w/driver" "$w/av1enc/src" "$w/av1enc/native"
    cp "$here/package.blood" "$w/av1enc/"
    cp "$here"/src/*.blood "$w/av1enc/src/"
    sed "$2" "$here/native/svtav1.c" > "$w/av1enc/native/svtav1.c"
    cp "$here/tests/driver.blood.in" "$w/driver/driver.blood"
    echo 'Workspace { toolchain: "0.0.21", members: ["av1enc", "driver"] }' > "$w/workspace.blood"
    echo 'Package { name: "driver", entry: "driver.main", deps: [Dep { name: "av1enc", allow_ffi: true }] }' \
        > "$w/driver/package.blood"
    (cd "$w" && "$blood" build driver.main --release -o "$w/run") > "$w/log" 2>&1 || { cat "$w/log"; return 1; }
}
workspace full ''
workspace no-headers 's/^#ifdef HAVE_SVT/#if 0/'
# Only the library paths change. They are the lines that start with a quote.
workspace no-library 's|^\( *\)"/|\1"/nonexistent/|; s|, "/usr/|, "/nonexistent/|g'
(cd "$f/full" && BMPEG_TEST_SVTAV1=1 "$blood" test av1enc)
run="$f/full/run"

ff() { ffmpeg -v error -nostdin -y "$@"; }
clip() { ff -f lavfi -i "testsrc2=size=$1:rate=$2:duration=$3,noise=alls=8:allf=t" -pix_fmt yuv420p "$4"; }
# refused TEXT COMMAND...: the command has to fail with a message that contains TEXT.
refused() {
    text=$1
    shift
    if "$@" 2> "$f/said"; then echo "accepted: $*"; exit 1; fi
    grep -qF "$text" "$f/said" || { cat "$f/said"; exit 1; }
}

# The second clip has a side that is not a multiple of 8. The third is longer than a keyframe interval.
clip 1280x720 30 1 "$f/hd.y4m"
clip 642x362 30000/1001 2 "$f/small.y4m"
clip 192x108 24000/1001 11 "$f/long.y4m"
for n in hd small long; do
    "$run" "$f/$n.y4m" "$f/$n.ivf" 1500000 2> "$f/said"
    test ! -s "$f/said" || { echo "SVT-AV1 wrote to standard error:"; cat "$f/said"; }
    ff -i "$f/$n.y4m" -f rawvideo "$f/raw"
    ff -c:v libdav1d -i "$f/$n.ivf" -fps_mode passthrough -f rawvideo "$f/got"
    test "$(wc -c < "$f/raw")" = "$(wc -c < "$f/got")"
    size=$(ffprobe -v error -select_streams v -show_entries stream=width,height -of csv=p=0:s=x "$f/$n.ivf")
    ffmpeg -nostdin -f rawvideo -s "$size" -i "$f/got" -f rawvideo -s "$size" -i "$f/raw" -lavfi psnr -f null - 2> "$f/psnr"
    grep -o 'average:[0-9.]*' "$f/psnr" | awk -F: -v n="$n" '{ print "ok: " n " PSNR " $2; found = $2 > 28 } END { exit !found }'
done
test "$(ffprobe -v error -show_entries stream=r_frame_rate -of csv=p=0 "$f/small.ivf")" = 30000/1001
keys=$(ffprobe -v error -show_entries packet=flags -of csv=p=0 "$f/long.ivf" | grep -c K)
test "$keys" -ge 3 || { echo "only $keys keyframes in 11 seconds"; exit 1; }

refused "built without AV1 encoding" "$f/no-headers/run" "$f/small.y4m" "$f/none" 0
refused "AV1 encoding needs SVT-AV1, which is not installed" "$f/no-library/run" "$f/small.y4m" "$f/none" 0
if [ "$(uname -s)" = Darwin ] && otool -L "$run" | grep -qi svt; then echo "the driver links to SVT-AV1"; exit 1; fi
echo "all AV1 encoder checks passed"
