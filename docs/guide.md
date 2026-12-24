# bloodmpeg user guide

bloodmpeg reimplements FFmpeg workflows in [Blood](https://github.com/anomalyco/blood). The command is `bmpeg`. It can transcode H.264 and AAC-LC, remux compressed tracks, apply video filters and write streams to a pipe or HLS playlist.

The software H.264 and AAC-LC codecs, container handling and streaming logic are written in Blood. Blood's packages supply FFV1 and FLAC. On macOS, two C adapters connect the optional hardware paths to Apple VideoToolbox. The executable runs without FFmpeg.

## Build and test

Use [Blood 0.0.21](https://github.com/anomalyco/blood/releases/tag/v0.0.21) with a working native toolchain. Tested on macOS arm64 with Xcode Command Line Tools. Make uses the local compiler if present, otherwise it looks for `blood` on PATH. Make runs `blood pkg fetch` before checking the code. The first build needs network access to download the two packages pinned in the workspace lockfile.

```sh
make build
export PATH="$PWD/out:$PATH"
bmpeg --help
make test
```

Tests need Python 3, FFmpeg with libx264 and AAC, ffprobe and xxd. They generate temporary fixtures and compare decoded pixels, audio samples, packet hashes and timestamps against FFmpeg. The integration tests run `bmpeg` with an empty executable search path. Use the Make target to supply the Matroska fixtures. On a Mac with H.264 hardware, run `BMPEG_TEST_VT=1 make test` to include VideoToolbox and `sh vtdec/tests/run.sh` for extra pixel comparisons.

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

By default, MP4 output uses native H.264 at a constant quantizer of 23. Choose either a quantizer with `-qp` or an average bitrate with `-b:v`. Lower values retain more detail. Use `-qp 0` for lossless coding or `-c copy` to keep the compressed packets. Every regular MP4 and M4A has its index at the front. The CLI accepts `-movflags +faststart`.

```sh
bmpeg -i out/source.mp4 -b:v 600k -g 48 -c:a aac -b:a 96k out/small.mp4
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

AAC-LC is copied by default when writing video. A second input replaces the first input's audio. In regular MP4 and MKV, each track keeps its own duration. The supported stream selectors are `0:v`, `0:a` and `1:a` for inputs with one stream of the selected type. Use `-an` to ignore all audio tracks, including unsupported codecs.

```sh
bmpeg -i out/audio.wav -c:a aac -b:a 128k out/encoded.m4a
bmpeg -i out/source.mp4 -vn -c:a copy out/track.m4a
bmpeg -i out/video.mp4 -i out/track.m4a -map 0:v -map 1:a -c copy out/joined.mp4
bmpeg -i out/track.m4a out/decoded.flac
bmpeg -i out/track.m4a -c:a copy out/packets.aac
bmpeg -i out/packets.aac out/untrimmed.wav
```

Use M4A to preserve encoder delay and trailing padding. PCM conversion requires continuous AAC timestamps. Raw ADTS AAC has no equivalent trim metadata, so decoding an ADTS export can produce extra samples. WAV and FLAC support mono or stereo 16-bit PCM. You can convert between them in either direction. WAV and FLAC inputs are encoded to AAC-LC when the destination calls for AAC. Use `-c:a aac` or `-b:a` to re-encode an existing AAC track. The default target is 64 kb/s per channel or less at low sample rates. The encoder accepts mono and stereo at all 13 standard AAC rates. It targets an average bitrate across the whole input. Short clips can overshoot, and silence can use much less. The CLI reports the accepted range if a target is out of bounds.

### Stream video

```sh
ffmpeg -v error -i out/source.mp4 -f yuv4mpegpipe - | bmpeg -i - -b:v 600k -f mp4 - > out/pipe.mp4
bmpeg -i out/source.mp4 -c copy out/transport.ts
bmpeg -i out/source.mp4 -g 24 -hls_time 1 -b:v 600k -c:a aac -b:a 96k out/show.m3u8
bmpeg -i out/source.mp4 -movflags +empty_moov out/fragmented.mp4
```

Y4M files and stdin (`-` or `pipe:0`) are read one frame at a time. Send Annex B H.264, MPEG-TS or fragmented MP4 to stdout with `-f h264`, `-f mpegts` or `-f mp4` and `-` or `pipe:1`. The first frame can leave before the next one arrives. Fragmented MP4 uses one fragment per packet. Use `-c copy` to preserve H.264 packets, including B-frames, when converting a regular MP4 to fragmented MP4. ADTS audio can also go to stdout with `-f adts` after encoding finishes.

HLS writes an EVENT playlist and numbered MPEG-TS segments in the same directory. Serve those files with a separate HTTP server. Segments start at IDR pictures, so use a regular keyframe interval close to `-hls_time` (1–60 seconds, default 2). An unexpectedly long keyframe gap can exceed the published target duration and stop the stream. Each segment is limited to 64 MiB, with up to 100,000 segments. MPEG-TS and HLS stop with the video. Fragmented MP4 keeps the full audio track. They can leave partial output if a later frame fails.

### Use the Mac's video hardware

```sh
bmpeg -hwaccel videotoolbox -i out/source.mp4 -vf hflip \
  -c:v h264_videotoolbox -b:v 1.5M -g 48 -c:a copy out/hardware.mp4
```

The two switches work independently. `-hwaccel videotoolbox` requests hardware H.264 decoding from MP4. `-c:v h264_videotoolbox` requests hardware H.264 encoding with a default target of 4 Mb/s. Both fail if the requested hardware is unavailable. Filters and audio still run on the CPU.

### Other video workflows

```sh
bmpeg -i out/source.mp4 out/archive.mkv
bmpeg -i out/archive.mkv -vf crop=256:144:20:10,vflip out/crop.mp4
bmpeg -i out/archive.mkv -vf gray out/gray.mkv
```

Y4M input accepts progressive 8-bit 4:2:0 with untagged frames. Matroska supports FFV1 v3 video with an optional AAC-LC track, including files written by `bmpeg`. Use unlaced video SimpleBlocks, millisecond timestamps and a default frame duration.

Chain up to 16 filters in order. Options are `hflip`, `vflip`, `gray` (neutral chroma), `negate` (invert all planes), `crop=W:H:X:Y` with even offsets, and `scale=W:H` with nearest-neighbor sampling.

## Compatibility and limits

- **Native H.264 input** supports one `avc1` track in an unfragmented MP4. Use square pixels, no rotation, progressive 8-bit 4:2:0, even dimensions from 16 to 4096 and one slice per picture. The decoder handles Baseline, Main and High, CABAC and CAVLC, I/P/B pictures, up to 16 short-term references, weighted prediction and 8×8 transforms. It removes right and bottom padding before filtering. Interlacing, long-term references, custom scaling matrices, transform bypass, constrained intra prediction, picture order count type 1 and adaptive reference marking other than MMCO 1 are unsupported.
- **Native H.264 output** uses Constrained Baseline, I/P pictures, one reference and one slice per picture. The quantized encoder inserts an IDR every 120 pictures by default. Set `-g` from 1 to 255 to change it. HLS chooses an interval based on the segment target. The lossless encoder uses exact prediction and falls back to raw macroblocks when needed, with an IDR every 60 pictures. Bitrate targets are approximate. There is no hard peak rate or two-pass mode. Large or noisy streams may exceed hardware decoder limits. Raw Annex B output contains video only and carries no container timestamps.
- **AAC-LC decoding** accepts mono or stereo, one 1024-sample frame per packet and standard sample rates from 7350 to 96000 Hz. The decoder handles long and short windows, mid/side and intensity stereo, noise substitution and temporal noise shaping. HE-AAC, multichannel decoding and mixing are unsupported. AAC stream copy can carry more channels, subject to container limits.
- **Timing** uses rounded millisecond presentation times internally. The MP4 writer restores constant frame intervals when they fit that grid. For variable rates, the last picture uses the duration from the longest run of equal decode intervals. MP4 stream copy rebuilds decode timestamps. Complex edits, delayed audio, extra tracks and metadata such as color annotations can be rejected or lost.
- **Resource limits** apply to buffered inputs (MP4, MKV and audio), buffered encoded packets and decoded WAV output at 256 MiB each. Regular MP4 and MKV output buffers up to 100,000 pictures. The display reorder queue holds at most 16 pictures or 256 MiB. The AAC input limit is 500,000 packets. Peak memory can exceed these individual limits. Use lowercase file extensions.

This prototype is for trusted clips. Blood is pre-alpha. Only the documented subset of FFmpeg options is supported. Network protocols, HLS input and fragmented MP4 input are outside that subset.
