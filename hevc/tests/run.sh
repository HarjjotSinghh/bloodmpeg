#!/bin/sh
# Encodes clips with FFmpeg in a private directory, decodes them with hevc on this Mac, and compares
# every sample with FFmpeg's software decoder. Then checks what is refused.
# FFmpeg is used here only, never by the module.
set -eu
here=$(cd "$(dirname "$0")/.." && pwd)
f=$(mktemp -d "${TMPDIR:-/tmp}/hevc.XXXXXXXX")
trap 'rm -rf "$f"' EXIT
blood=${BLOOD:-$here/../.tools/blood}

# The driver is an application, so it gets a workspace of its own beside a copy of the module. The
# unit tests get another, so that both can be compiled at once.
workspace() {
    mkdir -p "$1/decode" "$1/hevc"
    cp -R "$here/package.blood" "$here/src" "$here/native" "$1/hevc/"
    cp "$here/tests/decode.blood.in" "$1/decode/decode.blood"
    echo 'Workspace { toolchain: "0.0.21", members: ["hevc", "decode"] }' > "$1/workspace.blood"
    echo 'Package { name: "decode", entry: "decode.main", deps: [Dep { name: "hevc", allow_ffi: true }] }' \
        > "$1/decode/package.blood"
}
unit_tests() { workspace "$f/unit"; cd "$f/unit"; "$blood" check; "$blood" test hevc; }
driver() { workspace "$f/build"; cd "$f/build"; "$blood" build decode.main --release -o "$f/driver"; }

# Runs the named functions side by side, prints what each one wrote, and stops if any failed.
together() {
    pids=
    for job in "$@"; do
        (set -eu; "$job") > "$f/$job.log" 2>&1 &
        pids="$pids $!"
    done
    bad=0
    for pid in $pids; do wait "$pid" || bad=1; done
    for job in "$@"; do cat "$f/$job.log"; done
    [ "$bad" = 0 ] || { echo "HEVC checks failed" >&2; exit 1; }
}
together unit_tests driver

if [ "$(uname -s)" != Darwin ]; then
    echo "skipped: decoding needs macOS"
    exit 0
fi

ff() { ffmpeg -v error -nostdin -y "$@"; }
# clip NAME SIZE FRAMES FORMAT X265-PARAMS [OPTIONS...]
clip() {
    name=$1 size=$2 count=$3 format=$4 params=$5
    shift 5
    ff -f lavfi -i "testsrc2=size=$size:rate=30,noise=alls=12:allf=t" -frames:v "$count" \
        -pix_fmt "$format" -c:v libx265 -preset fast -x265-params "log-level=error:pools=2:$params" "$@" \
        -f hevc "$f/$name.hevc"
}
# same NAME
same() {
    "$f/driver" "$f/$1.hevc" "$f/$1.y4m"
    # FFmpeg reads the module's Y4M too, which checks the header and the frame marks.
    ff -i "$f/$1.y4m" -f rawvideo "$f/$1.got"
    ff -i "$f/$1.hevc" -fps_mode passthrough -f rawvideo "$f/$1.want"
    cmp "$f/$1.want" "$f/$1.got"
    echo "ok: $1, $(wc -c < "$f/$1.got" | tr -d ' ') bytes match FFmpeg, $(head -n 1 "$f/$1.y4m")"
}
# refused NAME PATTERN
refused() {
    if reason=$("$f/driver" "$f/$1.hevc" "$f/$1.y4m" 2>&1); then echo "$1 was not refused"; return 1; fi
    case $reason in $2) ;; *) echo "$1: unexpected reason: $reason"; return 1 ;; esac
    echo "ok: $1 is refused: $reason"
}

open_groups() {
    clip open-gop 640x360 90 yuv420p "keyint=24:min-keyint=24:open-gop=1:bframes=4:b-pyramid=1:ref=4:scenecut=0:repeat-headers=1"
    same open-gop
    # Cut at the second random access picture, whose leading pictures lost their references.
    python3 -I - "$f/open-gop.hevc" "$f/cut.hevc" <<'END'
import sys
data = open(sys.argv[1], "rb").read()
first = data.index(b"\0\0\1\x40\1")
cut = data[data.index(b"\0\0\1\x40\1", first + 3):]
assert b"\0\0\1\x2a\1" in cut, "expected a CRA picture"
assert b"\0\0\1\x10\1" in cut or b"\0\0\1\x12\1" in cut, "expected leading pictures"
open(sys.argv[2], "wb").write(cut)
END
    same cut
    # Pictures 24 to 89 are left.
    [ "$(wc -c < "$f/cut.got")" -eq $((66 * 640 * 360 * 3 / 2)) ] || { echo "cut: wrong picture count"; return 1; }
    # An end of sequence unit makes the second random access picture start afresh. FFmpeg then drops
    # the pictures it has not shown yet, as a player may. This module keeps them, so the result has
    # to be both parts, which were compared with FFmpeg above.
    printf '\000\000\001\110\001' > "$f/end"
    cat "$f/open-gop.hevc" "$f/end" "$f/cut.hevc" > "$f/ended.hevc"
    "$f/driver" "$f/ended.hevc" "$f/ended.y4m"
    ff -i "$f/ended.y4m" -f rawvideo "$f/ended.got"
    cat "$f/open-gop.got" "$f/cut.got" | cmp - "$f/ended.got"
    echo "ok: ended keeps every picture of both parts"
    clip slices 640x360 40 yuv420p "slices=4:bframes=3:aud=1:hrd=1:vbv-maxrate=4000:vbv-bufsize=4000"
    same slices
}
closed_groups() {
    clip closed-gop 640x360 60 yuv420p "keyint=20:min-keyint=20:open-gop=0:bframes=3:weightb=1:repeat-headers=1"
    same closed-gop
    cat "$f/closed-gop.hevc" "$f/closed-gop.hevc" > "$f/joined.hevc"
    same joined
    clip layers 640x360 60 yuv420p "temporal-layers=3:bframes=3"
    same layers
    clip ten-bit 640x360 5 yuv420p10le "bframes=0"
    refused ten-bit "only the HEVC Main profile is supported"
    clip chroma 640x360 5 yuv444p "bframes=0"
    refused chroma "only * is supported"
}
sizes() {
    clip low-delay 640x360 40 yuv420p "bframes=0:keyint=-1"
    same low-delay
    clip hd 1920x1080 30 yuv420p "bframes=3"
    same hd
    cat "$f/low-delay.hevc" "$f/hd.hevc" > "$f/changed.hevc"
    refused changed "parameter sets change inside the video"
}
headers() {
    # Long enough for the order count to wrap.
    clip long 128x64 600 yuv420p "keyint=-1:bframes=3"
    same long
    clip cropped 642x362 30 yuv420p "bframes=3"
    same cropped
    ff -i "$f/cropped.hevc" -c copy -bsf:v hevc_metadata=crop_left=4:crop_top=4 "$f/crop-left.hevc"
    refused crop-left "cropping at the left or top is not supported"
    clip full-range 640x360 30 yuv420p "range=full:bframes=2" -color_range pc
    same full-range
}
together open_groups closed_groups sizes headers
echo "all HEVC checks passed"
