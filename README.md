# bloodmpeg

bloodmpeg reimplements FFmpeg workflows in [Blood](https://github.com/anomalyco/blood). The command is `bmpeg`. It can filter H.264 video, encode it back to MP4, copy compressed tracks and decode AAC-LC to WAV or FLAC.

The H.264 encoders and decoder, AAC-LC decoder, MP4 and Matroska readers and writers are native Blood code in this repository. The Blood project supplies FFV1 and FLAC. The executable runs without FFmpeg.

## Build and test

Use [Blood 0.0.21](https://github.com/anomalyco/blood/releases/tag/v0.0.21) with a working native toolchain. Tested on macOS arm64 with Xcode Command Line Tools. Make uses the local compiler if present, otherwise it looks for `blood` on PATH. The first build needs access to the two packages pinned in the workspace lockfile.

```sh
make build
export PATH="$PWD/out:$PATH"
bmpeg --help
make test
```

Tests need Python 3, FFmpeg with libx264 and AAC, ffprobe and xxd. They generate temporary fixtures and compare decoded pixels, audio samples, packet hashes and timestamps against FFmpeg. The integration tests run `bmpeg` with an empty executable search path. Use the Make target to supply the Matroska fixtures.

## Try it

The first command creates a three-second High profile test clip with B-frames and silent stereo AAC. Use a fresh output name each time.

```sh
ffmpeg -n -f lavfi -i testsrc2=size=320x180:rate=24:duration=3 \
  -f lavfi -i anullsrc=r=48000:cl=stereo:d=3 -c:a aac \
  -c:v libx264 -profile:v high -pix_fmt yuv420p -bf 3 -refs 4 out/source.mp4
bmpeg -i out/source.mp4 -vf hflip,scale=640:360 -c:v h264 -c:a copy out/filtered.mp4
bmpeg -i out/source.mp4 -vn out/audio.wav
```

### Encode and remux

MP4 output uses H.264 at a constant quantizer of 23. Lower values retain more detail. Use `-qp 0` for lossless coding or `-c copy` to keep the compressed packets. Every MP4 and M4A has its index at the front. The CLI accepts `-movflags +faststart`.

```sh
bmpeg -i out/source.mp4 -qp 18 out/detail.mp4
bmpeg -i out/source.mp4 -qp 0 out/lossless.mp4
bmpeg -i out/source.mp4 -c copy out/remux.mp4
bmpeg -i out/source.mp4 -an -c:v copy out/video.mp4
bmpeg -i out/source.mp4 -c:v copy out/video.h264
```

To verify lossless encoding, compare the decoded video hashes.

```sh
ffmpeg -v error -i out/source.mp4 -map 0:v -f hash -
ffmpeg -v error -i out/lossless.mp4 -map 0:v -f hash -
```

### Extract or replace audio

AAC-LC is copied by default when writing video. A second input replaces the first input's audio. Each track keeps its own duration. The supported stream selectors are `0:v`, `0:a` and `1:a` for inputs with one stream of the selected type. Use `-an` to ignore all audio tracks, including unsupported codecs.

```sh
bmpeg -i out/source.mp4 -vn -c:a copy out/track.m4a
bmpeg -i out/video.mp4 -i out/track.m4a -map 0:v -map 1:a -c copy out/joined.mp4
bmpeg -i out/track.m4a out/decoded.flac
bmpeg -i out/track.m4a -c:a copy out/packets.aac
bmpeg -i out/packets.aac out/untrimmed.wav
```

Use M4A to preserve encoder delay and trailing padding. PCM conversion requires continuous AAC timestamps. Raw ADTS AAC has no equivalent trim metadata, so decoding an ADTS export can produce extra samples. WAV and FLAC support mono or stereo 16-bit PCM. You can convert between them in either direction. There is no AAC encoder.

### Other video workflows

```sh
bmpeg -i out/source.mp4 out/archive.mkv
bmpeg -i out/archive.mkv -vf crop=256:144:20:10,vflip out/crop.mp4
bmpeg -i out/archive.mkv -vf gray out/gray.mkv
```

Y4M input accepts progressive 8-bit 4:2:0 with untagged frames. Matroska supports FFV1 v3 video with an optional AAC-LC track, including files written by `bmpeg`. Use unlaced video SimpleBlocks, millisecond timestamps and a default frame duration.

Chain up to 16 filters in order. Options are `hflip`, `vflip`, `gray` (neutral chroma), `negate` (invert all planes), `crop=W:H:X:Y` with even offsets, and `scale=W:H` with nearest-neighbor sampling.

## Compatibility and limits

- **H.264 input** supports one `avc1` track in an unfragmented MP4. Use square pixels, no rotation, progressive 8-bit 4:2:0, even dimensions from 16 to 4096 and one slice per picture. The decoder handles Baseline, Main and High, CABAC and CAVLC, I/P/B pictures, up to 16 short-term references, weighted prediction and 8×8 transforms. It removes right and bottom padding before filtering. Interlacing, long-term references, custom scaling matrices, transform bypass, constrained intra prediction, picture order count type 1 and adaptive reference marking other than MMCO 1 are unsupported.
- **H.264 output** uses Constrained Baseline, I/P pictures, one reference and one slice per picture. The quantized encoder inserts an IDR every 120 pictures. The lossless encoder uses exact prediction and falls back to raw macroblocks when needed, with an IDR every 60 pictures. Neither enforces a bitrate budget. Large or noisy streams may exceed hardware decoder limits. Raw Annex B output contains video only and carries no container timestamps.
- **AAC-LC decoding** accepts mono or stereo, one 1024-sample frame per packet and standard sample rates from 7350 to 96000 Hz. The decoder handles long and short windows, mid/side and intensity stereo, noise substitution and temporal noise shaping. HE-AAC, multichannel decoding and mixing are unsupported. AAC stream copy can carry more channels, subject to container limits.
- **Timing** uses rounded millisecond presentation times internally. The MP4 writer restores constant frame intervals when they fit that grid. For variable rates, the last picture uses the duration from the longest run of equal decode intervals. MP4 stream copy rebuilds decode timestamps. Complex edits, delayed audio, extra tracks and metadata such as color annotations can be rejected or lost.
- **Resource limits** apply to each input, combined encoded packets and decoded WAV output at 256 MiB each. The program buffers files in memory. Peak memory can be higher. It accepts up to 100,000 video frames and 500,000 AAC packets, with a display reorder queue of at most 16 pictures or 256 MiB. Use lowercase extensions. A failed disk write can leave a partial file.

This prototype is for trusted test clips. Blood is pre-alpha. The CLI supports the combinations above and has no streaming, hardware acceleration or general FFmpeg option parser.
