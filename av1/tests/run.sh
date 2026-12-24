#!/bin/sh
# Encodes synthetic AV1 files with FFmpeg, decodes them with the av1 package, and compares every
# frame with FFmpeg's decoder. FFmpeg is used here only, never by the module.
# Needs FFmpeg with libsvtav1 and libdav1d, the dav1d headers, and python3.
set -eu
here=$(cd "$(dirname "$0")/.." && pwd)
f=$(mktemp -d "${TMPDIR:-/tmp}/av1.XXXXXXXX")
trap 'rm -rf "$f"' EXIT
export BLOOD_NO_VERDICT_CACHE=1
blood=${BLOOD:-$here/../.tools/blood}

# Runs jobs side by side. finish waits for all of them, and fails if any did.
jobs=
start() { "$@" & jobs="$jobs $!"; }
finish() {
    failed=0
    for job in $jobs; do wait "$job" || failed=1; done
    jobs=
    [ "$failed" = 0 ]
}

unit() { (cd "$here/.." && "$blood" test av1 "$@"); }
start unit "$@"

# The driver is an application, so it gets a workspace of its own beside a copy of the module.
build() {
    w="$f/$1"
    mkdir -p "$w/av1" "$w/ivfdecode"
    cp -R "$here/package.blood" "$here/src" "$here/c" "$w/av1/"
    rm "$w/av1/src/av1_tests.blood"
    cp "$here/tests/ivfdecode.blood.in" "$w/ivfdecode/ivfdecode.blood"
    echo 'Workspace { toolchain: "0.0.21", members: ["av1", "ivfdecode"] }' > "$w/workspace.blood"
    echo 'Package { name: "ivfdecode", entry: "ivfdecode.main", deps: [Dep { name: "av1", allow_ffi: true }] }' \
        > "$w/ivfdecode/package.blood"
    if [ "$1" = without ]; then
        sed 's/"-Wall"/"-DBMPEG_NO_DAV1D", "-Wall"/' "$here/package.blood" > "$w/av1/package.blood"
    fi
    (cd "$w" && "$blood" build ivfdecode.main --release -o "$f/$1.bin")
}
start build with
start build without

ff() { ffmpeg -v error -nostdin -y "$@"; }

# NAME SIZE RATE FRAMES [FFMPEG_OPTIONS]
encode() {
    name=$1 size=$2 rate=$3 frames=$4
    shift 4
    ff -f lavfi -i "testsrc2=size=$size:rate=$rate" -frames:v "$frames" -pix_fmt yuv420p \
        -c:v libsvtav1 -preset 10 "$@" "$f/$name.ivf" 2> "$f/$name.log" || { cat "$f/$name.log"; exit 1; }
}

# NAME RATE: every frame must equal FFmpeg's, at the expected rate.
same() {
    "$f/with.bin" "$f/$1.ivf" "$f/$1.y4m"
    ff -c:v libdav1d -i "$f/$1.ivf" -fps_mode passthrough -f rawvideo "$f/$1.want"
    ff -i "$f/$1.y4m" -fps_mode passthrough -f rawvideo "$f/$1.got"
    [ -s "$f/$1.want" ]
    cmp "$f/$1.want" "$f/$1.got"
    got=$(ffprobe -v error -show_entries stream=r_frame_rate -of csv=p=0 "$f/$1.y4m")
    [ "$got" = "$2" ] || { echo "$1: rate $got, expected $2"; exit 1; }
    echo "ok: $1, $(head -n 1 "$f/$1.y4m")"
}

start encode plain 320x240 25 40
start encode ntsc 322x242 30000/1001 65 -g 20
start encode one 64x64 30 1
start encode grain 320x240 25 10 -svtav1-params film-grain=20
start encode full 320x240 25 5 -color_range pc
start encode tenbit 320x240 25 3 -pix_fmt yuv420p10le
start encode odd 128x96 25 5 -vf "format=yuv420p,crop=97:67:0:0:exact=1"
finish
same plain 25/1
same ntsc 30000/1001
same one 30/1
same grain 25/1
same full 25/1
same odd 25/1
head -n 1 "$f/full.y4m" | grep -q 'XCOLORRANGE=FULL'
head -n 1 "$f/plain.y4m" | grep -q 'XCOLORRANGE=LIMITED'

# WebM rounds timestamps to milliseconds.
ff -i "$f/ntsc.ivf" -c copy "$f/webm.webm"
ff -i "$f/webm.webm" -c copy "$f/webm.ivf"
same webm 30000/1001

# BINARY NAME MESSAGE
refused() {
    rm -f "$f/none.y4m"
    if "$f/$1.bin" "$f/$2.ivf" "$f/none.y4m" 2> "$f/message"; then echo "$2 was accepted"; exit 1; fi
    grep -qF "$3" "$f/message" || { echo "$2: $(cat "$f/message")"; exit 1; }
    [ ! -e "$f/none.y4m" ]
    echo "ok: refused, $(cat "$f/message")"
}
refused with tenbit "only 8-bit YUV420"
refused without plain "this build has no AV1 support"

python3 -I - "$f" <<'PY'
import random, struct, subprocess, sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
f = Path(sys.argv[1])
def frames(data):
    at, out = 32, []
    while at < len(data):
        size, pts = struct.unpack_from("<IQ", data, at)
        out.append(data[at + 12:at + 12 + size])
        at += 12 + size
    return out
def pack(head, packets):
    return head + b"".join(struct.pack("<IQ", len(p), i) + p for i, p in enumerate(packets))
plain = (f / "plain.ivf").read_bytes()
small = (f / "one.ivf").read_bytes()
a, b = frames(plain), frames(small)
(f / "cut.ivf").write_bytes(plain[:-1])
(f / "late.ivf").write_bytes(pack(plain[:32], a[1:]))
(f / "resize.ivf").write_bytes(pack(plain[:32], a[:1] + b))
# Damaged data may still decode, but must end with a status and never a crash.
rng = random.Random(1)
files = []
for i in range(60):
    packets = [bytearray(p) for p in a[:8]]
    for _ in range(rng.choice([1, 4, 40])):
        p = rng.choice(packets)
        p[rng.randrange(len(p))] = rng.randrange(256)
    files.append(f / f"damaged{i}.ivf")
    files[-1].write_bytes(pack(plain[:32], packets))
def run(path):
    r = subprocess.run([f / "with.bin", path, path.with_suffix(".y4m")], capture_output=True, timeout=60)
    assert r.returncode in (0, 1), (path.name, r.returncode, r.stderr)
    return r.returncode
with ThreadPoolExecutor(4) as pool:
    codes = list(pool.map(run, files))
print(f"ok: 60 damaged files, {codes.count(1)} refused, no crash")
PY
refused with cut "truncated IVF frame"
refused with late ""
refused with resize "picture format changes"
