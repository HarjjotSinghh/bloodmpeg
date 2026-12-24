# bloodmpeg

bloodmpeg is an independent project to reimplement FFmpeg workflows in [Blood](https://github.com/anomalyco/blood). Its command is `bmpeg`.

The prototype can decode H.264 Baseline video from MP4, apply filters and write a lossless FFV1 Matroska file. It also converts between PCM16 WAV and FLAC. The MP4 reader and H.264 decoder are written in Blood here. The FFV1 and FLAC codecs come from the Blood project. The executable runs without FFmpeg.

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

Use a fresh output name each time. Generate a compatible MP4 test clip with FFmpeg, then decode it with `bmpeg`. Set `ref=1` explicitly because x264 can use several reference frames even in Baseline mode.

```sh
ffmpeg -n -f lavfi -i testsrc2=size=320x180:rate=24:duration=3 \
  -c:v libx264 -profile:v baseline -pix_fmt yuv420p -x264-params ref=1:threads=1 out/source.mp4
bmpeg -i out/source.mp4 out/decoded.mkv
```

Compare the decoded pixels. Both commands should print the same hash.

```sh
ffmpeg -v error -i out/source.mp4 -f hash -
ffmpeg -v error -i out/decoded.mkv -f hash -
```

For a filter chain, start with a raw Y4M clip or substitute the MP4 above.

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

## MP4 limits

Use an unfragmented MP4 with one `avc1` video track, square pixels and no rotation. The decoder accepts a subset of progressive H.264 Baseline with CAVLC, one slice per picture and I or P frames. Each P frame must use only the preceding picture as its reference. The decoder keeps the padded picture for prediction and removes right and bottom padding before filtering.

Files with audio tracks, B frames, multiple active references, CABAC, Main or High profile are unsupported. Many camera and phone videos fall outside these limits. Presentation times are rounded to milliseconds. For variable frame rates the last frame uses the nominal duration from the longest run of equal frame durations.

## Other formats and limits

- Other video inputs include progressive Y4M with untagged frames, or a single FFV1 v3 Matroska track using unlaced SimpleBlocks, millisecond timestamps and a default frame duration. Output is seekable FFV1 v3 Matroska. Multiple tracks are rejected. The codec must support the input configuration.
- Use 8-bit planar YUV420 with even dimensions from 16 to 4096. Chain up to 16 filters in order. Options are `hflip`, `vflip`, `gray` (neutral chroma), `negate` (invert all planes), `crop=W:H:X:Y` with even offsets, and `scale=W:H` with nearest-neighbor sampling.
- Audio supports mono and stereo 16-bit PCM WAV and native FLAC. Output preserves samples. Tags, display aspect metadata, color annotations and other ancillary metadata are discarded. Video output uses square pixels.
- Use lowercase file extensions. The program buffers files in memory and limits input, encoded video payload and decoded WAV output to 256 MiB each. It accepts up to 100,000 frames. Peak memory can be higher. A failed disk write can leave a partial destination.
- This prototype is for trusted test clips. It lacks H.264 encoding, MP4 output, AAC, combined audio and video, streaming and hardware acceleration. Blood is pre-alpha.
