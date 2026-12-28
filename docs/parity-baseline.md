# Bloodmpeg breadth baseline, 27 December 2026

Use revision `1d16d4fa555552ce4bd3f154daa0548f56c2c731` for all row numbers.
Number from one in file order at that revision. The inventories overlap, so
they have separate denominators. The local baseline binary SHA-256 was
`0da8672990ebb6c49fc74751279db00b9eac5e639d17ea072f4fcb0a4ae55846`.
The reference was FFmpeg 9.1-3+b1 on Linux.

| Inventory | Stable IDs | What was measured |
|---|---|---|
| [Feature list](parity.md) | P001–027 files, P028–038 streaming, P039–060 video codecs, P061–076 audio codecs, P077–109 filters, P110–127 CLI | 71 declared done and 56 partial out of 127. No missing row. |
| [Workflows](workflows.json) | W001–036 video, W037–054 audio, W055–081 files and streams | 81 labels point to test groups. Some groups cover multiple labels. W006 VideoToolbox has platform-specific code and remains unverified here. |
| [Recorded benchmarks](benchmarks-2026-12-24.json) | B001 copy MP4, B002 flip Y4M, B003 trim H.264, B004 decode H.264 | Four recorded pairs of workloads with eight samples per tool, dated 24 December. The recorded binary differs from this baseline. |
| Local wider benchmark | X001–007 decode, X008–010 encode, X011–013 filter, X014–016 audio, X017 copy | All 17 produced Bloodmpeg results. Equal recorded digests for X001–004 and X012–013. The X007 ProRes reference failed. Timing or differing digests alone cannot establish parity for the others. |

No entire original task was confirmed to have zero implementation. A test
group, a refusal or a completed timing run alone cannot establish support.
These counts describe the inventory, **not a percentage of all FFmpeg functionality**.

## Previously absent commands

The baseline rejected each of the following operations that FFmpeg accepted.
These are extra checks nested in or adjacent to the families above. Keep
them separate from the frozen rows, even if the parent row says done.

| ID | Family | Operation | Executable comparison |
|---|---|---|---|
| N01 | P015 segmentation | Split a video by reference frame numbers with `-segment_frames` | `tests/segments.py` |
| N02–03 | P087 audio filters | Add finite silence with `apad` or reinterpret a sample rate with `asetrate` | `tests/audio_filters.py` |
| N04–05 | P078 video filters | Draw a grid or swap U and V planes | `tests/filters.py` |
| N06 | P125 subtitles | Export plain SRT or WebVTT captions as LRC | `tests/subtitle_lrc.py` |
| N07–08 | P066 audio files | Read and write Sun AU audio | `tests/au.py` |
| N09–10 | P028 HLS | Mark the first discontinuity or write whole-second durations | `tests/hls_fmp4.py` with `playlist_markers` |
| N11–12 | P023 still pictures | Decode and encode RGB and RGBA QOI files | `tests/qoi.py` |

At baseline **0 of these 12** passed. To promote a new result, run the
comparison against the newly built binary with FFmpeg present. Check the
decoded data and metadata, including rejection cases. Type checks and
reference-only runs do not change this count.

## Additional gaps confirmed against the same baseline

These later probes use the same revision and leave the original inventories
and first twelve checks unchanged.

| ID | Family | Operation | Executable comparison |
|---|---|---|---|
| N13 | P124 probing | Read the first N selected packets with `-read_intervals %+#N` | `tests/ffprobe_output.py` |
| N14 | P117–118 metadata | Export global tags and movie chapter times with `-f ffmetadata` | `tests/ffmetadata.py` |
| N15–16 | P096 video sources | Generate 75% and 100% PAL colour bars | `tests/sources.py` |
| N17–18 | P066 audio files | Read and write uncompressed signed PCM AIFF | `tests/aiff.py` |

The original binary rejected all six.

## Executable comparisons on Linux

With FFmpeg 9.1-3+b1, the release build of `b30a457d` passed N02–N18.
The N01 test failed on the second MP4 segment with two AAC tracks and
`-reset_timestamps 1`. The compressed packets matched but the decoded
audio differed. With the MP4 clock fix in `49668038`, all 30 segment
comparisons and 19 output and refusal checks passed. This brings the
verified total across these two builds to **18 of 18**.

