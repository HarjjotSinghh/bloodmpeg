"""Time complete CLI invocations on identical local files. No third-party Python packages."""
import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
from time import perf_counter_ns

RUNS = 8
# Label, input, options shared by both programs, output, expected video frames.
JOBS = [
    ("Copy MP4", "clip.mp4", ["-c", "copy"], "copy.mp4", 50),
    ("Flip Y4M", "clip.y4m", ["-vf", "hflip"], "flip.y4m", 50),
    ("Trim H.264", "clip.mp4", ["-ss", "1", "-t", "0.4"], "cut.y4m", 10),
    ("Decode H.264", "clip.mp4", [], "frames.y4m", 50),
]
FIXTURE = ["-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25", "-frames:v", "50",
           "-pix_fmt", "yuv420p", "-c:v", "libx264", "-crf", "23", "-x264-params",
           "threads=1:keyint=25:min-keyint=25:scenecut=0:bframes=3:b-adapt=0:ref=3", "clip.mp4"]


def sha(data):
    return hashlib.sha256(data).hexdigest()


def signature(path, count, width=320, height=180):
    """Ignore container headers, never the frame rate, frame content or packet timing."""
    if path.suffix == ".mp4":
        raw = subprocess.check_output([
            "ffprobe", "-v", "error", "-show_entries",
            "packet=pts_time,dts_time,duration_time,flags,data_hash", "-show_data_hash",
            "sha256", "-of", "json", path], timeout=30)
        packets = json.loads(raw)["packets"]
        if len(packets) != count or any("data_hash" not in p or "pts_time" not in p for p in packets):
            raise ValueError("incomplete MP4 packet list")
        return sha(json.dumps(packets, sort_keys=True).encode())
    with path.open("rb") as stream:
        fields = stream.readline().split()
        required = {f"W{width}".encode(), f"H{height}".encode(), b"F25:1"}
        chroma = next((f for f in fields if f.startswith(b"C")), b"C420jpeg")
        if (not fields or fields[0] != b"YUV4MPEG2" or not required <= set(fields)
                or chroma not in (b"C420", b"C420jpeg", b"C420mpeg2", b"C420paldv")):
            raise ValueError(f"unexpected Y4M format: {fields}")
        digest = hashlib.sha256()
        size = width * height * 3 // 2
        for _ in range(count):
            if stream.readline().split()[:1] != [b"FRAME"]:
                raise ValueError("missing frame")
            pixels = stream.read(size)
            if len(pixels) != size:
                raise ValueError("incomplete picture")
            digest.update(pixels)
        if stream.read(1):
            raise ValueError("unexpected extra frame")
        return digest.hexdigest()


HD_SIZES = [(1280, 720), (1920, 1080)]


def hd_fixture(width, height):
    return ["-f", "lavfi", "-i", f"testsrc2=size={width}x{height}:rate=25",
            "-frames:v", "100", *FIXTURE[6:-1], f"{height}p.mp4"]


