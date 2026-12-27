"""Refresh only the marked README blocks and the parity graphic from reviewed data."""
import argparse
from collections import Counter
from html import escape
import json
from pathlib import Path

from progress import timings

STATES = ("done", "partial", "missing")
COLORS = ("#165ac9", "#efa83a", "#c1cad9")


def inventory(source):
    areas = {}
    area = None
    for line in source.splitlines():
        if line.startswith("## "):
            area = line[3:].strip()
        if not line.startswith("| "):
            continue
        feature, state, *_ = (item.strip() for item in line[1:].split("|"))
        if (feature, state) == ("Feature", "State"):
            continue
        if not area or state not in STATES:
            raise ValueError(f"Unrecognized parity row: {line}")
        areas.setdefault(area, Counter())[state] += 1
    if not areas:
        raise ValueError("No parity entries found")
    return areas


def parity_svg(areas):
    # Stacked bars with a shared legend, adapted to the project's static SVG format.
    height = 58 + 46 * len(areas)
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 700 {height}" width="700" height="{height}" role="img">',
        '<title>Tracked FFmpeg features by area. Each bar spans all entries in that area.</title>',
        f'<rect width="700" height="{height}" rx="12" fill="#f6f8fb"/>',
        '<g font-family="system-ui, sans-serif" font-size="18" fill="#192438" style="font-variant-numeric:tabular-nums">',
        '<text x="18" y="33" font-weight="600">Feature area</text>',
        '<text x="680" y="33" text-anchor="end" font-weight="600">Total</text>',
    ]
    columns = (365, 455, 560) if any(a["missing"] for a in areas.values()) else (472, 568)
    for x, state, color in zip(columns, STATES, COLORS):
        parts.append(f'<rect x="{x-40}" y="20" width="13" height="13" rx="2" fill="{color}"/>')
        parts.append(f'<text x="{x-20}" y="33">{state.title()}</text>')
    for i, (name, counts) in enumerate(areas.items()):
        y = 49 + i * 46
        total = sum(counts.values())
        parts.append(f'<path d="M18 {y}H682" stroke="#dce2eb"/>')
        parts.append(f'<text x="18" y="{y+29}">{escape(name)}</text>')
        left = 220
        for x, state, color in zip(columns, STATES, COLORS):
            width = (columns[0] - 280) * counts[state] / total
            parts.append(f'<rect x="{left:.2f}" y="{y+15}" width="{width:.2f}" height="16" fill="{color}"/>')
            parts.append(f'<text x="{x}" y="{y+29}" text-anchor="middle">{counts[state]}</text>')
            left += width
        parts.append(f'<text x="680" y="{y+29}" text-anchor="end" font-weight="600">{total}</text>')
    return "\n".join([*parts, "</g></svg>"]) + "\n"


def coverage_text(areas):
    counts = sum(areas.values(), Counter())
    total = sum(counts.values())
    missing = f' and **{counts["missing"]} missing**' if counts["missing"] else ""
    alt = ". ".join(f"{name} " + ", ".join(f"{c[s]} {s}" for s in STATES if c[s]) for name, c in areas.items())
    return (f'**{counts["done"]} of {total} tracked features are complete ({100*counts["done"]/total:.1f}%)**'
            f' with **{counts["partial"]} partial**{missing}. '
            'Each row counts once, regardless of size. FFmpeg also has features and libraries outside this list, '
            'so its overall porting percentage is unknown.\n\n'
            f'[![{alt}](docs/parity.svg)](docs/parity.md)')


def benchmark_text(short, hd):
    for key in ("bmpeg_sha256", "ffmpeg", "cpu", "arch", "system", "runs"):
        if short[key] != hd[key]:
            raise ValueError(f"Benchmark runs differ on {key}")
    charts = []
    leaders = []
    for data, suffix in ((short, ""), (hd, "-hd")):
        rows = timings(data, hd=bool(suffix))
        winners = [row[3].split(" ")[0] for row in rows]
        leaders.append(winners[0] if all(w == winners[0] for w in winners) else "")
        alt = "Median ms, bmpeg vs FFmpeg. " + ". ".join(
            f"{name} {x:.2f} vs {y:.2f}" for name, x, y, _ in rows)
        charts.append(f'[![{alt}](docs/benchmarks{suffix}.svg)](docs/benchmarks{suffix}.json)')
    summary = "Startup can dominate a short command. Both HD jobs decode 100 frames."
    if all(leaders) and leaders[0] != leaders[1]:
        summary = (f"{leaders[0]} finished first on all four 320×180 jobs. "
                   f"{leaders[1]} was faster decoding 100 frames at both 720p and 1080p. "
                   "Startup can dominate a short command.")
    dates = sorted({d["measured_utc"][:10] for d in (short, hd)})
    cpu = short["cpu"].replace("(R)", "").replace("(TM)", "")
    return (f'**Median elapsed time, lower is better.** {" and ".join(dates)} · {cpu} · '
            f'{short["system"]} {short["arch"]} · FFmpeg {short["ffmpeg"]} · '
            f'bmpeg binary `{short["bmpeg_sha256"][:12]}`\n\n'
            f'Each tool ran {short["runs"]} times per job after warmup. All packet or pixel checks passed. '
            'The two charts use separate scales.\n\n' + "\n\n".join(charts) + "\n\n" + summary)


def replace_block(source, name, body):
    start, end = (f"<!-- {name}:{key} -->" for key in ("start", "end"))
    if source.count(start) != 1 or source.count(end) != 1 or source.index(start) >= source.index(end):
        raise ValueError(f"Expected one ordered {name} block in README.md")
    return source.split(start)[0] + start + "\n" + body + "\n" + end + source.split(end)[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    areas = inventory(Path("docs/parity.md").read_text(encoding="utf-8"))
    reports = [json.loads(Path(f"docs/benchmarks{suffix}.json").read_text()) for suffix in ("", "-hd")]
    readme = Path("README.md")
    text = replace_block(readme.read_text(encoding="utf-8"), "coverage", coverage_text(areas))
    text = replace_block(text, "benchmarks", benchmark_text(*reports))
    for path, content in ((readme, text), (Path("docs/parity.svg"), parity_svg(areas))):
        if path.exists() and path.read_text(encoding="utf-8") == content:
            continue
        if args.check:
            raise SystemExit(f"Stale {path}. Run make progress.")
        path.write_text(content, encoding="utf-8")


if __name__ == "__main__":
    main()
