# FFmpeg parity list

One row per FFmpeg feature. `done` means the named test compares the result with real FFmpeg and passes in the default suite. `partial` means part of the feature passes and the limit is stated. `missing` means no code yet. Tests live in [`tests/`](../tests). Rows in each group are ordered by how often people use the feature.

## Files and containers

| Feature | State | Test | Limit or note |
|---|---|---|---|
| MP4 stream copy (H.264, AAC) | done | `e2e.py` mp4, `timeline.py` | |
| MP4 stream copy over 256 MiB | done | `timeline.py` | |
| MP4 cuts over 256 MiB, with tags | partial | `large_cuts.py` | No edit list, so some cuts between keyframes are refused |
| HEVC in MP4, from MP4 or Annex B | done | `hevc_mp4.py` | Annex B with B-frames gets real display times, FFmpeg writes pts equal to dts |
| Fragmented MP4 output | done | `e2e.py` streaming | |
| Fragmented MP4 input | missing | | |
| MKV with FFV1 and AAC, copy and cuts | partial | `large_mkv.py`, `large_cuts.py` | FFV1 video only |
| MKV with H.264, HEVC, Opus and others | missing | | |
| MOV input and output | missing | | |
| MPEG-TS output | done | `e2e.py` streaming | |
| MPEG-TS input | missing | | |
| WebM with VP9, AV1 and Opus | partial | `new_video.py`, `webm_audio.py` | Opt-in, needs codec libraries |
| AVI, FLV, Ogg video | missing | | |
| Image files (PNG, JPEG, BMP, GIF) | missing | | |

## Streaming

| Feature | State | Test | Limit or note |
|---|---|---|---|
| HLS output | done | `e2e.py` streaming | TS segments, EVENT playlist |
| HLS input, finished and live | done | `workflows.py`, `live_hls.py` | |
| HLS master playlists | partial | `hls_master.py` | Separate audio renditions are refused |
| HLS discontinuities, AES-128, byte ranges | done | `hls_master.py` | The joined timeline is continuous and differs from FFmpeg's |
| HLS with fragmented MP4 segments | missing | | |
| DASH, RTMP, RTSP, SRT, UDP | missing | | |

## Video codecs

| Feature | State | Test | Limit or note |
|---|---|---|---|
| H.264 decoding, 8-bit progressive | partial | `e2e.py` h264, advanced | One slice per picture, no interlacing |
| H.264 encoding | partial | `e2e.py` quantized, rate_control | Constrained Baseline, no B-frames, no CRF or presets |
| HEVC intra decoding | done | `hevc_decode.py` | 8-bit 4:2:0 |
| HEVC P and B decoding | missing | | macOS uses VideoToolbox |
| HEVC encoding | partial | `encode_next.py` | macOS only, not verified on Linux |
| VP9 and AV1 | partial | `new_video.py`, `encode_next.py` | Opt-in, through C libraries |
| FFV1 | done | `e2e.py` video | |
| MPEG-2, MPEG-4 Part 2, ProRes, MJPEG | missing | | |

## Audio codecs

| Feature | State | Test | Limit or note |
|---|---|---|---|
| AAC-LC decoding | done | `e2e.py` aac, `long_audio.py` | Mono and stereo |
| AAC-LC encoding | partial | `e2e.py` encode_audio, `long_audio.py` | About 7 dB below FFmpeg's SNR at the same bitrate |
| WAV, RF64 and FLAC of any length | partial | `long_audio.py` | 16-bit, mono and stereo |
| MP3 and Opus | done | `audio_expansion.py` | Through C libraries |
| 24-bit and float samples, 5.1 | missing | | |
| HE-AAC, AC-3, Vorbis, ALAC | missing | | |

## Filters

| Feature | State | Test | Limit or note |
|---|---|---|---|
| hflip, vflip, negate | done | `e2e.py` video, `filters.py` | |
| crop, pad, transpose, drawbox, format, eq, boxblur | done | `filters.py` | Exact on yuv420p |
| scale | partial | `filters.py` | `neighbor` is exact, other kernels differ by up to 4 levels |
| overlay, hstack, vstack, split on one input | done | `workflows.py` | |
| overlay, hstack, vstack over 2 to 16 inputs | done | `multi_input.py` | MP4 inputs, even offsets |
| concat with audio | done | `multi_input.py` | MP4 inputs |
| amix | partial | `mixing.py` | Not in the same graph as several video inputs |
| volume, afade, highpass, lowpass, areverse | done | `audio_expansion.py` | |
| fps, setpts, fade, trim, xfade | missing | | |
| hue, gblur, unsharp | missing | | |
| drawtext, subtitles | missing | | |
| loudnorm, atempo, adelay, silencedetect | missing | | |

## Command line

| Feature | State | Test | Limit or note |
|---|---|---|---|
| `-ss`, `-t`, `-map`, `-c copy`, `-metadata`, `-af`, `-vf` | done | `e2e.py`, `timeline.py`, `workflows.py` | |
| `-to`, `-y`, `-n`, `-r`, `-s`, `-frames:v`, `-crf`, `-preset` | missing | | |
| Several outputs from one command | missing | | |
| ffprobe style output | partial | `timeline.py` | `--probe` prints its own JSON |
| SRT and WebVTT | done | `workflows.py` | |
| ASS, embedded subtitles | missing | | |

## Needs a person

1. Apple-only paths (VideoToolbox decoding and encoding) have not been checked since the move to Linux.
2. Nothing has been pushed. The branches are local until someone approves a push.
