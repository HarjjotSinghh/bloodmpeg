#!/bin/sh
# Builds a small driver in a private directory and runs the mp3 package against the installed LAME:
# exact lengths, sound quality, foreign files, damage, and decoding where LAME is missing.
set -eu
here=$(cd "$(dirname "$0")/.." && pwd)
f=$(mktemp -d "${TMPDIR:-/tmp}/bmpeg-mp3.XXXXXXXX")
trap 'rm -rf "$f"' EXIT
blood=${BLOOD:-$here/../.tools/blood}
root=$(cd "$here/.." && pwd)

# workspace DIR: copies of the packages and the driver.
workspace() {
    mkdir -p "$1/codec" "$1/sound" "$1/mp2dec" "$1/mp3dec" "$1/mp3" "$1/.blood"
    cp -R "$here/src" "$here/c" "$here/package.blood" "$1/mp3/"
    cp -R "$root/sound/src" "$root/sound/package.blood" "$1/sound/"
    for p in mp2dec mp3dec; do cp -R "$root/$p/src" "$root/$p/package.blood" "$1/$p/"; done
    rm -f "$1/sound/src/"*_tests.blood "$1/mp2dec/src/"*_tests.blood "$1/mp3dec/src/"*_tests.blood
    cp "$here/tests/codec.blood.in" "$1/codec/codec.blood"
    [ ! -d "$root/.blood/pkgs" ] || cp -R "$root/.blood/pkgs" "$1/.blood/"
    [ ! -f "$root/package.lock" ] || cp "$root/package.lock" "$1/"
    echo 'Workspace { toolchain: "0.0.21", members: ["sound", "mp2dec", "mp3dec", "mp3", "codec"] }' > "$1/workspace.blood"
    echo 'Package { name: "codec", entry: "codec.main", deps: [Dep { name: "sound" }, Dep { name: "mp3", allow_ffi: true }] }' \
        > "$1/codec/package.blood"
}

workspace "$f/real"
workspace "$f/none"
# The second driver looks where no library is.
sed 's#"/[^"]*lib[^"]*"#"/nonexistent"#g' "$here/c/mp3.c" > "$f/none/mp3/c/mp3.c"
(cd "$f/none" && "$blood" pkg lock && "$blood" build codec.main --release -o "$f/codec-none") &
none=$!
(cd "$f/real" && "$blood" pkg lock && "$blood" test mp3 && "$blood" build codec.main --release -o "$f/codec")
wait "$none"
python3 -I "$here/tests/check.py" "$f/codec" "$f/codec-none" "$f"