The next gap was reproduced against `b30a457d`. The previous binary
refused listener output. With `49668038`, the FFmpeg caller received
matching packets, video frames and audio samples at both tested packet
sizes. Both SRT input suites passed as well.

| ID | Family | Operation | Executable comparison |
|---|---|---|---|
| N19 | P038 SRT | Serve unencrypted MPEG-TS to a single SRT caller on Linux | `tests/srt_streams.py` |
| N20 | P124 probing | Print packet hex and ASCII with `-show_data` | `tests/ffprobe_payload.py` |
| N21 | P124 probing | Print packet MD5 or SHA256 with `-show_data_hash` | `tests/ffprobe_payload.py` |

Revision `49668038` refused N20 and N21. The `ff4f3644` build passed
24 packet comparisons and four refusals, plus 731 existing ffprobe checks.
The new fixtures cover MP4 with H.264 and AAC, two PCM WAV files, FLAC,
MP3 and ADTS AAC. Ogg payloads and stream extradata remain unsupported.

## Combined verification

The Linux build of `ff4f3644` (SHA-256
`0b81c9f5492a07d9503095706159c06a068732adc581559e333a785c02330f5a`) passed all 21 added
operations against FFmpeg and ffprobe 9.1-3+b1. The two runs used the
same executable and covered 15 test groups, including only the playlist
marker case from the HLS group. This is a focused check. The 127 original
rows and the benchmark inventory above remain unchanged.

## N22 · Decoded-stream checksum muxing

`-f md5` writes one digest for the decoded stream. This is a separate
output family from the per-packet inspection in N20–21. The original
127 rows and the benchmark inventory are unchanged.

The `ff4f3644` binary rejected both FLAC and Y4M with
`unsupported pipe format`. On Linux the `d1548a19` binary passed
[the MD5 comparison](../tests/md5_output.py) against FFmpeg and ffprobe
9.1-3+b1. All 15 results across stdout, `pipe:1` and local files matched.
The test also checks the hashes of raw decoded bytes, five stream
descriptions, overwrite behavior and eight refusals. A tagged WAV and a
FLAC with identical samples produced the same digest.

Coverage is limited to a single unfiltered local WAV, FLAC or progressive
8-bit YUV420 Y4M stream. Stream copy and mixed audio/video are unsupported.

## N23 · TIFF output

P024 covered TIFF input. N23 adds a writer for a single PackBits-compressed
picture. The frozen benchmark and the 127 feature rows retain their counts.

The `d1548a19` executable refused all seven original PNG-to-TIFF cases with
`unknown output format, specify -f`. On Linux, the `2d9562bb` executable
passed [19 comparisons](../tests/tiff_output.py) against FFmpeg and ffprobe
9.1-3+b1, including those seven. Decoding both outputs recovered the exact
source bytes. Stream fields and image tags matched, excluding encoder name
and storage offsets and lengths. The test checks strip bounds separately.

Both tools rejected a truncated PNG. Bloodmpeg also protected an existing
file and refused a conflicting codec. Verified inputs cover 8-bit and 16-bit
gray and RGB with and without alpha. Output uses little-endian classic TIFF
with interleaved samples. Other compression methods, tiles, multiple pages
and arbitrary metadata preservation are outside this check.

## N24 · Whole-stream SHA-256 output

`-f hash` uses SHA-256 by default. An explicit `-hash sha256` selects the
same algorithm. Blood’s `std.crypto.Sha256` consumes decoded samples or
frames incrementally, excluding file headers and metadata.

On Linux, `2d9562bb` refused both forms on FLAC and Y4M. Revision
`bf9dcbfb` passed [the checksum comparison](../tests/md5_output.py)
against FFmpeg and ffprobe 9.1-3+b1. All 20 SHA-256 outputs and 15 MD5
regression outputs matched, along with five stream descriptions. The
test also checks the digests independently against decoded bytes. Both
tools rejected the hyphenated algorithm name `SHA-256`.

Coverage is one local WAV or FLAC decoded to signed 16-bit little-endian
PCM, or one progressive 8-bit YUV420 Y4M stream. Output goes to `-`,
`pipe:1` or a local file. This build supported only SHA-256 under `-f hash`.
Stream copy, cuts, filters and mixed streams remain unsupported. This addition
leaves the frozen benchmark and original 127 feature rows unchanged.

