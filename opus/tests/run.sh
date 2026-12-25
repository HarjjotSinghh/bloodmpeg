#!/bin/sh
# Checks the package against FFmpeg in both directions, in a private directory. FFmpeg is used here
# only, never by the package. Encoding needs libopus, and the test an FFmpeg built with it, and Python.
set -eu
here=$(cd "$(dirname "$0")/.." && pwd)
root=$(cd "$here/.." && pwd)
blood=${BLOOD:-$root/.tools/blood}
f=$(mktemp -d "${TMPDIR:-/tmp}/opus.XXXXXXXX")
trap 'rm -rf "$f"' EXIT

mkdir -p "$f/w/opus" "$f/w/opusconvert" "$f/w/.blood"
cp -R "$here/package.blood" "$here/src" "$here/c" "$f/w/opus/"
cp -R "$root/sound" "$root/opusdec" "$root/package.lock" "$f/w/"
# Only a program's root can provide the C side, so this cannot be a file of the package.
cat > "$f/w/opusconvert/convert.blood" <<'EOF'
// Converts one file: decode|encode BITRATE INPUT OUTPUT
namespace opusconvert

pub fn main() -> u8 needs { std.sys.Env, std.sys.Fs, std.sys.Stdio } {
    provide { opus.Native } {
        let a = std.os.args()
        try {
            let data = std.sys.Fs.read(a[2])?
            let rate = std.num.parse_u64(a[1])?
            std.sys.Fs.write(a[3], if a[0] == "encode" { opus.encode(data, rate)? } else { opus.decode(data)? })?
            0
        } catch {
            opus.Error { reason } => { std.sys.Stdio.eprintln(reason); 1 },
            _ => { std.sys.Stdio.eprintln("bad arguments or file"); 2 }
        }
    }
}
EOF
if [ -d "$root/.blood/pkgs" ]; then cp -R "$root/.blood/pkgs" "$f/w/.blood/"; fi
echo 'Workspace { toolchain: "0.0.21", members: ["opus", "opusdec", "sound", "opusconvert"] }' > "$f/w/workspace.blood"
echo 'Package { name: "opusconvert", entry: "opusconvert.main", deps: [Dep { name: "opus", allow_ffi: true }] }' \
    > "$f/w/opusconvert/package.blood"
(cd "$f/w" && "$blood" pkg fetch && "$blood" build opusconvert.main --release -o "$f/convert")
python3 -I "$here/tests/interop.py" "$f/convert" "$f"
