# bloodmpeg

[![CI](https://github.com/HarjjotSinghh/bloodmpeg/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/HarjjotSinghh/bloodmpeg/actions/workflows/ci.yml)
[![Blood 0.0.21](https://img.shields.io/badge/Blood-0.0.21-275ac5)](https://github.com/anomalyco/blood/releases/tag/v0.0.21)
[![License: MIT](https://img.shields.io/badge/license-MIT-26734d)](LICENSE)

**Convert video and audio from the terminal.** `bmpeg` brings familiar FFmpeg commands to [Blood](https://github.com/anomalyco/blood). It runs without FFmpeg installed.

```sh
bmpeg -i clip.mov -c copy clip.mkv
bmpeg -i clip.mp4 -ss 2 -t 5 -vf scale=640:-2 -crf 23 -preset medium small.mp4
bmpeg -i clip.mp4 -i logo.png -filter_complex "overlay=20:20" out.mp4
bmpeg -i clip.mp4 -vn audio.wav
bmpeg -show_streams -of json clip.mp4
```

## What works

| Area | Supported today |
| --- | --- |
| Containers | MP4, MOV, MKV, MPEG-TS, HLS, AVI, FLV. WebM with optional libraries |
| Video | H.264 and HEVC decoding and encoding with CRF, presets and B-frames. Theora, VP9 and AV1 decoding. MPEG-1, MPEG-2, MPEG-4, ProRes, Motion JPEG and FFV1 both ways |
| Audio | AAC, AC-3, ALAC, FLAC, MP2, Vorbis and WAV both ways. HE-AAC and E-AC-3 decoding |
| Filters | Scaling, overlays, crossfades, text, subtitles, color, speed, mixing and loudness, in chains or in `-filter_complex` graphs |
| Pictures and text | PNG, JPEG, GIF, BMP and PPM both ways, TIFF and lossless WebP input, and SRT, WebVTT and ASS subtitles |

Optional libraries add MP3, Opus, VP9 and AV1 encoding. On a Mac, VideoToolbox adds hardware H.264 and HEVC.

This is a prototype for trusted files, and it covers part of FFmpeg. H.264 and HEVC encoding write 8-bit 4:2:0 only. The [parity list](docs/parity.md) names every tracked feature, its state and the test that proves it. The [guide](docs/guide.md#compatibility-and-limits) lists the limits. An existing output file is never replaced unless you pass `-y`.

## Short clips vs FFmpeg

[![Elapsed time for MP4 copy, Y4M flip, H.264 trim and decode](docs/benchmarks.svg)](docs/benchmarks.md)

These two-second jobs include startup. [See the checks and raw timings](docs/benchmarks.md) or run `make benchmark` on your machine.

Longer jobs look different. On 720p and 1080p video, FFmpeg decodes H.264 and HEVC about 2 to 3 times faster. x264 encodes a 720p clip 1.6 times faster with `ultrafast` and 4.3 times faster with `veryfast`, while `slow` is level. bmpeg decodes MPEG-2, MPEG-4 and Motion JPEG faster than FFmpeg does. Copying MP4 to MKV is still much faster in bmpeg, and encoding five minutes of WAV to AAC or FLAC is level or faster.

## Build

bmpeg is tested on Apple silicon Macs and on x86-64 Linux (Debian sid). Install [Blood 0.0.21](https://github.com/anomalyco/blood/releases/tag/v0.0.21) and a C compiler:

- **macOS:** the Xcode Command Line Tools.
- **Debian:** `apt install make clang build-essential pkg-config git python3 xxd libcurl4-openssl-dev`

From the repository root, run

```sh
make build
export PATH="$PWD/out:$PATH"
bmpeg --help
```

See the [user guide](docs/guide.md) for sample clips, optional codecs, streaming and hardware acceleration.

[Parity list](docs/parity.md) · [Roadmap](docs/roadmap.md) · [Download the progress dashboard](https://raw.githubusercontent.com/HarjjotSinghh/bloodmpeg/main/docs/progress.html) · [Contribute](CONTRIBUTING.md) · [Get help](SUPPORT.md)

Independent project. [MIT license](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md)
