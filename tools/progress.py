"""Render the roadmap from a working tree, Git index or committed revision."""
import argparse
import ast
import json
import re
import subprocess
from html import escape
from pathlib import Path
from statistics import median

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


def timings(data, hd=False):
    """Compute all display values from integer samples, including disjoint-range highlights."""
    if data["schema"] != 1 or data["runs"] != 8 or len(data["results"]) != (2 if hd else 4):
        raise ValueError("incomplete benchmark run")
    if not re.fullmatch("[a-f0-9]{64}", data["bmpeg_sha256"]):
        raise ValueError("missing binary fingerprint")
    rows = []
    for job in data["results"]:
        a, b = (job["ns"][key] for key in ("bmpeg", "ffmpeg"))
        if not re.fullmatch("[a-f0-9]{64}", job["output_sha256"]) or any(
            len(series) != data["runs"] or any(type(n) is not int or n <= 0 for n in series)
            for series in (a, b)
        ):
            raise ValueError("missing output digest or invalid timing samples")
        x, y = median(a) / 1e6, median(b) / 1e6
        lead = ""
        if max(a) < min(b) and y / x >= 1.2:
            lead = f"bmpeg {y/x:.2f}×"
        elif max(b) < min(a) and x / y >= 1.2:
            lead = f"FFmpeg {x/y:.2f}×"
        rows.append((escape(job["label"]), x, y, lead))
    return rows


def benchmark_svg(data, hd=False):
    rows = timings(data, hd=hd)
    peak = max(max(a, b) for _, a, b, _ in rows)
    blue, grey = "#165ac9", "#526176"
    height = 66 + 56 * len(rows)
    title = "H.264 decode · 4 s" if hd else "Short clips · 2 s"
    items = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 700 {height}" width="700" height="{height}" role="img">',
        f'<title>{title}. Median elapsed time with startup in milliseconds. Lower is better.</title>',
        f'<rect width="700" height="{height}" rx="12" fill="#f6f8fb"/>',
        '<g font-family="system-ui, sans-serif" fill="#192438" font-size="18" style="font-variant-numeric:tabular-nums">',
        f'<text x="18" y="33" font-weight="600">{title}</text>',
        f'<text x="402" y="33" text-anchor="end" fill="{blue}">bmpeg</text>',
        f'<text x="515" y="33" text-anchor="end" fill="{grey}">FFmpeg</text>',
        '<text x="682" y="33" text-anchor="end">Clear lead</text>',
    ]
    for index, (name, x, y, lead) in enumerate(rows):
        top = 50 + index * 56
        items.append(f'<path d="M18 {top}H682" stroke="#dce2eb"/>')
        items.append(f'<text x="18" y="{top+34}">{name}</text>')
        for value, offset, right, color in ((x, 16, 402, blue), (y, 30, 515, grey)):
            items.append(f'<rect x="162" y="{top+offset}" width="{127*value/peak:.2f}" height="10" rx="2" fill="{color}"/>')
            items.append(f'<text x="{right}" y="{top+34}" text-anchor="end" fill="{color}">{value:.2f} ms</text>')
        items.append(f'<text x="682" y="{top+34}" text-anchor="end" font-weight="600">{lead or "—"}</text>')
    items.append('</g></svg>')
    return "\n".join(items) + "\n"


