# Comparing bmpeg with FFmpeg

[Short jobs](benchmarks.svg) · [HD decoding](benchmarks-hd.svg) · [Short samples](benchmarks.json) · [HD samples](benchmarks-hd.json) · [Original December 24 run](benchmarks-2026-12-24.json)

Each row times a complete command, including process startup and local file I/O. Startup can dominate short jobs. The HD cases spend more time decoding and writing pixels. Each chart scales its bars to the slowest median in that chart. Compare the printed milliseconds across charts.

These measurements cover three synthetic clips on one machine. They do not establish encoder quality, long-form throughput or hardware performance.

## What runs

FFmpeg generates silent H.264 MP4 files with libx264 from the same test pattern at 25 fps. The four short jobs share a two-second 320×180 clip. FFmpeg decodes it to Y4M before the flip test. The two HD clips each run for four seconds. Neither tool uses hardware acceleration. Replace `bmpeg` with `ffmpeg -nostdin -v error` for the reference commands.

| Task | Command | Required match |
| --- | --- | --- |
| Copy MP4 | `bmpeg -i clip.mp4 -c copy copy.mp4` | All 50 packet hashes, timestamps, durations and flags |
| Flip Y4M | `bmpeg -i clip.y4m -vf hflip flip.y4m` | Pixels in all 50 frames |
| Trim H.264 | `bmpeg -i clip.mp4 -ss 1 -t 0.4 cut.y4m` | Pixels in 10 frames from the one-second mark |
| Decode H.264 | `bmpeg -i clip.mp4 frames.y4m` | Pixels in all 50 frames |
| H.264 720p | `bmpeg -i 720p.mp4 frames.y4m` | Pixels in all 100 frames at 1280×720 |
| H.264 1080p | `bmpeg -i 1080p.mp4 frames.y4m` | Pixels in all 100 frames at 1920×1080 |

The [runner](../tools/benchmark.py) checks one warmup per tool, then times eight pairs, alternating which tool runs first. We remove each output before the next run. Verification and cleanup happen outside the timer. A mismatch stops that suite before it can replace its saved JSON.

We show median wall time in milliseconds. The lead column divides the slower median by the faster one. It names a winner only when the ratio reaches 1.20× and the fastest run of the slower tool took longer than the slowest run of the faster tool. A dash means the gap missed that threshold. We use that rule for highlighting. It does not establish statistical significance.

## Refresh the results

Install the [build and test dependencies](guide.md#build-and-test). Run on an idle machine for a cleaner comparison.

- `make benchmark` builds a release, measures all six jobs and refreshes both JSON reports, the README, its three charts and the dashboard. Review the measurements together. The dashboard shows the four short jobs.
- `make benchmark-live` times only the four short jobs on an existing matching release after `make build`. It writes the dashboard, SVG and JSON under `out/` and leaves tracked files alone.
- With the [Git hooks enabled](../CONTRIBUTING.md#progress-tracking), a commit refreshes the local timings if the release and source fingerprints still match. Otherwise the dashboard labels the previous results as a saved run. Hooks never rebuild the executable.
- Each passing CI run uploads its own short-job report and raw samples in the `bloodmpeg-progress` artifact from Linux and `bloodmpeg-progress-macos` from macOS. CI has read-only repository access. The README keeps the reviewed snapshot so fluctuations on shared runners never rewrite it.

The JSON records the CPU, OS family, FFmpeg version, executable and fixture hashes, commands and individual timings. Fresh CI and hook runs include the tested Git revision. Compare like machines and toolchains when looking for regressions.
