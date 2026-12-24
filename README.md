# bloodmpeg

[![CI](https://github.com/HarjjotSinghh/bloodmpeg/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/HarjjotSinghh/bloodmpeg/actions/workflows/ci.yml)
[![Blood 0.0.21](https://img.shields.io/badge/Blood-0.0.21-275ac5)](https://github.com/anomalyco/blood/releases/tag/v0.0.21)
[![License: MIT](https://img.shields.io/badge/license-MIT-26734d)](LICENSE)

**Convert video and audio from the terminal.** `bmpeg` brings familiar FFmpeg commands to [Blood](https://github.com/anomalyco/blood). It runs without FFmpeg installed.

Resize an MP4, extract its audio, or copy the tracks without re-encoding.

```sh
bmpeg -i clip.mp4 -vf scale=640:360 small.mp4
bmpeg -i clip.mp4 -vn audio.wav
bmpeg -i clip.mp4 -c copy copy.mp4
```

This is an early prototype for small, trusted files. Start with an H.264 MP4 with stereo AAC-LC under 256 MiB. Use a fresh output name each time.

## Build on Apple silicon

Install [Blood 0.0.21](https://github.com/anomalyco/blood/releases/tag/v0.0.21) and the Xcode Command Line Tools. From the repository root, run

```sh
make build
export PATH="$PWD/out:$PATH"
bmpeg --help
```

The [user guide](docs/guide.md) includes a sample clip recipe, supported formats, streaming, hardware acceleration and [known limits](docs/guide.md#compatibility-and-limits).

[Roadmap](docs/roadmap.md) · [Download the progress dashboard](https://raw.githubusercontent.com/HarjjotSinghh/bloodmpeg/main/docs/progress.html) · [Contribute](CONTRIBUTING.md) · [Get help](SUPPORT.md)

Independent project. [MIT license](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md)
