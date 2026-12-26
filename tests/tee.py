"""Compare tee slave selection, timestamps and output failures with FFmpeg 9.1."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

BINARY = str(Path(sys.argv[1]).resolve())


def call(*args):
    env = {**os.environ, "PATH": "/nonexistent"} if args[0] == BINARY else None
    return subprocess.run(args, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=45)


def ff(*args):
    return call("ffmpeg", "-nostdin", "-y", "-v", "error", *args)


def probe(path):
    p = call("ffprobe", "-v", "error", "-of", "json", "-show_streams", "-show_packets",
             "-show_data_hash", "sha256", path)
    assert p.returncode == 0 and not p.stderr, (path, p.stderr[-300:])
    obj = json.loads(p.stdout)
    return [(s, [p for p in obj["packets"] if p["stream_index"] == s["index"]]) for s in obj["streams"]]


def compare(actual, expected):
    ours, ref = probe(actual), probe(expected)
    assert len(ours) == len(ref) > 0, (actual, len(ours), len(ref))
    for i, ((a, packets), (b, wanted)) in enumerate(zip(ours, ref)):
        for key in ["codec_type", "codec_name", "sample_rate", "channels", "width", "height"]:
            assert a.get(key) == b.get(key), (actual, i, key, a.get(key), b.get(key))
        assert len(packets) == len(wanted) > 0, (actual, i, len(packets), len(wanted))
        for k, (p, q) in enumerate(zip(packets, wanted)):
            assert p["data_hash"] == q["data_hash"], (actual, i, k, "payload", p["size"], q["size"])
            for key in ("pts_time", "dts_time"):
                if key in q:
                    assert abs(float(p[key]) - float(q[key])) <= 0.001, (actual, i, k, key, p[key], q[key])


def copy(spec, outputs, maps="0", src="av.mp4"):
    args = ["-i", src]
    for m in maps.split():
        args.extend(["-map", m])
    args.extend(["-c", "copy", "-f", "tee"])
    expected = ff(*args, spec.replace("@", "ref-"))
    assert expected.returncode == 0, expected.stderr[:400]
    actual = call(BINARY, "-y", *args, spec.replace("@", "got-"))
    assert actual.returncode == 0, actual.stderr[-400:]
    for name in outputs.split():
        compare("got-" + name, "ref-" + name)
    if "missing/" in spec:
        assert b"missing/" in actual.stderr and b"missing/" in expected.stderr


def failed(spec, oracle=True):
    args = ["-i", "av.mp4", "-map", "0", "-c", "copy", "-f", "tee"]
    if oracle:
        ref = ff(*args, spec.replace("@", "ref-"))
        assert ref.returncode != 0, spec
    ours = call(BINARY, "-y", *args, spec.replace("@", "got-"))
    assert ours.returncode == 1 and b"bmpeg:" in ours.stderr, (spec, ours.returncode, ours.stderr)
    assert not Path("got-never.mp4").exists()


def guard():
    args = ["-i", "av.mp4", "-map", "0", "-c", "copy", "-f", "tee"]
    src = Path("av.mp4")
    old = src.read_bytes()
    Path("exists.mp4").write_bytes(b"keep")
    Path("alias.mp4").hardlink_to(src)
    Path("link.mp4").symlink_to(src)
    for file in ["exists.mp4", "alias.mp4", "link.mp4", "av.mp4", "guard.mp4", "./guard.mp4"]:
        flags = [] if file == "exists.mp4" else ["-y"]
        p = call(BINARY, *flags, *args, f"[select=v]guard.mp4|[onfail=ignore:select=a]{file}")
        assert p.returncode == 1 and not Path("guard.mp4").exists(), (file, p.stderr)
        assert src.read_bytes() == old and Path("exists.mp4").read_bytes() == b"keep"
    for extra in ("[f=null]-", "[f=segment]seg%03d.ts"):
        p = call(BINARY, "-y", *args, f"guard.mp4|./guard.mp4|{extra}")
        assert p.returncode == 1 and b"twice" in p.stderr, (extra, p.stderr)
        assert not Path("guard.mp4").exists() and not list(Path(".").glob("seg*.ts"))


def cases():
    yield copy, "[select=v]@v.mkv|[select=a]@a.mp4", "v.mkv a.mp4"
    yield copy, "[select=v:f=matroska]@v.bin|[select=a:f=mp4]@a.bin", "v.bin a.bin"
    yield copy, "[select=v:f=mpegts]@v.ts|[select=a:f=ipod]@a.m4a", "v.ts a.m4a", "0:v 0:a:0"
    yield copy, "[select=a:f=adts]@a.aac|[select=v]@p.mkv", "a.aac p.mkv", "0:v 0:a:1"
    yield copy, "[select=a:f=mpegts]@a.ts|[select=v]@p.mp4", "a.ts p.mp4", "0:v 0:a:0"
    yield copy, r"[select='a\:1']@second.m4a|[select='a\:0']@first.mp4", "second.m4a first.mp4"
    yield copy, r"[select=a\\:1]@reordered.m4a|[select=0]@first.m4a", "reordered.m4a first.m4a", "0:a:1 0:v 0:a:0"
    yield copy, r"[select=v,a\\:1]@mix.mp4|[select=2]@index.m4a", "mix.mp4 index.m4a"
    yield copy, "[select=a]@from-mkv.mp4|[select=v]@from-mkv.mkv", "from-mkv.mp4 from-mkv.mkv", "0", "av.mkv"
    # A TS stream tag is incompatible with the MP4 slave in FFmpeg 9.1.
    yield copy, "[select=v]@from-ts.ts|[select=a]@from-ts.aac", "from-ts.ts from-ts.aac", "0", "av.ts"
    yield copy, "[f=mpegts]@both.ts|[select=v]@other.mkv", "both.ts other.mkv", "0:v 0:a:0"
    yield copy, "[select=a]@only.m4a|[f=adts]@only.aac", "only.m4a only.aac", "0:a", "only.m4a"
    yield copy, "[onfail=ignore]missing/@bad.mp4|[select=v:onfail=abort]@ok.mp4", "ok.mp4"
    yield copy, "[select=v]@ok.mkv|[onfail=ignore:select=v]missing/@bad.mkv", "ok.mkv"
    yield failed, "[onfail=abort]missing/@fail.mp4|@never.mp4"
    yield failed, "missing/@fail.mp4|@never.mp4"
    yield failed, "[onfail=ignore]missing/@a.mp4|[onfail=ignore]missing/@b.mkv"
    yield failed, "[select=x]@bad.mp4|@never.mp4"
    yield failed, "[onfail=wrong]@bad.mp4|@never.mp4"
    yield failed, "[unknown=x]@bad.mp4|@never.mp4"
    yield failed, "[f=badformat]@bad.mp4|@never.mp4"
    yield failed, "[onfail=ignore:f=badformat]@bad.mp4|@never.mp4", False
    yield failed, r"[select=a\\:9]@bad.mp4|@never.mp4"
    yield failed, "[select=a:1]@bad.mp4|@never.mp4", False
    yield failed, "[use_fifo=1]@bad.mp4|@never.mp4", False
    yield failed, "[select=v:select=a]@bad.mp4|@never.mp4", False
    yield failed, "[select=a@bad.mp4|@never.mp4", False
    yield failed, "[onfail=ignore]missing/@a.mp4", True
    yield guard,


def main():
    r = ff("-f", "lavfi", "-i", "testsrc2=s=96x64:r=25:d=1.2",
           "-f", "lavfi", "-i", "sine=sample_rate=48000:d=1.2",
           "-f", "lavfi", "-i", "sine=frequency=910:sample_rate=44100:d=1.2",
           "-map", "0:v", "-map", "1:a", "-map", "2:a", "-c:v", "libx264", "-bf", "2", "-c:a", "aac", "av.mp4")
    assert r.returncode == 0, r.stderr
    for name in ["av.ts", "av.mkv", "only.m4a"]:
        r = ff("-i", "av.mp4", *([] if name == "only.m4a" else ["-map", "0:v"]), "-map", "0:a:0", "-c", "copy", name)
        assert r.returncode == 0, r.stderr
    passed = errors = 0
    for fn, *args in cases():
        try:
            fn(*args)
            passed += 1
        except Exception as e:
            errors += 1
            print("FAIL", fn.__name__, args, repr(e)[:500])
    print(f"{passed} cases passed")
    if errors:
        raise SystemExit(f"{errors} cases failed")


with tempfile.TemporaryDirectory(prefix="bmpeg-tee-") as tmp:
    os.chdir(tmp)
    main()
