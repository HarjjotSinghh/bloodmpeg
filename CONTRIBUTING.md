# Contributing to bloodmpeg

Start with a command you want to run. Check the [guide](docs/guide.md) and [roadmap](docs/roadmap.md), then search [existing issues](https://github.com/HarjjotSinghh/bloodmpeg/issues). For a new codec or a large change, describe the intended behavior in an issue first.

## Build and verify

The tested setups are Apple silicon macOS with Xcode Command Line Tools, and x86-64 Debian sid with the packages listed in [the CI workflow](.github/workflows/ci.yml). Both use [Blood 0.0.26](https://github.com/anomalyco/blood/releases/tag/v0.0.26). Put `blood` on PATH or unpack the release in `.tools/`. Tests need Python 3, FFmpeg with libx264, libx265 and AAC, ffprobe and xxd.

```sh
make test
make progress-check
```

For the optional VideoToolbox test, run `BMPEG_TEST_VT=1 make test` on a Mac with H.264 hardware. CI skips this group. See the [test options](docs/guide.md#build-and-test) for additional codec checks and a large MP4 copy with real video packets.

Keep each pull request focused. Add a small regression test for the behavior you change. Generate fixtures locally and compare timing, pixels or samples with a reference when possible. Keep FFmpeg calls in the test harness. Do not commit personal media or build products.

## Progress tracking

After a substantial feature, codec or performance change, refresh the [README](README.md) in the same batch.

1. Update the [parity list](docs/parity.md) with the test and remaining limits. Record verified additions outside the original inventory in the [comparison log](docs/parity-baseline.md). Update the handwritten examples, addition count and limits in the README.
2. Run `make benchmark` on an idle machine. It measures both suites and regenerates the README summaries, three charts and dashboard. For a documentation-only change, `make progress` reuses the saved timings.
3. Run `make progress-check`. Review the README, charts, both sets of raw samples and the dashboard together. If measurement is blocked, retain the dated results and state what remains unmeasured.

Edit [the generator](tools/readme.py) for text inside the README's coverage and benchmark markers. The checks flag stale generated sections. The original December 24 benchmark stays archived.

Use a full clone. From the repository root, run `make progress-live` for a report on the latest commit in `out/progress.html`. To refresh on every commit, first check `git config --get core.hooksPath` and inspect any existing hooks. If none are configured, enable the repository hooks locally with

```sh
git config --local core.hooksPath .githooks
make progress-live
```

The pre-commit hook reads the Git index and stages only the generated public dashboard when its contents change. The post-commit hook writes the local report without changing tracked files. If it finds a matching release from `make build`, it also runs the [four short benchmarks](docs/benchmarks.md). To opt out, run `git config --local --unset core.hooksPath` if you set it as above.

When a task gains coverage, add its CLI test and set its [workflow entry](docs/workflows.json) to the name of the group called by the test runner. Use `null` for a proposed task. Reviewers should check the assertions and the task description together.

Without hooks, stage new Blood files, run `make progress` and stage `docs/progress.html` before committing. Edit [the template](tools/progress.html.in) for layout changes. CI checks the snapshot and uploads the commit report.

## Before submitting

Update the guide if a flag, output or limit changes. Include the command you tested and any remaining limitations. Follow the [code of conduct](CODE_OF_CONDUCT.md) and submit only work you have permission to share under the [MIT license](LICENSE).
