#!/bin/sh
# Runs the Blood tests with libvpx, then compares every decoded sample with FFmpeg's own VP9 decoder,
# in both directions. Also checks builds that lack the libvpx headers or the library.
# FFmpeg is used here only, never by the module.
set -eu
here=$(cd "$(dirname "$0")/.." && pwd)
f=$(mktemp -d "${TMPDIR:-/tmp}/vp9.XXXXXXXX")
trap 'rm -rf "$f"' EXIT
blood=${BLOOD:-$here/../.tools/blood}

# workspace NAME SED-SCRIPT: a driver built from a copy of the module, with native/vpx.c edited.
workspace() {
    w="$f/$1"
    mkdir -p "$w/driver" "$w/vp9/src" "$w/vp9/native"
    cp "$here/package.blood" "$w/vp9/"
    cp "$here"/src/*.blood "$w/vp9/src/"
    sed "$2" "$here/native/vpx.c" > "$w/vp9/native/vpx.c"
    cp "$here/tests/driver.blood.in" "$w/driver/driver.blood"
    echo 'Workspace { toolchain: "0.0.21", members: ["vp9", "driver"] }' > "$w/workspace.blood"
    echo 'Package { name: "driver", entry: "driver.main", deps: [Dep { name: "vp9", allow_ffi: true }] }' \
        > "$w/driver/package.blood"
    (cd "$w" && "$blood" build driver.main --release -o "$w/run") > "$w/log" 2>&1 || { cat "$w/log"; return 1; }
}
workspace full '' & full=$!
workspace no-headers 's/^#ifdef HAVE_VPX/#if 0/' & headers=$!
workspace no-library 's|"/usr/|"/nonexistent/|g; s|"/opt/|"/nonexistent/|g; s|^#include "/nonexistent/|#include "/opt/|; s|__has_include("/nonexistent/|__has_include("/opt/|' & library=$!
wait $full; wait $headers; wait $library
(cd "$f/full" && BMPEG_TEST_VPX=1 "$blood" test vp9) & tests=$!
run="$f/full/run"

ff() { ffmpeg -v error -nostdin -y "$@"; }
clip() { ff -f lavfi -i "testsrc2=size=$1:rate=$2:duration=$3,noise=alls=8:allf=t" -pix_fmt "$4" "$5"; }
# refused TEXT COMMAND...: the command has to fail with a message that contains TEXT.
refused() {
    text=$1
    shift
    if "$@" 2> "$f/said"; then echo "accepted: $*"; exit 1; fi
    grep -qF "$text" "$f/said" || { cat "$f/said"; exit 1; }
}
same() { cmp "$1" "$2" && echo "ok: $3"; }

clip 642x362 30000/1001 2 yuv420p "$f/small.y4m"
clip 1920x1080 30 0.4 yuv420p "$f/hd.y4m"

# Streams from FFmpeg, decoded here. Two passes with a hidden reference frame, tiles, and
# error resilient mode.
ff -i "$f/small.y4m" -c:v libvpx-vp9 -b:v 800k -pass 1 -passlogfile "$f/log" -f null -
ff -i "$f/small.y4m" -c:v libvpx-vp9 -b:v 800k -pass 2 -passlogfile "$f/log" -auto-alt-ref 1 -lag-in-frames 25 "$f/altref.ivf"
ff -i "$f/hd.y4m" -c:v libvpx-vp9 -b:v 4M -tile-columns 2 -cpu-used 5 "$f/tiles.ivf"
ff -i "$f/small.y4m" -c:v libvpx-vp9 -b:v 800k -error-resilient 1 -lag-in-frames 0 -cpu-used 5 "$f/resilient.ivf"
for n in altref tiles resilient; do
    "$run" decode "$f/$n.ivf" "$f/$n.y4m"
    ff -c:v vp9 -i "$f/$n.ivf" -fps_mode passthrough -f rawvideo "$f/want"
    ff -i "$f/$n.y4m" -fps_mode passthrough -f rawvideo "$f/got"
    same "$f/want" "$f/got" "decode $n"
done
head -n 1 "$f/altref.y4m" | grep -qF 'W642 H362 F30000:1001 '

# Streams from here, decoded by FFmpeg and here.
for n in small hd; do
    "$run" encode "$f/$n.y4m" "$f/$n.ivf" 1500000
    "$run" decode "$f/$n.ivf" "$f/$n.back"
    ff -c:v vp9 -i "$f/$n.ivf" -fps_mode passthrough -f rawvideo "$f/want"
    ff -f yuv4mpegpipe -i "$f/$n.back" -fps_mode passthrough -f rawvideo "$f/got"
    same "$f/want" "$f/got" "encode $n"
    ff -i "$f/$n.y4m" -f rawvideo "$f/raw"
    test "$(wc -c < "$f/raw")" = "$(wc -c < "$f/got")"
done
ffmpeg -nostdin -f yuv4mpegpipe -i "$f/small.back" -i "$f/small.y4m" -lavfi psnr -f null - 2> "$f/psnr"
grep -o 'average:[0-9.]*' "$f/psnr" | awk -F: '{ print "ok: PSNR " $2; exit !($2 > 28) }'

ff -i "$f/small.y4m" -frames:v 2 -pix_fmt yuv444p -c:v libvpx-vp9 "$f/444.ivf"
refused "only 8-bit 4:2:0 VP9 is supported" "$run" decode "$f/444.ivf" "$f/none"
refused "built without VP9" "$f/no-headers/run" decode "$f/small.ivf" "$f/none"
refused "built without VP9" "$f/no-headers/run" encode "$f/small.y4m" "$f/none" 0
refused "VP9 needs libvpx, which is not installed" "$f/no-library/run" decode "$f/small.ivf" "$f/none"
refused "VP9 needs libvpx, which is not installed" "$f/no-library/run" encode "$f/small.y4m" "$f/none" 0
if [ "$(uname -s)" = Darwin ] && otool -L "$run" | grep -q vpx; then echo "the driver links to libvpx"; exit 1; fi
wait $tests
echo "all VP9 checks passed"
