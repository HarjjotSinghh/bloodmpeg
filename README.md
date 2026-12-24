# bloodmpeg

bloodmpeg is an independent project to reimplement FFmpeg workflows in [Blood](https://github.com/anomalyco/blood). Its command is `bmpeg`.

The prototype decodes H.264 Baseline, Main and High profile video from MP4, applies filters and writes lossless FFV1 video to Matroska. It copies an optional AAC-LC track without re-encoding. It also converts between PCM16 WAV and FLAC. This repository includes the MP4 reader and H.264 decoder, both written in Blood. The FFV1 and FLAC codecs come from the Blood project. The executable runs without FFmpeg.

## Build and test

Use [Blood 0.0.21](https://github.com/anomalyco/blood/releases/tag/v0.0.21) with a working native toolchain. Tested on macOS arm64 with Xcode Command Line Tools. Make uses the local compiler if present, otherwise it looks for blood on PATH. The first build needs access to the two packages pinned in the workspace lockfile.

```sh
make build
export PATH="$PWD/out:$PATH"
bmpeg --help
make test
```

The test target needs Python 3, FFmpeg with libx264, ffprobe and xxd. It creates temporary fixtures, runs the Blood tests and compares the release binary's decoded pixels, packet times and audio samples against FFmpeg. The integration tests give the converter an empty executable search path. Use the Make target to supply the Matroska test fixtures.

## Try it

Use a fresh output name each time. To try B-frames, multiple references and AAC together, make a three-second High profile test clip with silent stereo audio. The conversion itself runs without FFmpeg.

```sh
ffmpeg -n -f lavfi -i testsrc2=size=320x180:rate=24:duration=3 \
  -f lavfi -i anullsrc=r=48000:cl=stereo:d=3 -c:a aac \
  -c:v libx264 -profile:v high -pix_fmt yuv420p -bf 3 -refs 4 out/high.mp4
bmpeg -i out/high.mp4 out/high.mkv
```

Compare the decoded pixels. Both commands should print the same hash.

```sh
ffmpeg -v error -i out/high.mp4 -map 0:v -f hash -
ffmpeg -v error -i out/high.mkv -map 0:v -f hash -
```

To filter video and keep the AAC track, run `bmpeg -i out/high.mp4 -vf hflip out/mirror.mkv`. Matroska input currently supports video alone. For a chain of conversions, start with a raw Y4M clip.

```sh
ffmpeg -n -f lavfi -i testsrc2=size=320x180:rate=24:duration=3 -pix_fmt yuv420p out/source.y4m
bmpeg -i out/source.y4m -vf hflip out/flipped.mkv
bmpeg -i out/flipped.mkv -vf crop=256:144:20:10,vflip,scale=512:288 out/zoom.mkv
ffplay -autoexit out/zoom.mkv
```

For audio, supply a mono or stereo PCM16 WAV file.

```sh
bmpeg -i voice.wav out/voice.flac
bmpeg -i out/voice.flac out/restored.wav
```

## MP4 support

Use an unfragmented MP4 with one `avc1` video track, square pixels and no rotation. The decoder handles progressive 8-bit 4:2:0 streams with one slice per picture. It supports CAVLC and CABAC, I/P/B pictures, up to 16 short-term references, weighted prediction and the High profile 8×8 transform. It keeps padded reference pictures for prediction and removes right and bottom padding before filtering.

Presentation times are rounded to milliseconds. The decoder buffers up to 16 pictures for display reordering, subject to a 256 MiB queue limit. With variable frame rates, the last frame uses the duration from the longest run of equal frame durations.

The optional audio track must use AAC-LC with 1024 samples per packet and a standard channel configuration from 1 to 7. The writer copies the compressed packets and records encoder delay and trailing padding. Audio that starts late, additional tracks and complex edit lists are unsupported. The converter does not decode, mix or encode AAC.

Interlacing, multiple slices, long-term references, custom scaling matrices, lossless H.264 and 10-bit video are unsupported. The decoder also rejects constrained intra prediction, picture order count type 1 and adaptive reference marking operations other than MMCO 1.

## Other formats and limits

- Other video inputs include progressive Y4M with untagged frames, or a single FFV1 v3 Matroska track using unlaced SimpleBlocks, millisecond timestamps and a default frame duration. Output is seekable FFV1 v3 Matroska. Matroska input with multiple tracks is rejected.
- Use 8-bit planar YUV420 with even dimensions from 16 to 4096. Chain up to 16 filters in order. Options are `hflip`, `vflip`, `gray` (neutral chroma), `negate` (invert all planes), `crop=W:H:X:Y` with even offsets, and `scale=W:H` with nearest-neighbor sampling.
- Audio supports mono and stereo 16-bit PCM WAV and native FLAC. Output preserves samples. Tags, display aspect metadata, color annotations and other ancillary metadata are discarded. Video output uses square pixels.
- Use lowercase file extensions. The program buffers files in memory and limits input, combined encoded packets and decoded WAV output to 256 MiB each. It accepts up to 100,000 video frames and 500,000 AAC packets. Peak memory can be higher. A failed disk write can leave a partial destination.
- This prototype is for trusted test clips. It lacks H.264 encoding, MP4 output, streaming and hardware acceleration. Blood is pre-alpha.
