# FFmpeg parity list

One row per FFmpeg feature. `done` means the named test compares the result with real FFmpeg and passes in the default suite. `partial` means part of the feature passes and the limit is stated. `missing` means no code yet. Tests live in [`tests/`](../tests). Rows in each group are ordered by how often people use the feature.

## Files and containers

| Feature | State | Test | Limit or note |
|---|---|---|---|
| MP4 stream copy (H.264, AAC) | done | `e2e.py` mp4, `timeline.py` | |
| MP4 stream copy over 256 MiB | done | `timeline.py` | |
| MP4 cuts between keyframes | done | `edit_cuts.py`, `large_cuts.py`, `mp4_edits.py` | Written with an edit list like FFmpeg, and read back with the hidden pictures left out |
| HEVC in MP4, from MP4 or Annex B | done | `hevc_mp4.py` | Annex B with B-frames gets real display times, FFmpeg writes pts equal to dts |
| Raw H.264 and HEVC input | done | `raw_video.py`, `raw_sound.py` | `.h264`, `.264`, `.avc`, `.h26l`, `.hevc` and `.h265` files or `-f h264` and `-f hevc`, also from standard input, with `-r` and `-framerate`. Decoded, encoded or copied. Copies with B-frames get real display times, where FFmpeg writes broken ones. Up to 256 MiB, and the stream has to start with an IDR picture |
| Raw pictures without a header | partial | `raw_pixels.py`, `raw_gray8.py`, `raw_yvyu.py`, `raw_mono.py`, `raw_argb.py`, `raw_gbrp.py`, `raw_rgb0.py`, `raw_rgb48.py`, `raw_rgba64.py`, `raw_gray16.py`, `raw_ya16.py`, `raw_ya8.py` | `-f rawvideo` in and out, in files and pipes: rgb24, bgr24, rgba, bgra, gray, yuv420p, yuv422p, yuv444p, nv12 and nv21. Unfiltered raw argb and abgr convert directly to and from each other and rgb24, bgr24, rgba and bgra. Unfiltered planar gbrp and gbrap copy and convert directly to and from each other and rgb24, bgr24, rgba, bgra, argb and abgr at the input rate. The padded layouts rgb0, bgr0, 0rgb and 0bgr support direct packed RGB conversions. Unfiltered gray input expands to packed RGB or BGR with optional opaque alpha at its original rate. YA8 supports raw copies and conversion to gray, rgb24, bgr24, rgba or bgra. Gray16 supports lossless copies and byte swaps between gray16le and gray16be. With alpha, use ya16le or ya16be. Packed RGB48, BGR48, RGBA64 and BGRA64 support little- and big-endian copies and channel or byte order changes at the original size, channel count and rate. One-bit monow and monob input supports exact raw copies and expansion to gray, rgb24, bgr24, rgba or bgra. Exact copies and layout changes between yuv420p, nv12 and nv21. Packed yuyv422, yvyu422 and uyvy422 convert to one another and to and from yuv422p. Even-sized packed frames also convert to yuv420p. Copies preserve padding on odd widths. Raw yuv420p10le converts to and from yuv420p and p010le. P010 also converts to and from nv12 and yuv420p. On odd widths bmpeg keeps the final chroma pair that FFmpeg 9.1 can zero when packing P010. Even-sized packed and 10-bit frames encode to 8-bit H.264 in MP4 without filters. Filters need even sides and 8-bit 4:2:0 |
| Picture streams in a pipe | done | `raw_pixels.py`, `raw_pam.py`, `raw_pbm.py`, `raw_mono_pnm.py`, `raw_pnm_wide.py`, `raw_png16.py`, `raw_png16_out.py`, `raw_wide_pnm_out.py`, `raw_wide_roundtrip.py`, `raw_gray16.py`, `raw_ya16.py`, `raw_ya8.py` | `-f image2pipe` reads and writes MJPEG, PNG, BMP, binary PPM, binary PGM and PAM. Binary PBM (P4) is input only. One-bit monow and monob raw input can write 8-bit PGM and PPM. Dimensions must stay the same. Explicit 16-bit PNG input preserves gray, gray-alpha, RGB or RGBA words with matching channels. Packed 16-bit raw input writes PNG, PAM, grayscale PGM or RGB PPM with the original channel count. Grayscale PGM and PAM with 16-bit samples can output gray16le or gray16be. Grayscale-alpha PAM reads and writes ya8 at 8 bits and ya16le or ya16be at 16 bits. PAM keeps alpha and 16-bit samples on direct copies and requires consistent channel count and depth. Unfiltered 16-bit PPM and PAM can select packed RGB48 or RGBA64 layouts with matching channels, either byte order and optional red/blue swap |
| Fragmented MP4 output | done | `e2e.py` streaming | |
| Fragmented MP4 input | done | `fragmented_input.py`, `mp4_tracks.py`, `workflows.py` | Files of any size. From a URL up to 256 MiB |
| MKV with FFV1 and AAC, copy and cuts | done | `large_mkv.py`, `large_cuts.py` | |
| MKV with H.264, HEVC, AAC, Opus, MP3 and FLAC | done | `mkv_codecs.py`, `mkv_keep.py`, `mkv_sound.py` | Attachments are kept. H.264 when no encoder is named |
| MKV with several tracks, chapters and tags | done | `mkv_subtitles.py`, `mkv_codecs.py` | `-map 0` keeps every track, MKV to MKV only. `-ss` after an MKV input with B-frames keeps the keyframe at that very time, where FFmpeg starts with the next one (`-i f.mkv -ss 1 -c copy`: 50 pictures against 25) |
| MOV input and output | partial | `mov.py`, `mov_output.py`, `mp4_tracks.py`, `mjpeg.py`, `prores.py` | Files of any size, with tags, covers, chapters and rotation. H.264 or MJPEG output. The comment tag is written, `mov_finish.py` |
| MP3, Opus, FLAC and AC-3 in MP4 | done | `mp4_tracks.py`, `ac3.py` | Copied in and out |
| `-f segment` output | partial | `segments.py` | MP4, M4A, MKV, TS, WAV, MP3 and FLAC pieces, copied or encoded, with flat, CSV, M3U8 and ffconcat lists. Supports frame-number cuts on video, rotating filenames, bounded lists and entry prefixes. No `-strftime` or `-segment_atclocktime`. MP3, WAV and FLAC inputs up to 256 MiB |
| MPEG-TS output | done | `e2e.py` streaming | |
| MPEG-TS input | done | `ts_input.py`, `large_ts.py` | Files of any size and stdin. Time stamps that go back are refused |
| HEVC, MP2, AC-3 and E-AC-3 in MPEG-TS | partial | `ts_input.py`, `large_ts.py` | MP2 and AC-3 also go to MP4 |
| WebM with VP9, AV1 and Opus | partial | `new_video.py`, `webm_audio.py` | Opt-in, needs codec libraries |
| AVI input and output | partial | `avi.py` | Files of any size as input. Output holds H.264 or MJPEG, with B-frames, and PCM, MP3, AC-3 or AAC. H.264 output is limited to 256 MiB |
| FLV input and output | partial | `flv.py` | H.264, HEVC, AAC and MP3, copied or converted, also through pipes. Output always holds video. See RTMP for live publishing |
| Ogg video input | partial | `ogv.py` | Theora in `.ogv` files, 4:2:0 with even sizes, with Vorbis sound. Up to 256 MiB. No copy and no output |
| PNG, JPEG, BMP, PPM, PGM and PAM, single and numbered | partial | `images.py` | Any size, 16 bits and transparency between lossless pictures. Video and JPEG need even sizes from 16 to 4096. JPEG is within 0.75 dB of FFmpeg |
| TIFF input | partial | `images.py` | Reads raw, PackBits, LZW and Deflate. No fax, JPEG, CMYK or float files. See [N23](parity-baseline.md#n23--tiff-output) for output |
| WebP input | done | `webp.py`, `images.py`, `vp8_decode.py` | Lossless, lossy and animated, with transparency. Lossy stills use x86 FFmpeg rounding for RGB on every CPU |
| WebP output | partial | `webp.py` | Lossless, lossy and animated. Lossy files are smaller than libwebp's but can be up to 2.8 dB lower on smooth gradients. No `-cr_threshold`, `-cr_size` or `-noise` |
| GIF input and output | partial | `gif_input.py`, `images.py` | `-ss` and `-t` apply before `fps` filters |

## Streaming

| Feature | State | Test | Limit or note |
|---|---|---|---|
| HLS output | done | `e2e.py` streaming, `hls_fmp4.py` | EVENT, VOD and sliding playlists, AES-128, one file, append and sound alone. No encrypted fragmented MP4 |
| HLS input, finished and live | done | `workflows.py`, `live_hls.py` | |
| HLS master playlists | done | `hls_master.py`, `hls_fmp4.py` | Several variants and groups of sound, read and written |
| HLS discontinuities, AES-128, byte ranges | done | `hls_master.py` | The joined timeline is continuous and differs from FFmpeg's |
| HLS with fragmented MP4 segments | done | `hls_fmp4.py`, `large_ts.py` | A new initialization section has to describe the same tracks |
| DASH output | partial | `dash.py` | Static manifests. H.264 and HEVC video. No Opus, VP9 or AV1 |
| DASH input | partial | `dash.py` | One static period with MP4 segments and one stream of video, without encryption |
| MPEG-TS over UDP, RTP and TCP | partial | `net_streams.py` | An output is made in full before it is sent. No RTCP |
| RTMP | partial | `rtmp.py` | Publish and receive, including listen mode. Packet copy for AVC and HEVC, live H.264 encoding from indexed AVC MP4. Input uses a temporary FLV up to 16 GiB. No encrypted or tunnelled RTMP |
| RTSP input | partial | `rtsp.py`, `rtsp_media_types.py`, `rtsp_user_agent.py`, `rtsp_prefer_tcp.py`, `rtsp_control_urls.py`, `rtsp_reorder_size.py`, `rtsp_max_delay.py`, `rtsp_auth.py` | Interleaved TCP or unicast UDP with H.264 or single-layer HEVC and AAC. Both `udp+tcp` and `tcp+udp` try UDP first. `-rtsp_flags prefer_tcp` reverses the preference. UDP source filtering is always active and accepts `filter_src` with or without `prefer_tcp`. Control URLs must match the original host and port, allowing hostname case differences and an implicit port 554. Basic authentication from `user:pass@` in the URL retries once on a `401` Basic challenge while stripping credentials from request URIs and logs and refusing Digest-only or foreign-origin auth. Dual transport permits one retry on a 461 response to the first SETUP. Selects one supported payload per track from up to 16 SDP offers. Reassembles fragmented AAC-hbr frames. Use `-allowed_media_types` before `-i` to request audio, video or both. `-user_agent` sets the client identifier for the entire session. Local packet copy to MP4, MKV or MPEG-TS. H.264 and HEVC B-frame cuts from the start are tested over TCP and UDP to MP4 and MKV. RTP omits decode timestamps, so reconstructed HEVC timing can differ from the original file or FFmpeg's RTSP client. HEVC needs stable parameter sets and an initial random-access picture. UDP accepts reordering and identical duplicates within a 32-packet window from the control peer on consecutive ports. `-reorder_queue_size` sets the UDP window from 0 to 32 packets, with 0 and 1 disabling reordering and -1 restoring the default. Each track holds up to 512 KiB of queued data and waits up to 200 ms for a missing packet. `-max_delay` sets this wait in microseconds from 0 to 200000. Zero disables reordering. No Digest authentication or RTSP output |
| SRT | partial | `srt_streams.py`, `srt_receive.py`, `srt_listener.py` | MPEG-TS input and output as a caller or single-client listener through optional system libsrt-gnutls 1.5 on x86-64 and arm64 Linux. Numeric addresses and localhost only. Input is saved before conversion and output is prepared before sending. No rendezvous or encryption |

## Video codecs

| Feature | State | Test | Limit or note |
|---|---|---|---|
| H.264 decoding, 8-bit progressive | partial | `h264_streams.py`, `e2e.py` advanced | Slices, cropping, scaling matrices, long-term references, order count types 0 to 2, frame number gaps and lossless 4:2:0 work. Damaged pictures are refused. About as fast as one-thread FFmpeg when using 4 threads. 2.3 to 2.8 times slower than FFmpeg on all threads at 720p and 1080p |
| H.264 decoding, interlaced (PAFF and MBAFF) | done | `h264_interlaced.py` | Field pairs, single fields and frames that mix both, also with 10 bits |
| H.264 decoding, High 10, 4:2:2 and 4:4:4 | partial | `h264_interlaced.py` | Exact in Y4M output. Other outputs convert to 8-bit 4:2:0, which is close to swscale but not equal. No depth above 10 bits and no unequal luma and chroma depth |
| H.264 encoding with CRF, presets, B-frames and CABAC | partial | `h264_encode.py`, `e2e.py` rate_control | File size is about level with x264 at equal PSNR for the same preset name: 13% smaller to 7% larger on three 720p clips. The same CRF number does not give the same quality as x264. At 720p, x264 is 1.6 times faster with ultrafast, 4.3 times with veryfast and 1.7 times with medium, and slow is level. 8-bit 4:2:0 progressive only |
| `-maxrate` and `-bufsize` | done | `h264_encode.py` | Native H.264 with CABAC |
| Two passes with `-pass` and `-passlogfile` | done | `h264_encode.py` | Native H.264 with CABAC. The log is not x264's |
| HEVC decoding, 8-bit 4:2:0 | done | `hevc_decode.py`, `hevc_inter.py` | Intra, P and B pictures |
| HEVC Main 10 decoding | done | `hevc_main10.py` | 4:2:0. Stays 10-bit in Y4M, becomes 8-bit for filters and encoders |
| HEVC encoding | partial | `hevc_encode.py` | Main profile, 8-bit 4:2:0, with CRF, QP, average bitrate, rate limits, two passes, levels and ten presets. No 10-bit or HRD parameters. About 2 to 4 times slower than x265 at 720p |
| AV1 decoding | partial | `av1_decode.py` | 8 and 10-bit 4:2:0 with film grain, from IVF, WebM, MKV, MP4 and MOV, every picture equal to dav1d's. No 12-bit, monochrome, 4:2:2, 4:4:4 or spatial layers, and no `-c:v copy` from MP4. Slower than FFmpeg |
| AV1 encoding | partial | `encode_next.py` | Opt-in, through SVT-AV1 |
| VP8 decoding | done | `vp8_decode.py` | From WebM, MKV and IVF, every picture equal to FFmpeg's |
| VP9 decoding | partial | `vp9_decode.py` | Profiles 0 to 3 from IVF, WebM and MKV, every picture equal to FFmpeg's. 4:2:2, 4:4:0 and 4:4:4 only to Y4M, no picture size that changes, and not from MP4 |
| VP9 encoding | partial | `new_video.py`, `encode_next.py` | Opt-in, through libvpx |
| FFV1 | done | `e2e.py` video | |
| Colour tags and ranges | partial | `colour_tags.py` | Matrix, primaries, transfer and range go from the input to H.264, HEVC, MPEG-4 and ProRes files, and pictures get FFmpeg's colours. `-color_range` converts the samples. `-colorspace` only names the matrix and is refused when the samples would need another. `-color_primaries` and `-color_trc` change nothing, as in FFmpeg |
| MJPEG decoding and encoding | partial | `mjpeg.py` | In AVI, MOV and MKV, with progressive pictures, written in full range. Films made from it get limited range, where FFmpeg keeps full range. 4:2:2 and 4:4:4 chroma stays in Y4M and is averaged to 4:2:0 for encoders |
| MPEG-1 and MPEG-2 decoding | partial | `mpeg2.py` | 4:2:0 and 4:2:2 with D pictures, in elementary, program and transport streams and MKV. No scalable streams. AC-3 in program streams is refused. A 720p clip decodes about 10% faster than with FFmpeg |
| MPEG-4 Part 2 decoding | partial | `mpeg4.py` | Xvid and DivX in AVI, MP4 and MKV, with global motion, data partitions and short headers. A 720p clip decodes about 20% faster than with FFmpeg |
| ProRes decoding | partial | `prores.py` | All 422 profiles and 4444 with alpha. Full depth in Y4M, plus 8-bit 4:2:2 and 4:4:4 from whole unfiltered ProRes 422 tracks. Filters use 8-bit 4:2:0 |
| MPEG-1, MPEG-2 and MPEG-4 Part 2 encoding | partial | `mpeg2_encode.py`, `mpeg4_encode.py` | 8-bit 4:2:0 with B pictures, `-q:v`, `-b:v` and `-maxrate`. Progressive only, no quarter samples. Smaller files than FFmpeg at equal PSNR, but about 3 times slower |
| ProRes encoding | partial | `prores_encode.py` | 422 Proxy, LT, Standard and HQ in MOV. No 4444. 10-bit only from ProRes or HEVC Main 10 without filters |

## Audio codecs

| Feature | State | Test | Limit or note |
|---|---|---|---|
| AAC-LC decoding | done | `e2e.py` aac, `long_audio.py`, `audio_formats.py` | Up to 7.1 with downmix |
| AAC-LC encoding | partial | `e2e.py` encode_audio, `audio_formats.py` | Up to 8 channels. Raw ADTS cannot carry 2.1, quad or 6.1 |
| WAV, RF64 and FLAC of any length | done | `long_audio.py` | Any sample coding, up to 8 channels |
| MP3 and Opus | done | `audio_expansion.py`, `mp3_decode.py`, `opus_decode.py` | Decoding is native and at most 1 step of 65,536 from FFmpeg. Encoding goes through C libraries. MP3 in MPEG-TS can be extracted or re-encoded |
| 24-bit, 32-bit and float WAV, 24-bit FLAC, 5.1 | done | `audio_formats.py` | 32-bit samples become 24-bit in FLAC |
| Raw PCM files, and WAV with 8-bit, A-law, mu-law or 64-bit float samples | done | `raw_sound.py` | `-f s16le` and the 19 other names, in both byte orders. 64-bit floats pass through 32-bit ones. Converting such a WAV loses its tags, and its output stays below 4 GiB |
| Copy sound between containers | partial | `packet_copy.py` | Direct local MKV and TS track extraction, compatible MKV to MP4 and MOV copies, MP4 with MP3 to TS, padded Opus in MKV. No FLAC or Opus in MOV. Audio limit 256 MiB |
| Replace sound alongside copied or encoded video | partial | `sound_mux.py` | Matroska, WebM, MP4, MOV and MPEG-TS inputs. MKV defaults to AAC instead of Vorbis. Audio tracks are limited to 256 MiB. No E-AC-3 encoder |
| Sound and films from standard input | done | `raw_sound.py` | `-i -`, `pipe:` and `pipe:0`, for every kind of file that bmpeg reads. All but Y4M, and MPEG-TS and FLV named with `-f`, go through a temporary file next to the output |
| HE-AAC v1 and v2 decoding | partial | `he_aac.py` | Generated samples only. Uncut local copies to MP4 and M4A preserve packet times. ADTS detection checks the first packet of an `.aac` file. Local MKV extraction to WAV supports uncut HE-AAC v1 and v2 tracks up to 256 MiB |
| AC-3 and E-AC-3 decoding | partial | `ac3.py` | Up to 256 MiB. E-AC-3 with spectral extension and common 7.1 dependent extension substreams (Lrs/Rrs chanmap), without enhanced coupling or adaptive hybrid transform |
| Vorbis decoding | done | `vorbis.py` | Ogg up to 256 MiB, with chained streams and both floor types |
| MP1 and MP2 files as input | done | `mp2.py` | Same samples as FFmpeg |
| ALAC decoding and encoding | done | `alac.py` | Bit exact, in M4A up to 256 MiB |
| AC-3 and MP2 encoding | done | `ac3_encode.py`, `mp2.py` | To raw files, MP4, MOV, MKV and MPEG-TS. Not to MPEG program streams |
| Vorbis encoding | partial | `vorbis_encode.py` | To Ogg, MKV and WebM. 5.1 at low quality has more noise than libvorbis |

## Filters

| Feature | State | Test | Limit or note |
|---|---|---|---|
| hflip, vflip, negate | done | `e2e.py` video, `filters.py` | |
| crop, pad, transpose, drawbox, format, eq, boxblur | done | `filters.py` | Exact on yuv420p |
| scale | partial | `filters.py`, `graphs.py`, `scale_range.py` | The tested kernels and ranges are exact on x86, and one level away at most elsewhere. With explicit YUV420P output, `out_range` infers range from the input and earlier filters |
| overlay, hstack, vstack, split on one input | done | `workflows.py` | |
| overlay, hstack, vstack over 2 to 16 inputs | done | `multi_input.py`, `graphs.py` | MP4, MOV, MKV, TS, PNG and JPEG inputs. Odd and moving overlay positions, `enable` |
| concat with audio | done | `multi_input.py`, `graphs.py` | |
| `-f concat` lists, `-stream_loop` | partial | `joins.py`, `slideshows.py` | Compatible films and sound files, timed PNG or JPEG slides, MP4 and MOV inpoints and outpoints. The `concat:` protocol accepts local MPEG-TS or MP3 files. No URLs |
| `-c copy` of MP3, FLAC, WAV, AC-3, Opus and Ogg Vorbis files | partial | `sound_copies.py` | To a file of the same kind, whole or cut, with its tags. Vorbis only whole |
| amix | done | `mixing.py`, `graphs.py` | Also next to pictures in one graph |
| Graphs with only sound | done | `sound_graphs.py` | Into every sound format, and into MP4 and MKV. 24-bit inputs become 16-bit, and the tags of the input are not copied |
| volume, afade, highpass, lowpass, areverse | done | `audio_expansion.py` | |
| fps, setpts, fade, trim | partial | `timing_filters.py`, `graphs.py` | In `-vf` and in graphs. Fades to black, or in alpha |
| xfade and acrossfade | done | `xfade.py` | Every transition and `custom` expressions. Pictures equal FFmpeg |
| reverse, loop, tpad, select, tile, zoompan | done | `xfade.py` | A graph holds up to 1 GiB of pictures. See [N25](parity-baseline.md#n25--select-every-nth-frame) for `framestep` and its limits |
| curves, colorchannelmixer, vignette, hqdn3d | done | `more_filters.py`, `xfade.py` | Within a few levels, as they work on RGB in FFmpeg |
| rotate | done | `more_filters.py`, `graphs.py` | Transparent `fillcolor` too |
| lut, lutrgb, lutyuv, geq, colorkey, chromakey, noise, lenscorrection, perspective, deshake | done | `pixel_filters.py` | `perspective` with `eval=frame` is refused |
| blend, tblend, xstack | done | `pixel_filters.py`, `graphs.py` | |
| showinfo | done | `show_info.py` | |
| `-f lavfi` sources | partial | `sources.py`, `sound_sources.py`, `sound_layouts.py` | Pictures: `color`, `nullsrc`, `smptebars`, `testsrc` and `testsrc2`. Sound sources include `sine`, `anullsrc` and `aevalsrc` with sample number, time and rate. `anullsrc` and `aevalsrc` support all 30 standard 1 to 8 channel FFmpeg layouts with named layouts, `1c` to `8c` counts, speaker lists or decimal/hex masks. The last expression fills any remaining channels of the requested layout. `anoisesrc` generates mono white, pink, brown, blue or violet noise with an explicit seed. No stateful expressions, loops or combined picture and sound in one source text |
| yadif, bwdif, interlace, tinterlace, setfield, fieldorder | done | `interlace.py` | Exact on yuv420p. `interlace` refuses interlaced input, `fieldorder` refuses odd heights |
| framerate, thumbnail | done | `rate_filters.py` | Exact on yuv420p |
| cropdetect, blackdetect, blackframe, freezedetect | done | `measure_filters.py` | `cropdetect` supports `mode=black` only. See [N26](parity-baseline.md#n26--find-bright-regions-with-bbox) for `bbox` reports |
| psnr, ssim, identity | done | `measure_filters.py` | `ssim` from 15x15 |
| mpdecimate, decimate | partial | `measure_filters.py` | Inputs that end. No `ppsrc` |
| showwaves, showwavespic | partial | `measure_filters.py` | Mono and stereo, even sizes up to 4096 |
| minterpolate | done | `rate_filters.py` | Inputs that end |
| palettegen and paletteuse | done | `palette_gif.py` | Every `stats_mode`, `dither` and `diff_mode`. Exact for matching RGB samples, close after `scale`. Different RGB rounding or ties between equal colours at different opacity levels can change the palette on macOS |
| hue, gblur, unsharp | done | `timing_filters.py` | Exact on yuv420p |
| drawtext, subtitles, ass | partial | `draw_text.py`, `ass_subtitles.py`, `graph_text.py` | TrueType fonts, without hinting, ligatures or right-to-left text. Clips, blur, rotation, karaoke and drawings in ASS work. `Effect` and nested `\t` do not |
| adelay, atrim, pan, equalizer, bass, treble, silencedetect | done | `audio_filters.py` | |
| loudnorm, atempo, acompressor, dynaudnorm, agate, alimiter | done | `audio_dynamics.py` | Within 1 step of FFmpeg. loudnorm away from 192 kHz is within 0.1 LU |
| silenceremove, aecho, channelmap, volumedetect, ebur128 | done | `audio_dynamics.py` | |

## Command line

| Feature | State | Test | Limit or note |
|---|---|---|---|
| `-ss`, `-t`, `-map`, `-c copy`, `-metadata`, `-af`, `-vf` | done | `e2e.py`, `timeline.py`, `workflows.py` | |
| `-crf`, `-preset`, `-profile:v`, `-r`, `-q:v` | partial | `h264_encode.py`, `timing_filters.py`, `images.py`, `mjpeg.py` | `-q:v` for pictures and Motion JPEG only |
| `-frames:v`, `-shortest` | partial | `cli_options.py`, `images.py`, `mkv_sound.py` | Copying packets: MP4 or MOV to MP4, uncut, and into MKV, WebM and MPEG-TS |
| `-to`, `-sseof`, `-y`, `-n`, `-s`, `-loglevel` | done | `cli_options.py` | `-s` before `-i` is refused |
| `-threads`, `-filter_threads`, `-thread_queue_size`, `-max_muxing_queue_size` | partial | `cli_options.py` | Accepted and checked. bmpeg chooses its own threads and queues |
| `-strict`, `-tune`, `-x264-params`, `-x265-params`, `-fps_mode`, `-vsync`, `-level`, `-refs`, `-bsf`, `-map_metadata 0`, `-copyts` | partial | `cli_options.py` | Accepted when they ask for what bmpeg does anyway or match another option, and refused by name otherwise. The level written is the lowest that fits, and the native encoders place no key frames at scene cuts |
| `-map 0:a?`, `-map -0:s`, `-map 0:2`, `-map_metadata -1`, `-map_chapters -1` | done | `stream_choice.py` | `-map 0` with a negative map drops an MKV's attachments. Use `-map 0:m:language:eng` for tagged streams in local files. Program maps are refused |
| Tags, chapters and languages when encoding, and from MKV to MP4 | partial | `made_tags.py` | For MP4, MOV, M4A and H.264 or HEVC in MKV, with track titles and the default flag. Not for FFV1 in MKV |
| Tags and chapters in MP3, FLAC, Ogg Vorbis and Opus files | done | `sound_tags.py` | Kept from any input or set with `-metadata`, when encoding and with `-c copy`. Chapters go into MP3 and Opus files. The input's tags may take up to 16 MiB. WAV output gets no tags, and a graph with only sound drops them |
| `-f tee` | partial | `cli_options.py`, `tee.py` | Sequential outputs with `f=`, `select=` and `onfail=`. No FIFO or ignored failures for null and segment outputs |
| `-f null -` | done | `null_output.py` | Pictures and sound are read one after the other, so their reports are not interleaved. Subtitles are not decoded |
| Keyframes, progress, copy controls and MP3 quality | partial | `everyday_options.py` | H.264 and HEVC keyframe times or expressions and quantizer limits. Final progress for one file, including audio without video. For header-only copies the clock uses the first decode interval. FFmpeg can queue further packets before it notices the size cap. Intra and scene selection for numbered pictures. MP4 and MOV copies support track timing, tags, display aspect, 90 degree rotation, non-drop timecode and first audio or video stream dispositions. No negative offsets or subtitle dispositions. MP3 VBR levels 0 to 9. Async resampling only on continuous WAV input |
| `-fs` output size | partial | `file_size.py` | Soft limit on uncut local MP4 or MOV stream copies with one H.264 and/or AAC track. Buffered packets and metadata can take the file over the requested size |
| Several outputs from one command | done | `cli_options.py` | A `-filter_complex` graph runs again for each output |
| ffprobe style output | done | `ffprobe_output.py`, `ffprobe_payload.py` | Streams, format and packets as JSON, CSV or default text. Packet dumps and MD5 or SHA256 hashes for MP4, MOV, M4A, WAV, FLAC, MP3 and ADTS AAC. Ogg Vorbis probing reads a single logical stream. No chained Vorbis or HLS input |
| SRT and WebVTT | done | `workflows.py` | |
| Standalone ASS files | done | `ass_subtitles.py` | To and from SRT and WebVTT. SSA v4 styles are refused |
| Embedded subtitles | partial | `mkv_subtitles.py`, `subs_tracks.py` | Kept in MKV, MP4 and MOV, converted between them, and extracted to SRT, WebVTT or ASS. Not in MPEG-TS, HLS or fragmented MP4, and lost when the sound becomes AC-3, MP2 or Vorbis |

## Needs a person

1. Apple-only paths (VideoToolbox decoding and encoding) have not been checked since the move to Linux.
2. `devbox/swarm` is pushed after each merge that passes the full suite. Merging it to `main` and any release need approval.
