# What works and what comes next

[Download the dashboard](https://raw.githubusercontent.com/HarjjotSinghh/bloodmpeg/main/docs/progress.html) and open the saved HTML file in a browser. It works offline. GitHub shows the [source](progress.html) in its file viewer.

## What you can use today

Inspect and trim H.264 MP4 recordings, copy and cut large MP4 and FFV1 MKV files, put HEVC in MP4, join and overlay clips, read HLS playlists and mix audio tracks. Optional libraries add MP3, Opus, VP9 and AV1 support. The [user guide](guide.md) lists examples, dependencies and limits.

## Next milestone

1. Decode HEVC P and B frames in Blood.
2. Read and write MOV, H.264 in MKV, and MPEG-TS input.
3. Save frames as images and read image sequences.
4. Change frame rate and timing, fade and trim inside filters.
5. Match x264's quality options and speed up H.264 decoding.

The [parity list](parity.md) shows every tracked FFmpeg feature with its state and test.

## How to read the dashboard

[The workflow list](workflows.json) defines a small set of user tasks. A filled dot means the task maps to a named test group invoked by the [CLI suite](../tests/e2e.py). The extra codec, hardware and large payload tests are opt-in. The default suite also checks large offsets using sparse files. Empty dots mark proposed work. The list can grow. Each task counts once regardless of effort.

The other counters measure Blood test declarations, named CLI groups including negative tests, and filters advertised in CLI help. [CI results](https://github.com/HarjjotSinghh/bloodmpeg/actions/workflows/ci.yml) tell you whether the tests passed. Test counts alone say nothing about output quality or full FFmpeg compatibility.

The public chart shows the last eight distinct steps in the Blood test count along first-parent history, oldest first. The local report and CI artifact show the last eight commits, including flat steps. The short hashes link to each revision. See [how to refresh it](../CONTRIBUTING.md#progress-tracking).

## How big is the gap?

For scale, an Apple silicon Homebrew build of FFmpeg 9.0.2 listed 527 decoders, 190 encoders, 481 filters, 361 demuxers and 184 muxers. These are rows after the separator in each listing. Multiple implementations can handle the same codec. Counts vary by build.

```sh
for kind in decoders encoders filters demuxers muxers; do
  printf '%s ' "$kind"
  ffmpeg -hide_banner "-$kind" | awk '/^ +---/{on=1; next} on && NF>1{n++} END{print n}'
done
```

FFmpeg also provides [libraries and tools](https://ffmpeg.org/documentation.html), [filter graphs](https://ffmpeg.org/ffmpeg-filters.html) and [network protocols](https://ffmpeg.org/ffmpeg-protocols.html). The dashboard tracks the CLI workflows above. There is no defensible percentage for the entire FFmpeg project.
