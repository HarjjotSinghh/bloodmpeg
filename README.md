# bloodmpeg

[![CI](https://github.com/HarjjotSinghh/bloodmpeg/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/HarjjotSinghh/bloodmpeg/actions/workflows/ci.yml)
[![Blood 0.0.21](https://img.shields.io/badge/Blood-0.0.21-275ac5)](https://github.com/anomalyco/blood/releases/tag/v0.0.21)
[![License: MIT](https://img.shields.io/badge/license-MIT-26734d)](LICENSE)

**Convert video and audio from the terminal.** `bmpeg` brings familiar FFmpeg commands to [Blood](https://github.com/anomalyco/blood). It runs without FFmpeg installed.

Inspect a clip, cut it down, or save its audio.

```sh
bmpeg --probe clip.mp4
bmpeg -i clip.mp4 -ss 2 -t 5 -vf scale=640:360 small.mp4
bmpeg -i clip.mp4 -vn audio.wav
```

Start with a trusted H.264 MP4 with stereo AAC-LC. Use a fresh output name each time. This prototype supports a [subset of FFmpeg workflows](docs/guide.md#compatibility-and-limits).

## Short clips vs FFmpeg

[![Elapsed time for MP4 copy, Y4M flip, H.264 trim and decode](docs/benchmarks.svg)](docs/benchmarks.md)

These two-second jobs include startup. [See the checks and raw timings](docs/benchmarks.md) or run `make benchmark` on your machine.

## Build on Apple silicon

Install [Blood 0.0.21](https://github.com/anomalyco/blood/releases/tag/v0.0.21) and the Xcode Command Line Tools. From the repository root, run

```sh
make build
export PATH="$PWD/out:$PATH"
bmpeg --help
```

See the [user guide](docs/guide.md) for sample clips, optional codecs, streaming and hardware acceleration.

[Roadmap](docs/roadmap.md) · [Download the progress dashboard](https://raw.githubusercontent.com/HarjjotSinghh/bloodmpeg/main/docs/progress.html) · [Contribute](CONTRIBUTING.md) · [Get help](SUPPORT.md)

Independent project. [MIT license](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md)
