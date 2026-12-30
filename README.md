# bloodmpeg

[![CI](https://github.com/HarjjotSinghh/bloodmpeg/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/HarjjotSinghh/bloodmpeg/actions/workflows/ci.yml)
[![Blood 0.0.21](https://img.shields.io/badge/Blood-0.0.21-275ac5)](https://github.com/anomalyco/blood/releases/tag/v0.0.21)
[![License: MIT](https://img.shields.io/badge/license-MIT-26734d)](LICENSE)

**Convert video and audio from the terminal.** `bmpeg` brings familiar FFmpeg commands to [Blood](https://github.com/anomalyco/blood). It runs without FFmpeg installed.

```sh
bmpeg -i clip.mov -c copy clip.mkv
bmpeg -i clip.mp4 -ss 2 -t 5 -vf scale=640:-2 -crf 23 -preset medium small.mp4
bmpeg -i clip.mp4 -i logo.png -filter_complex "overlay=20:20" out.mp4
bmpeg -i clip.mp4 -vf framestep=3 -an -c:v ffv1 sampled.mkv
bmpeg -i clip.mp4 -vn audio.wav
bmpeg -i audio.wav -f hash -hash sha512 -
bmpeg -show_streams -of json clip.mp4
```

## FFmpeg coverage

<!-- coverage:start -->
**71 of 127 tracked features are complete (55.9%)** with **56 partial**. Each row counts once, regardless of size. FFmpeg also has features and libraries outside this list, so its overall porting percentage is unknown.

[![Files and containers 15 done, 12 partial. Streaming 5 done, 6 partial. Video codecs 7 done, 15 partial. Audio codecs 10 done, 6 partial. Filters 25 done, 8 partial. Command line 9 done, 9 partial](docs/parity.svg)](docs/parity.md)
<!-- coverage:end -->

[The parity list](docs/parity.md) names the test and scope of each feature. **Complete** means the default suite compares that scope against FFmpeg. **Partial** means the tested cases work with documented limits.

[28 additional operations](docs/parity-baseline.md#previously-absent-commands) passed focused comparisons across several Linux builds. These overlap existing features, so they are counted separately. Recent additions include [frame selection](docs/parity-baseline.md#n25--select-every-nth-frame), [bright region detection](docs/parity-baseline.md#n26--find-bright-regions-with-bbox) and whole-stream [SHA-512](docs/parity-baseline.md#n27--whole-stream-sha-512-output) and [SHA-384](docs/parity-baseline.md#n28--whole-stream-sha-384-output) checksums.

## What works

| Area | Supported today |
| --- | --- |
| Containers | MP4, MOV, MKV, MPEG-TS, HLS, AVI, FLV. WebM with optional libraries |
| Video | H.264 and HEVC decoding and encoding with CRF, presets and B-frames. Theora, VP8, VP9 and AV1 decoding. MPEG-1, MPEG-2, MPEG-4, ProRes, Motion JPEG and FFV1 both ways |
| Audio | AAC, AC-3, ALAC, FLAC, MP2, Vorbis and WAV both ways. HE-AAC and E-AC-3 decoding |
| Filters | Scaling, overlays, crossfades, text, subtitles, color, speed, mixing and loudness, in chains or in `-filter_complex` graphs |
| Pictures and text | PNG, JPEG, WebP, GIF, BMP, QOI, PPM and TIFF input and output. SRT, WebVTT and ASS subtitles, plus LRC export |

Optional libraries add MP3, Opus, VP9 and AV1 encoding. On a Mac, VideoToolbox adds hardware H.264 and HEVC.

Use this prototype with trusted files. Existing files are protected unless you pass `-y`.

## What still needs work

| Area | Current limit |
| --- | --- |
| Video | H.264 and HEVC encoders write 8-bit 4:2:0. ProRes encoding stops at 422 HQ. |
| Streaming | DASH input accepts one static period with unencrypted MP4 segments. SRT listener mode handles one client. |
| Audio and subtitles | E-AC-3 decoding supports common 7.1 dependent extension substreams (Lrs/Rrs chanmap); exotic channel maps and >8 channels are not supported. Text rendering lacks ligatures and right-to-left layout. |
| CLI and checksums | bmpeg chooses its own thread counts. `-f hash` handles SHA-256, SHA-384 and SHA-512 for one local WAV, FLAC or progressive 8-bit YUV420 Y4M stream. |

See [all documented limits](docs/guide.md#compatibility-and-limits) and the [roadmap](docs/roadmap.md). Apple VideoToolbox still needs verification on a Mac.

## Performance against FFmpeg

<!-- benchmarks:start -->
**Median elapsed time, lower is better.** 2026-12-28 · Intel Core Ultra 9 285K · Linux x86_64 · FFmpeg 9.1-3+b1 · bmpeg binary `cbfc9190cc1a`

Each tool ran 8 times per job after warmup. All packet or pixel checks passed. The two charts use separate scales.

[![Median ms, bmpeg vs FFmpeg. Copy MP4 1.83 vs 36.47. Flip Y4M 3.78 vs 41.31. Trim H.264 6.43 vs 44.79. Decode H.264 12.28 vs 45.10](docs/benchmarks.svg)](docs/benchmarks.json)

[![Median ms, bmpeg vs FFmpeg. H.264 720p 194.92 vs 109.01. H.264 1080p 412.28 vs 198.67](docs/benchmarks-hd.svg)](docs/benchmarks-hd.json)

bmpeg finished first on all four 320×180 jobs. FFmpeg was faster decoding 100 frames at both 720p and 1080p. Startup can dominate a short command.
<!-- benchmarks:end -->

[How we measured](docs/benchmarks.md) · [Short-job samples](docs/benchmarks.json) · [HD samples](docs/benchmarks-hd.json)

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
