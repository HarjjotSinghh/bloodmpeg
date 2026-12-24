"""Render the roadmap from a working tree, Git index or committed revision."""
import argparse
import ast
import json
import re
import subprocess
from html import escape
from pathlib import Path

REPO = "https://github.com/HarjjotSinghh/bloodmpeg"
PUBLIC = Path("docs/progress.html")
LIVE = Path("out/progress.html")


def git(*args):
    return subprocess.check_output(["git", *args], text=True)


def read(path, revision):
    if revision is None:
        return Path(path).read_text(encoding="utf-8")
    return git("show", f"{revision}:{path}")


def test_count(revision):
    source = ["--cached"] if revision == "" else [revision] if revision else []
    result = subprocess.run(
        ["git", "grep", "-hE", "-e", '^test[[:space:]]+"', *source, "--", "*.blood"],
        stdout=subprocess.PIPE, check=False,
    )
    if result.returncode not in (0, 1):
        raise SystemExit("Could not count Blood tests")
    return len(result.stdout.splitlines())


def cli_groups(source):
    """Count named test functions invoked by the top-level fixture runner."""
    tree = ast.parse(source)
    functions = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
    return {
        call.func.id
        for runner in tree.body if isinstance(runner, ast.With)
        for call in ast.walk(runner)
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
        and call.func.id in functions
    }


def coverage(roadmap, groups):
    covered = total = 0
    html = ['<div class="categories">']
    for name, tasks in roadmap.items():
        rows = []
        count = 0
        for label, group in tasks.items():
            if group is not None and group not in groups:
                raise ValueError(f"{label} has no matching CLI test group: {group}")
            tested = group is not None
            count += tested
            state = "Covered" if tested else "Planned"
            rows.append(f'<li class="{"done" if tested else "todo"}">'
                        f'<span class="sr">{state}: </span>{escape(label)}</li>')
        total += len(tasks)
        covered += count
        html.extend([
            f'<div><h3>{escape(name)} <span>{count} / {len(tasks)}</span></h3>',
            f'<div class="track" aria-hidden="true"><i style="width:{100*count/len(tasks):.2f}%"></i></div>',
            '<ul class="tasks">', *rows, '</ul></div>',
        ])
    html.append('</div><div class="legend"><i></i>Has a test<i class="todo"></i>Planned</div>')
    return covered, total, "\n".join(html)


def history(current, live):
    # Published snapshots stay stable across commits with no count change.
    # The live view includes every commit, even when a count stays flat.
    if git("rev-parse", "--is-shallow-repository").strip() == "true":
        raise SystemExit("Full history required. Run git fetch --unshallow first.")
    if live:
        commits = git("rev-list", "--first-parent", "-8", "HEAD").splitlines()
        points = [(sha, test_count(sha)) for sha in commits]
    else:
        points = [(None, current)]
        for sha in git("rev-list", "--first-parent", "HEAD", "--", "*.blood").splitlines():
            n = test_count(sha)
            if n != points[-1][1]:
                points.append((None, n))
            if len(points) == 8:
                break

    peak = max(1, max(n for _, n in points))
    bars = []
    for i, (sha, n) in enumerate(reversed(points), 1):
        label = (f'<a href="{REPO}/commit/{sha}" title="{sha}">{sha[:4]}</a>'
                 if sha else f'<span>#{i}</span>')
        bars.append(f'<li><b>{n}</b><i style="height:{round(115*n/peak)}px"></i>{label}</li>')
    return '<ol class="plot">\n' + "\n".join(bars) + '\n</ol>'


def render(revision=None):
    live = revision == "HEAD"
    groups = cli_groups(read("tests/e2e.py", revision))
    roadmap = json.loads(read("docs/workflows.json", revision))
    covered, total, bars = coverage(roadmap, groups)
    options = read("app/options.blood", revision)
    filters = re.search(r"-vf FILTERS\s+([^\\\s]+)", options)
    if not filters:
        raise ValueError("Cannot read the filter list from CLI help")
    tests = test_count(revision)
    version = git("rev-parse", "--short", "HEAD").strip() if live else "Project roadmap"
    period = "recent commits" if live else "recent changes in count"
    data = dict(
        revision=version, tests=tests, groups=len(groups), covered=covered, total=total,
        filters=len(filters[1].split(",")), bars=bars, history=history(tests, live),
        caption=f"Blood test declarations across {period}, oldest first. Check CI for pass or fail results.",
        links=f'<a href="{REPO}/actions/workflows/ci.yml">CI results</a>'
              f'<a href="{REPO}/blob/main/docs/roadmap.md">Methodology</a>'
              f'<a href="{REPO}/blob/main/docs/guide.md">User guide</a>',
    )
    template = read("tools/progress.html.in", revision)
    return re.sub(r"@@(\w+)@@", lambda m: str(data[m[1]]), template)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="verify the checked-in snapshot")
    mode.add_argument("--live", action="store_true", help="write the HEAD report under out/")
    mode.add_argument("--staged", action="store_true", help="print the Git index snapshot")
    args = parser.parse_args()
    if args.staged:
        print(render(""), end="")
        return
    html = render("HEAD" if args.live else None)
    if args.check:
        if PUBLIC.read_text(encoding="utf-8") != html:
            raise SystemExit("Stale progress page. Run make progress and stage docs/progress.html.")
        return
    path = LIVE if args.live else PUBLIC
    path.parent.mkdir(exist_ok=True)
    path.write_text(html, encoding="utf-8")


if __name__ == "__main__":
    main()
