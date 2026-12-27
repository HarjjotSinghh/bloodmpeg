# Comparing bmpeg with FFmpeg

[See the measured times](benchmarks.svg) · [Inspect the raw samples](benchmarks.json) · [Browse CI runs](https://github.com/HarjjotSinghh/bloodmpeg/actions/workflows/ci.yml)

Each row times a complete command, including process startup and local file I/O. On short jobs the startup cost can dominate. These results describe one machine and one fixture. They tell you little about long encodes or hardware acceleration.

## What runs

Both tools use the same two-second, 320×180 test pattern at 25 fps. FFmpeg generates a silent H.264 MP4 with libx264 and decodes it to Y4M before timing starts. Neither tool uses hardware acceleration. Replace `bmpeg` with `ffmpeg -nostdin -v error` for the reference commands.

| Task | Command | Required match |
| --- | --- | --- |
| Copy MP4 | `bmpeg -i clip.mp4 -c copy copy.mp4` | All 50 packet hashes, timestamps, durations and flags |
| Flip Y4M | `bmpeg -i clip.y4m -vf hflip flip.y4m` | Pixels in all 50 frames |
| Trim H.264 | `bmpeg -i clip.mp4 -ss 1 -t 0.4 cut.y4m` | Pixels in 10 frames from the one-second mark |
| Decode H.264 | `bmpeg -i clip.mp4 frames.y4m` | Pixels in all 50 frames |

The [runner](../tools/benchmark.py) checks one warmup per tool, then times eight pairs, alternating which tool runs first. We remove each output before the next run. Verification and cleanup happen outside the timer. Any mismatch stops the run before it can replace the saved results.

We show median wall time in milliseconds. The lead column divides the slower median by the faster one. It names a winner only when the ratio reaches 1.20× and the fastest run of the slower tool took longer than the slowest run of the faster tool. A dash means the gap missed that threshold. We use that rule for highlighting. It does not establish statistical significance.

## Refresh the results

Install the [build and test dependencies](guide.md#build-and-test). Run on an idle machine for a cleaner comparison.

- `make benchmark` builds a release and updates the saved JSON, README graphic and public dashboard. Review those three files together before committing.
- `make benchmark-live` times an existing matching release after `make build`. It writes the dashboard, SVG and JSON under `out/` and leaves tracked files alone.
- With the [Git hooks enabled](../CONTRIBUTING.md#progress-tracking), a commit refreshes the local timings if the release and source fingerprints still match. Otherwise the dashboard labels the previous results as a saved run. Hooks never rebuild the executable.
- Each passing CI run uploads its own report and raw samples in the `bloodmpeg-progress` artifact from Linux and `bloodmpeg-progress-macos` from macOS. CI has read-only repository access. The README keeps the reviewed snapshot so fluctuations on shared runners never rewrite it.

The JSON records the CPU, OS family, FFmpeg version, executable and fixture hashes, commands and individual timings. Fresh CI and hook runs include the tested Git revision. Compare like machines and toolchains when looking for regressions.
