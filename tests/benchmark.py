"""Fast checks for the saved chart, correctness gate and local build fingerprint."""
import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import benchmark
import progress
import readme

SAVED = json.loads((ROOT / "docs/benchmarks.json").read_text())


class Benchmarks(unittest.TestCase):
    def test_outputs_and_suite_match(self):
        rows = progress.timings(SAVED)
        self.assertEqual(len(rows), len(benchmark.JOBS))
        self.assertEqual(SAVED["fixture"], benchmark.FIXTURE)
        for item, (label, source, options, output, frames) in zip(SAVED["results"], benchmark.JOBS):
            self.assertEqual(item["label"], label)
            self.assertEqual(item["args"], ["-i", source, *options, output])
            self.assertEqual(item["frames"], frames)
        ElementTree.fromstring(progress.benchmark_svg(SAVED))

    def test_hd_snapshot(self):
        data = json.loads((ROOT / "docs/benchmarks-hd.json").read_text())
        self.assertEqual(data["fixture"], [benchmark.hd_fixture(*size) for size in benchmark.HD_SIZES])
        for field in ("bmpeg_sha256", "ffmpeg", "cpu", "system", "arch"):
            self.assertEqual(data[field], SAVED[field])
        for job, (_, height) in zip(data["results"], benchmark.HD_SIZES):
            self.assertEqual(job["args"], ["-i", f"{height}p.mp4", "frames.y4m"])
            self.assertEqual(job["frames"], 100)
            self.assertEqual(job["label"], f"H.264 {height}p")
        svg = progress.benchmark_svg(data, hd=True)
        self.assertEqual(svg, (ROOT / "docs/benchmarks-hd.svg").read_text())
        ElementTree.fromstring(svg)

    def test_either_side_can_win(self):
        sample = copy.deepcopy(SAVED)
        series = sample["results"][0]["ns"]
        series.update(bmpeg=[1000000]*8, ffmpeg=[1500000]*8)
        self.assertEqual(progress.timings(sample)[0][-1], "bmpeg 1.50×")
        series["bmpeg"][0] = 1500000
        self.assertFalse(progress.timings(sample)[0][-1])  # Overlap hides the lead.
        series["bmpeg"] = [1600000]*8
        self.assertFalse(progress.timings(sample)[0][-1])  # Small gap.
        series["bmpeg"] = [3000000]*8
        self.assertEqual(progress.timings(sample)[0][-1], "FFmpeg 2.00×")
        series["ffmpeg"].pop()
        with self.assertRaises(ValueError):
            progress.benchmark_svg(sample)

    def test_readme_coverage(self):
        source = "## Files & pictures\n| A | done |\n| B | partial |\n| C | missing |"
        areas = readme.inventory(source)
        self.assertIn("1 of 3 tracked features are complete (33.3%)", readme.coverage_text(areas))
        self.assertIn("1 missing", readme.coverage_text(areas))
        svg = readme.parity_svg(areas)
        ElementTree.fromstring(svg)
        self.assertIn("Files &amp; pictures", svg)
        self.assertIn("Missing", svg)
        with self.assertRaises(ValueError):
            readme.inventory(source.replace("partial", "unknown"))

    def test_readme_preserves_handwritten_sections(self):
        block = "<!-- coverage:start -->\nold\n<!-- coverage:end -->"
        original = "intro\n" + block + "\nnotes"
        self.assertEqual(readme.replace_block(original, "coverage", "new"), original.replace("old", "new"))
        for bad in ("", block + block):
            with self.assertRaises(ValueError):
                readme.replace_block(bad, "coverage", "new")

    def test_frames(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.y4m"
            data = b"YUV4MPEG2 W320 H180 F25:1 C420jpeg\nFRAME\n" + bytes(86400)
            path.write_bytes(data)
            expected = benchmark.signature(path, 1)
            path.write_bytes(data[:-1] + b"x")
            self.assertNotEqual(benchmark.signature(path, 1), expected)
            for bad in (data[:-1], data + b"x", data.replace(b"F25", b"F30")):
                path.write_bytes(bad)
                with self.assertRaises(ValueError):
                    benchmark.signature(path, 1)

    def test_hd_frame_signature(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "frames.y4m"
            for w, h in benchmark.HD_SIZES:
                header = f"YUV4MPEG2 W{w} H{h} F25:1 C420mpeg2\nFRAME\n".encode()
                pixels = bytes(w * h * 3 // 2)
                path.write_bytes(header + pixels)
                self.assertEqual(benchmark.signature(path, 1, w, h), benchmark.sha(pixels))
                with self.assertRaises(ValueError):
                    benchmark.signature(path, 1)
                path.write_bytes(header.replace(b"C420mpeg2", b"C422") + pixels)
                with self.assertRaises(ValueError):
                    benchmark.signature(path, 1, w, h)

    def test_stale_build_cannot_publish(self):
        script = ROOT / "tools/benchmark.py"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            source = root / "app.blood"
            source.write_text("one")
            subprocess.run(["git", "add", "app.blood"], cwd=root, check=True)
            subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=t@example.invalid",
                            "-c", "commit.gpgsign=false", "commit", "-qm", "seed"], cwd=root, check=True)
            binary = root / "bmpeg"
            binary.write_text("original")
            target = root / "benchmarks.json"
            target.write_text("previous")
            subprocess.run([sys.executable, script, "--record-build", binary], cwd=root, check=True)
            for changed in (binary, source):
                original = changed.read_text()
                changed.write_text("modified")
                run = subprocess.run([sys.executable, script, "--if-current", binary, target],
                                     cwd=root, capture_output=True)
                self.assertNotEqual(run.returncode, 0)
                self.assertIn(b"No matching build", run.stderr)
                self.assertEqual(target.read_text(), "previous")
                changed.write_text(original)


if __name__ == "__main__":
    unittest.main()