def benchmark_section(data, fresh):
    rows = timings(data)
    peak = max(max(a, b) for _, a, b, _ in rows)
    html = ['<section class="bench"><h2>bmpeg vs FFmpeg</h2>',
            '<p class="lede">Median time for a two-second clip at 320×180. Lower is better. '
            'These short jobs include startup and file I/O.</p>',
            '<div class="scroll"><table><thead><tr><th scope="col">Task</th><th scope="col">bmpeg</th>'
            '<th scope="col">FFmpeg</th><th scope="col">Clear lead</th></tr></thead><tbody>']
    for label, a, b, lead in rows:
        html.append(f'<tr><th scope="row">{label}</th>')
        for t in (a, b):
            html.append(f'<td>{t:.2f} ms<i style="width:{100*t/peak:.2f}%" aria-hidden="true"></i></td>')
        html.append(f'<td>{lead or "—"}</td></tr>')
    tag = "Measured" if fresh else "Saved run"
    html.append('</tbody></table></div>')
    html.append(f'<p>{tag} · {escape(data["measured_utc"][:10])} · {escape(data["cpu"])} · '
                f'bmpeg binary <code>{data["bmpeg_sha256"][:10]}</code> · FFmpeg {escape(data["ffmpeg"])}</p>')
    html.append(f'<p>We checked every output. A clear lead requires a speed ratio of at least 1.20× '
                f'and no overlap across {data["runs"]} runs per tool. '
                f'<a href="{REPO}/blob/main/docs/benchmarks.md">How we measured</a></p></section>')
    return "\n".join(html)


def render(revision=None, measurements=None):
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
    bench = json.loads(measurements.read_text() if measurements else read("docs/benchmarks.json", revision))
    if measurements and bench.get("revision") != git("rev-parse", "HEAD").strip():
        raise ValueError("Benchmark revision differs from HEAD")
    svg = benchmark_svg(bench)
    if revision == "" and svg != read("docs/benchmarks.svg", revision):
        raise ValueError("Run make progress and stage docs/benchmarks.svg")
    data = dict(
        benchmarks=benchmark_section(bench, measurements is not None),
        revision=version, tests=tests, groups=len(groups), covered=covered, total=total,
        filters=len(filters[1].split(",")), bars=bars, history=history(tests, live),
        caption=f"Blood test declarations across {period}, oldest first. Check CI for pass or fail results.",
        links=f'<a href="{REPO}/actions/workflows/ci.yml">CI results</a>'
              f'<a href="{REPO}/blob/main/docs/roadmap.md">Methodology</a>'
              f'<a href="{REPO}/blob/main/docs/guide.md">User guide</a>',
    )
    template = read("tools/progress.html.in", revision)
    return re.sub(r"@@(\w+)@@", lambda m: str(data[m[1]]), template), svg


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="verify the checked-in snapshot")
    mode.add_argument("--live", action="store_true", help="write the HEAD report under out/")
    mode.add_argument("--staged", action="store_true", help="print the Git index snapshot")
    parser.add_argument("--measurements", type=Path, help="fresh benchmark JSON for the local report")
    args = parser.parse_args()
    if args.measurements and not args.live:
        parser.error("--measurements requires --live")
    if args.staged:
        print(render("")[0], end="")
        return
    html, svg = render("HEAD" if args.live else None, args.measurements)
    chart = (LIVE if args.live else PUBLIC).with_name("benchmarks.svg")
    if not args.live:
        hd = PUBLIC.with_name("benchmarks-hd.json")
        hd_chart = hd.with_suffix(".svg")
        hd_svg = benchmark_svg(json.loads(hd.read_text()), hd=True)
        if args.check:
            if hd_chart.read_text() != hd_svg:
                raise SystemExit("Stale HD graphic. Run make progress and stage docs/benchmarks-hd.svg.")
        else:
            hd_chart.write_text(hd_svg, encoding="utf-8")
    if args.check:
        if chart.read_text(encoding="utf-8") != svg:
            raise SystemExit("Stale README graphic. Run make progress and stage docs/benchmarks.svg.")
        if PUBLIC.read_text(encoding="utf-8") != html:
            raise SystemExit("Stale progress page. Run make progress and stage docs/progress.html.")
        return
    path = LIVE if args.live else PUBLIC
    path.parent.mkdir(exist_ok=True)
    path.write_text(html, encoding="utf-8")
    chart.write_text(svg, encoding="utf-8")


if __name__ == "__main__":
    main()