def measure(folder, binary, hd=False):
    ff = [shutil.which("ffmpeg") or "ffmpeg", "-nostdin", "-v", "error"]
    if hd:
        fixture = [hd_fixture(w, h) for w, h in HD_SIZES]
        for command in fixture:
            subprocess.run([*ff, *command], cwd=folder, check=True, timeout=90)
        jobs = [(f"H.264 {h}p", f"{h}p.mp4", [], "frames.y4m", 100, w, h) for w, h in HD_SIZES]
    else:
        fixture = FIXTURE
        subprocess.run([*ff, *FIXTURE], cwd=folder, check=True, timeout=30)
        subprocess.run([*ff, "-i", "clip.mp4", "clip.y4m"], cwd=folder, check=True, timeout=30)
        jobs = [(*job, 320, 180) for job in JOBS]
    fingerprint = sha(binary.read_bytes())
    results = []
    for label, source, options, output, frames, width, height in jobs:
        args = ["-i", source, *options, output]
        target = folder / output
        expected = signature(folder / source, frames) if output.endswith(".mp4") else None
        times = {"bmpeg": [], "ffmpeg": []}
        commands = [("ffmpeg", [*ff, *args]), ("bmpeg", [str(binary), *args])]
        # One checked warmup per program. Alternate first place for all measured pairs.
        for pair in range(RUNS + 1):
            for tool, cmd in (commands if pair % 2 == 0 else commands[::-1]):
                start = perf_counter_ns()
                result = subprocess.run(cmd, cwd=folder, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.PIPE, timeout=60)
                elapsed = perf_counter_ns() - start
                if result.returncode:
                    raise RuntimeError(f"{label} ({tool}): {result.stderr.decode(errors='replace')}")
                actual = signature(target, frames, width, height)
                if expected is None:
                    expected = actual  # FFmpeg warmup, for pixel comparisons.
                if expected != actual:
                    raise ValueError(f"{label} ({tool}): output differs on pair {pair}")
                target.unlink()
                if pair:
                    times[tool].append(elapsed)
        print(label, *(f"{tool} {median(t)/1e6:.2f} ms" for tool, t in times.items()), flush=True)
        results.append(dict(label=label, args=args, frames=frames, output_sha256=expected, ns=times))
    if sha(binary.read_bytes()) != fingerprint:
        raise ValueError("bmpeg changed during measurement")
    cpu = platform.machine()
    if platform.system() == "Darwin":
        cpu = subprocess.check_output(["sysctl", "-n", "machdep.cpu.brand_string"], text=True).strip()
    elif Path("/proc/cpuinfo").exists():
        cpu = next((s.split(":", 1)[1].strip() for s in Path("/proc/cpuinfo").read_text().splitlines()
                    if s.startswith("model name") and ":" in s), cpu)
    version = subprocess.check_output([ff[0], "-version"], text=True).splitlines()[0].split()[2]
    return dict(schema=1, measured_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                cpu=cpu, system=platform.system(), arch=platform.machine(), ffmpeg=version,
                bmpeg_sha256=fingerprint, runs=RUNS, fixture=fixture,
                inputs={name: sha((folder / name).read_bytes()) for name in sorted({job[1] for job in jobs})},
                results=results)


def build_key(binary):
    """Fingerprint the executable and local compiler inputs, including uncommitted sources."""
    paths = subprocess.check_output(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard",
                                     "--", "*.blood", "*.c", "*.h", "package.lock"]).split(b"\0")
    digest = hashlib.sha256(binary.read_bytes())
    for name in sorted(set(paths) - {b""}):
        path = Path(os.fsdecode(name))
        if path.is_file():
            digest.update(name + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("output", type=Path, nargs="?")
    parser.add_argument("--hd", action="store_true", help="time four-second H.264 decodes at 720p and 1080p")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--record-build", action="store_true")
    mode.add_argument("--if-current", action="store_true")
    args = parser.parse_args()
    stamp = args.binary.with_name("benchmark-build.sha256")
    if args.record_build:
        stamp.write_text(build_key(args.binary))
        return
    if not args.output:
        parser.error("supply the destination JSON file")
    if args.if_current:
        if (not args.binary.is_file() or not stamp.is_file() or stamp.read_text() != build_key(args.binary)
                or subprocess.check_output(["git", "ls-files", "--others", "--exclude-standard",
                                            "--", "*.blood", "*.c", "*.h", "package.lock"])
                or subprocess.run(["git", "diff", "--quiet", "HEAD", "--",
                                   "*.blood", "*.c", "*.h", "package.lock"]).returncode):
            raise SystemExit("No matching build. Keeping the saved benchmark.")
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()

    with tempfile.TemporaryDirectory() as tmp:
        data = measure(Path(tmp), args.binary.resolve(strict=True), args.hd)
    if args.if_current:
        if stamp.read_text() != build_key(args.binary):
            raise SystemExit("Build changed during the run")
        data["revision"] = head
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=args.output.parent, delete=False) as pending:
        json.dump(data, pending, indent=2)
        pending.write("\n")
    os.replace(pending.name, args.output)


if __name__ == "__main__":
    main()