## N25 · Select every Nth frame

The frame selection family (P090) gains `framestep`. Revision `bf9dcbfb`
refused all three original Y4M commands with an unknown filter error.
On Linux, `3f5a6839` passed [nine comparisons](../tests/framestep.py)
against FFmpeg and ffprobe 9.1-3+b1. Every decoded frame matched both the
reference and the expected input frame. The checks also compared stream
rates, time bases, packet timestamps and durations.

Seven Y4M cases cover positional and named steps, the default, a step
longer than the clip, fractional rates, chained steps and trimming.
A 30000/1001 fps source with step 4 produced 7500/1001 fps. Both `-vf`
and `-filter_complex` converted an H.264 MP4 to FFV1 in Matroska.
Both programs rejected zero, a negative step, a malformed value and an
unknown option.

Use a positive integer up to 2147483647. A reduced output rate denominator
above 1000000 and timeline `enable` expressions are unsupported. The tests
cover constant-rate inputs. This addition leaves the 127 rows and the
benchmark workloads unchanged.

## N26 · Find bright regions with bbox

The video analysis family (P099) gains `bbox`. For each frame, it reports
the smallest rectangle around all luma samples strictly above `min_val`
(default 16). The coordinates include both endpoints. If no sample
qualifies, the report contains only the frame number and timestamps.

```sh
bmpeg -i in.mkv -vf bbox=min_val=64 -an -c:v ffv1 out.mkv
```

Revision `3f5a6839` rejected the filter. On Linux, `4b4b1c75` passed
[four comparisons](../tests/bbox.py) against FFmpeg and ffprobe 9.1-3+b1.
The default, `min_val=64`, positional threshold 256 and a graph enabled
only on frames 1 through 3 matched the reference reports, including
`crop` and `drawbox` suggestions. The five-frame clip covers empty frames,
opposite corners and a single bright pixel. Both programs rejected
thresholds of −1 and 65536 and an unknown option.

The fixture uses 8-bit YUV420 H.264 in Matroska at 25 fps. The FFV1 output
preserved all decoded pixels. Stream rates, time base, packet timestamps
and durations matched the reference. The measurements cover stderr reports.
Y4M graph input and output, higher bit depths and frame metadata export
are outside this check. The feature count and benchmark workloads stay fixed.

## N27 · Whole-stream SHA-512 output

`bmpeg -i recording.flac -f hash -hash sha512 -` prints one SHA-512 digest
of the decoded audio. Blood’s `std.crypto.Sha512` processes chunks as they
arrive. The [input and output limits](guide.md) are the same as for SHA-256.

Revision `4b4b1c75` refused the command on WAV. On Linux, `05326192`
passed [15 SHA-512 comparisons](../tests/md5_output.py) against FFmpeg
9.1-3+b1 across FLAC, two WAV files and two Y4M clips. The test checks
stdout, `pipe:1` and local file output, compares all five stream descriptions
with ffprobe and verifies the digests independently with Python’s hashlib.
Both programs rejected `SHA-512` with a hyphen. All 20 SHA-256 and 15 MD5
regression comparisons also passed.

## N28 · Whole-stream SHA-384 output

`bmpeg -i recording.wav -f hash -hash sha384 -` prints a single digest
of the decoded stream. Blood’s `std.crypto.Sha384` processes each chunk as
it arrives. Omitting `-hash` still selects SHA-256.

Revision `05326192` rejected this command on a 440 Hz WAV. On Linux,
`21b2e256` matched FFmpeg 9.1-3+b1 on that recording and passed all
[15 SHA-384 output comparisons](../tests/md5_output.py). The fixtures
cover mono FLAC, 16-bit mono WAV, 24-bit stereo WAV and two progressive
8-bit YUV420 Y4M clips. Each ran with stdout, `pipe:1` and a local file.
All five stream descriptions matched ffprobe. The suite also checked
the digests against Python’s hashlib and confirmed both programs reject
the hyphenated name `SHA-384`.

Use one local stream without cuts, filters or stream copy. This option
applies to `-f hash` only. Packet inspection with `-show_data_hash` still
accepts MD5 and SHA-256.
