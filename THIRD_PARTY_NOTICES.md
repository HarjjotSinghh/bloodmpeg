# Third-party notices

bloodmpeg is an independent implementation. Its original code is available under the [MIT license](LICENSE).

- The [workspace lockfile](package.lock) pins the FFV1 and FLAC packages from [Blood 0.0.21](https://github.com/anomalyco/blood/tree/37743b769c9addf5c6ed0357caede6d6e8979992). Copyright (c) 2026 Anomaly. See the [Blood MIT notice](docs/blood-license.txt) and [upstream third-party notices](https://github.com/anomalyco/blood/blob/37743b769c9addf5c6ed0357caede6d6e8979992/THIRD-PARTY-NOTICES.md).
- The optional macOS adapters use Apple system frameworks, including VideoToolbox. Apple provides those frameworks separately.
- The codec adapters can load separately installed [mpg123](https://www.mpg123.de/), [LAME](https://lame.sourceforge.io/), [Opus](https://opus-codec.org/), [libvpx](https://github.com/webmproject/libvpx), [SVT-AV1](https://gitlab.com/AOMediaCodec/SVT-AV1) and [dav1d](https://code.videolan.org/videolan/dav1d). HTTP(S) uses [libcurl](https://curl.se/libcurl/). These projects supply their own terms and notices. Their binaries are not bundled here.
- Tests and examples use separately installed [FFmpeg and ffprobe](https://ffmpeg.org/legal.html) to generate fixtures and check results. The CLI does not invoke these tools or link FFmpeg libraries.

The project license covers the code. Check any separate codec patent or distribution requirements that apply to your use.
