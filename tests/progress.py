"""Exercise the hooks in a tiny standalone repository, including partial staging."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

root = Path(__file__).resolve().parents[1]


def run(*args, fail=False):
    result = subprocess.run(args, capture_output=True, text=True)
    if bool(result.returncode) != fail:
        raise RuntimeError(f"{args} exited {result.returncode}\n{result.stdout}\n{result.stderr}")
    return result.stdout


def test_hooks():
    run("git", "init", "-q")
    run("git", "config", "user.email", "tests@example.invalid")
    run("git", "config", "user.name", "Progress test")
    run("git", "config", "commit.gpgsign", "false")
    run("git", "config", "core.hooksPath", ".githooks")
    for folder in ("tools", "docs", "tests", "app"):
        Path(folder).mkdir()
    shutil.copytree(root / ".githooks", ".githooks")
    for path in ("tools/progress.py", "tools/progress.html.in", "docs/benchmarks.json", "docs/benchmarks.svg",
                 "docs/benchmarks-hd.json", "docs/benchmarks-hd.svg"):
        shutil.copy(root / path, path)

    sample = Path("app/options.blood")
    sample.write_text('const USAGE: str = "-vf FILTERS hflip\\n"\ntest "first" {}\n')
    Path("tests/e2e.py").write_text("def clip(): pass\nwith fixture():\n    clip()\n")
    roadmap = Path("docs/workflows.json")
    roadmap.write_text('{"Video": {"Clip": "clip", "Future": null}}')
    # Seed history before installing the generator in the index.
    run("git", "add", "app")
    run("git", "commit", "-qm", "seed")
    run("git", "add", ".")
    run("git", "commit", "-qm", "initial report")
    run(sys.executable, "tools/progress.py", "--check")
    snapshot = Path("docs/progress.html")
    live = Path("out/progress.html")
    assert "1 / 2" in snapshot.read_text()
    assert run("git", "rev-parse", "--short", "HEAD").strip() in live.read_text()
    sample.write_text(sample.read_text() + 'test "second" {}\n')
    run("git", "add", "app")
    sample.write_text(sample.read_text() + 'test "unstaged" {}\n')
    run("git", "commit", "-qm", "partial")
    assert "<b>2</b>" in snapshot.read_text() and "<b>3</b>" not in snapshot.read_text()
    assert "<b>2</b>" in live.read_text()
    assert "unstaged" in sample.read_text()
    run(sys.executable, "tools/progress.py", "--check", fail=True)
    run("git", "restore", "app")
    run(sys.executable, "tools/progress.py", "--check")
    roadmap.write_text('{"Video": {"Clip": "missing"}}')
    run("git", "add", "docs/workflows.json")
    run("git", "commit", "-qm", "broken link", fail=True)
    run("git", "restore", "--staged", "--worktree", "docs/workflows.json")
    snapshot.write_text("manual edit")
    run("git", "commit", "--allow-empty", "-qm", "preserve manual edit", fail=True)
    assert snapshot.read_text() == "manual edit"


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        os.chdir(directory)
        test_hooks()
    print("PASS roadmap evidence, history, live report and partial staging")
