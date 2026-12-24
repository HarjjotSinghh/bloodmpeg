# What works and what comes next

[Download the dashboard](https://raw.githubusercontent.com/HarjjotSinghh/bloodmpeg/main/docs/progress.html) and open the saved HTML file in a browser. It works offline. GitHub shows the [source](progress.html) in its file viewer.

## What you can use today

`bmpeg` can decode, filter and re-encode short H.264 MP4s, copy compressed tracks, convert AAC-LC, WAV and FLAC, and write HLS segments. It supports a [specific subset](guide.md#compatibility-and-limits) of streams, timestamps and command options. Test with copies of trusted clips.

## Next milestone: cut a long recording

1. **Read MP4 incrementally.** Process a file larger than 256 MiB with memory bounded by the active sample and reorder buffers. Test a second, longer input and compare peak memory.
2. **Inspect before converting.** Report tracks, codecs, dimensions, rates, start times and duration in machine-readable form. Compare the results with `ffprobe`.
3. **Seek and trim.** Add `-ss` and `-t`. Start decoding at the preceding keyframe, discard frames before the cut and trim the matching audio. Document keyframe limits for stream copy. Compare decoded frames and audio boundaries against FFmpeg on B-frame and variable-rate inputs.

After that, prioritize MP3 input, resampling, WebM with VP9 and Opus, HEVC input and network HLS. Broader work includes subtitles, metadata, complex filter graphs, more platforms, performance and robustness with untrusted inputs. These are proposals, with no release dates attached.

## How to read the dashboard

[The workflow list](workflows.json) defines a small set of user tasks. A filled dot means the task maps to a named test group invoked by the [CLI suite](../tests/e2e.py). The VideoToolbox group requires a suitable Mac and explicit opt-in. Empty dots mark proposed work. The list can grow. Each task counts once regardless of effort.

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
