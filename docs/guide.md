# bloodmpeg user guide

bloodmpeg reimplements FFmpeg workflows in [Blood](https://github.com/anomalyco/blood). The command is `bmpeg`. It converts between MP4, MOV, MKV, MPEG-TS and AVI, encodes H.264 and AAC-LC, runs audio and video filters, and writes streams to a pipe or HLS playlist.

The software video codecs, AAC, AC-3, Vorbis and ALAC, container handling and streaming logic are written in Blood. Blood's packages supply FFV1 and FLAC. C adapters connect Apple VideoToolbox, optional codec libraries and libcurl. The executable runs without FFmpeg.

## Build and test

Use [Blood 0.0.21](https://github.com/anomalyco/blood/releases/tag/v0.0.21) with a working native toolchain. Tested on macOS arm64 with Xcode Command Line Tools, and on x86-64 Debian sid with the packages in [the CI workflow](../.github/workflows/ci.yml). Make uses the local compiler if present, otherwise it looks for `blood` on PATH. Make runs `blood pkg fetch` before checking the code. The first build needs network access to download the two packages pinned in the workspace lockfile.

```sh
make build
export PATH="$PWD/out:$PATH"
bmpeg --help
make test
```

Tests need Python 3, FFmpeg with libx264, libx265 and AAC, ffprobe and xxd. They generate temporary fixtures and compare decoded pixels, audio samples, packet hashes and timestamps against FFmpeg. The integration tests run `bmpeg` with an empty executable search path. Use the Make target to supply the Matroska fixtures. On a Mac with H.264 hardware, run `BMPEG_TEST_VT=1 make test` to include VideoToolbox and `sh vtdec/tests/run.sh` for extra pixel comparisons.

Set `BMPEG_TEST_CODECS=1` to exercise the optional MP3, Opus, HEVC, VP9 and AV1 paths. Set `BMPEG_TEST_LARGE=1` for a copy with over 256 MiB of actual video packets. Allow at least 1.5 GB free for that test.

## Try it

The first command creates a three-second High profile test clip with B-frames and silent stereo AAC. Use a fresh output name each time.

```sh
ffmpeg -n -f lavfi -i testsrc2=size=320x180:rate=24:duration=3 \
  -f lavfi -i anullsrc=r=48000:cl=stereo:d=3 -c:a aac \
  -c:v libx264 -profile:v high -pix_fmt yuv420p -bf 3 -refs 4 out/source.mp4
bmpeg -i out/source.mp4 -vf hflip,scale=640:360 -c:v h264 -c:a copy out/filtered.mp4
bmpeg -i out/source.mp4 -vn out/audio.wav
```

### Inspect and cut

```sh
bmpeg --probe clip.mp4
bmpeg -i clip.mp4 -ss 00:00:02.500 -t 5 -c:a aac cut.mp4
bmpeg -i clip.mp4 -ss 2.5 -t 5 -vn speech.wav
bmpeg -i large.mp4 -c copy another.mp4
```

`--probe` prints JSON for local H.264 MP4 and MOV, AAC M4A or ADTS, FFV1 MKV, WAV, FLAC and Y4M files. Use seconds or a clock time for `-ss` and `-t`. The first sets the start, the second sets the duration. H.264 decoding starts at the nearest usable preceding IDR frame. Other decoders may have to process the whole prefix. Copied cuts to MP4 can start anywhere: the file keeps the pictures from the previous keyframe and an edit list hides them, as FFmpeg does. Reading such a file leaves them out again. Copied cuts to other formats start at a keyframe. AAC edits use delay and padding. Raw ADTS cannot carry those edits.

For regular local H.264 MP4 inputs above 256 MiB, the CLI indexes up to one million video packets and reads them on demand. It accepts a movie index and individual pictures up to 64 MiB each. Audio still has to fit in 256 MiB. Use `-c copy` for a regular MP4 copy, with `-ss`, `-t` and `-metadata` if needed. This reads video twice and writes the output incrementally. Audio-only conversion between WAV, FLAC, M4A, ADTS and MP4 reads and writes in chunks when it needs no filter, tag, mix or resampling.

For local FFV1 MKV, `--probe`, stream copy and short cuts can read past 256 MiB. Stream copy reads the packets twice and writes one cluster at a time. Each header can take up to 16 MiB, each video packet up to 256 MiB and all AAC packets together up to 256 MiB. The index holds up to one million frames. Use all-intra FFV1 for cuts, which also work with `-c copy`.

```sh
bmpeg --probe archive.mkv
bmpeg -i archive.mkv -c copy backup.mkv
bmpeg -i archive.mkv -ss 90 -t 2 excerpt.y4m
```

### Everyday options and several outputs

To split a file into separate video and audio files without re-encoding, use the tee muxer.

```sh
bmpeg -i clip.mp4 -map 0:v -map 0:a:0 -c copy -f tee '[select=v]video.mkv|[select=a:f=ipod]audio.m4a'
```

Outputs run in order. To continue after a local write error, put `onfail=ignore` inside that output's brackets. The default is `onfail=abort`. The command fails if all outputs fail. Invalid stream selections, input errors and overwrite checks still stop the command.

```sh
bmpeg -y -i clip.mp4 -ss 1 -to 4 -s 640x360 small.mp4
bmpeg -sseof -3 -i clip.mp4 ending.mp4
bmpeg -i clip.mp4 -i music.m4a -map 0:v -map 1:a -c:a aac -shortest scored.mp4
bmpeg -i clip.mp4 -frames:v 100 start.mp4 -vn sound.wav -ss 2 -frames:v 1 poster.png
bmpeg -i song.wav -af silencedetect=n=-50dB:d=0.5 -f null -
bmpeg -v quiet -show_streams -show_format -of json clip.mp4
```

```sh
bmpeg -progress pipe:1 -benchmark -i clip.mp4 -c:v libx264 -force_key_frames 'expr:gte(t,n_forced*2)' keyed.mp4
bmpeg -i clip.mp4 -map 0:m:language:eng -c copy english.mp4
bmpeg -i clip.mp4 -vn -q:a 2 sound.mp3
```

The first command forces a keyframe every two seconds. Use `-force_key_frames 0,1.5,3` for specific times. The final progress report covers one output file. It goes to standard output with `pipe:1`, standard error with `pipe:2` or a new file by name. The benchmark reports elapsed time and, on Linux, process CPU time. For MP3, `-q:a` selects variable bitrate from 0 (highest quality) to 9. Leave out `-b:a` when using it.

For a local MP4 or MOV with one H.264 video track and one AAC audio track, use `bmpeg -i clip.mp4 -c copy -fs 5M short.mp4`. The size is a soft limit in bytes. Use `5M` for 5,000,000 bytes or `5Mi` for 5,242,880. Buffered packets and final metadata can take the file over that limit. Time cuts and encoding cannot be combined with this option.

Time options before `-i` cut that input, and after the inputs they cut the output, as in FFmpeg. An existing output file is an error unless you give `-y`. Options between two outputs belong to the second one. The filters run again for each output. When packets are copied, `-frames:v` and `-shortest` work only from MP4 or MOV to MP4 without a cut. WebM output takes them only with `-an`.

Options that ask for what bmpeg does anyway, such as `-strict experimental`, `-avoid_negative_ts auto`, `-map_metadata 0` or `-tune film`, are accepted and change nothing. `-x264-params` and `-x265-params` take the settings that have an option here, such as `keyint`, `bframes`, `crf` and `vbv-maxrate`. Anything else is refused by name, so no setting is ignored in silence.

`-f null -` reads and filters the input and keeps nothing. Use it to measure with `silencedetect`, `volumedetect`, `ebur128` or `showinfo`, to check that a file decodes, or for the first of two passes.

Use `-f hash` to compare the decoded content of two files. It writes one checksum for the whole stream. SHA-256 is the default. Use `-hash sha256`, `-hash sha384` or `-hash sha512` in any letter case, without a hyphen in the algorithm name. For MD5 use `-f md5`. WAV and FLAC samples, and ALAC sound in M4A, become signed 16-bit little-endian PCM. Progressive 8-bit YUV420 Y4M contributes only the picture bytes. File headers, tags and frame markers are excluded.

```sh
bmpeg -i recording.flac -f hash -
bmpeg -i recording.wav -f hash -hash sha512 -
bmpeg -i frames.y4m -f hash -hash sha384 frames.sha384
bmpeg -i frames.y4m -f md5 frames.md5
```

Use one local file and one stream, without cuts, filters or stream copy. Write to a local file, `-` or `pipe:1`. Use the packet options below to inspect compressed packets individually.

`-show_streams`, `-show_format` and `-show_packets` print what ffprobe prints, as `json`, `csv` or `default`. `-select_streams` and `-show_entries` narrow the output. Cover art and HLS input are left out.

To inspect the first three packets of a video track, select the stream before limiting the packet count. The first command prints SHA-256 hashes. The second shows the first packet in hex and ASCII.

```sh
bmpeg -select_streams v:0 -read_intervals '%+#3' -show_entries packet=pts,size,data_hash -show_data_hash sha256 -of json clip.mp4
bmpeg -select_streams v:0 -read_intervals '%+#1' -show_packets -show_data clip.mp4
```

Packet inspection works with MP4, MOV, M4A, WAV, FLAC, MP3 and ADTS AAC. Use `-show_data_hash md5` or `-show_data_hash sha256` for packets up to 32 MiB. Hex dumps support packets up to 4 MiB. These options require packet output and cannot be combined with stream output.

### Use MOV, MKV and MPEG-TS

```sh
bmpeg -i phone.mov -c copy phone.mp4
bmpeg -i clip.mp4 clip.mov
bmpeg -i show.mkv -map 0:v -map 0:a:1 -c copy second-language.mp4
bmpeg -i broadcast.ts -c copy broadcast.mp4
bmpeg -i show.mkv -map 0 -c copy same-tracks.mkv
bmpeg -i show.mkv -map 0:s:0 captions.srt
```

A map can also name a stream by its place in the file, ask for one that may be missing, or leave some out. `-map_metadata -1` drops the tags, and `-map_chapters -1` the chapters.

```sh
bmpeg -i clip.mp4 -map 0:v -map '0:a?' -c copy out.mkv
bmpeg -i show.mkv -map 0 -map -0:s -c copy no-subtitles.mkv
bmpeg -i clip.mp4 -map_metadata -1 -c copy untagged.mp4
```

MP4, fragmented MP4, MOV and MPEG-TS files can have any size. From a URL, fragmented MP4 is limited to 256 MiB. MOV carries AAC or PCM audio, with tags, covers, chapters and rotation. MP4 also takes copied MP3, Opus, FLAC and AC-3 tracks, and `-map 0` keeps every track. MKV holds H.264 or HEVC with AAC, Opus, MP3 or FLAC, and copied cuts start at a keyframe. `-map 0` keeps every track, chapter and tag from MKV to MKV. Text subtitles in MKV also go to SRT, WebVTT or ASS files.

### Use AVI, Motion JPEG and older video

```sh
bmpeg -i old-camera.avi -crf 20 clip.mp4
bmpeg -i recording.mpg -crf 20 recording.mp4
bmpeg -i master.mov -crf 18 master.mp4
bmpeg -i clip.mp4 -c:v mjpeg -q:v 3 edit.mov
bmpeg -i clip.mp4 -c:a mp3 clip.avi
```

`bmpeg` reads Motion JPEG, MPEG-1, MPEG-2, MPEG-4 Part 2 (Xvid and DivX), ProRes 422 and ProRes 4444 from AVI, MOV, MP4, MKV and MPEG files. It always encodes them again; `-c:v copy` is refused. AVI output holds H.264 or Motion JPEG, with PCM, MP3, AC-3 or AAC sound. H.264 in AVI is limited to 256 MiB. Pixels are treated as square. `-pix_fmt yuv422p10le` writes the 10-bit samples of a ProRes file to Y4M.

To convert a whole ProRes 422 track to 8-bit Y4M, use `bmpeg -i master.mov -pix_fmt yuv444p frames.y4m`. Use `yuv422p` to keep the original chroma width. Both preserve every row of colour samples when the video is untrimmed and unfiltered. Trimming or filtering uses the 4:2:0 pipeline.

### Encode ProRes, MPEG-2 and MPEG-4

```sh
bmpeg -i clip.mp4 -c:v prores -profile:v hq -c:a pcm_s16le edit.mov
bmpeg -i clip.mp4 -c:v mpeg4 -q:v 4 clip.avi
bmpeg -i clip.mp4 -c:v mpeg2video -b:v 6M disc.mpg
```

`-c:v prores` and `prores_ks` write the 422 profiles `proxy`, `lt`, `standard` and `hq` to MOV. `mpeg4` and `libxvid` go to MP4, MOV, AVI or MKV. `mpeg2video` and `mpeg1video` go to MPEG-TS, MKV, `.mpg`, `.m2v` or `.m1v`. A `.mpg` file is an MPEG-2 program stream with MP3 sound. Set the quality with `-q:v`, or the bitrate with `-b:v`, `-maxrate` and `-bufsize`; without either the target is 200 kb/s, as in FFmpeg. Pictures are progressive, and MPEG-1 and MPEG-2 need one of their coded frame rates. The packets of a file may take up to 1 GiB.

### Work with FLV and Ogg video

```sh
bmpeg -i recording.flv -c copy recording.mp4
bmpeg -i clip.mp4 -c copy clip.flv
bmpeg -i lecture.ogv -crf 20 lecture.mp4
```

FLV holds H.264 or HEVC with AAC or MP3, and FLV output always needs a video track. Converting to FLV writes a temporary MP4 file next to the output. Ogg video is input only: Theora with Vorbis sound in an `.ogv` file, up to 256 MiB, always encoded again.

### Save and read pictures

```sh
bmpeg -i clip.mp4 -ss 2 -frames:v 1 poster.png
bmpeg -i clip.mp4 -vf fps=1 -q:v 3 shot-%03d.jpg
bmpeg -framerate 24 -i frame-%04d.png -crf 20 frames.mp4
bmpeg -i clip.mp4 -vf fps=10,scale=320:-2 clip.gif
bmpeg -i clip.mp4 -filter_complex '[0:v]fps=10,split[a][b];[a]palettegen[p];[b][p]paletteuse' clip.gif
bmpeg -i sticker.gif -crf 20 sticker.mp4
bmpeg -i photo.png -quality 80 photo.webp
bmpeg -i clip.mp4 -vf fps=10 -loop 0 clip.webp
bmpeg -i scan.tiff scan.png
bmpeg -i photo.png -frames:v 1 photo.tiff
bmpeg -pattern_type glob -framerate 5 -i 'shots/*.png' shots.mp4
```

PNG, JPEG, WebP, BMP, PPM, PGM, PAM and GIF work in both directions. TIFF output (`.tif` or `.tiff`) uses PackBits compression. Direct PNG conversions preserve 8-bit or 16-bit gray and RGB samples, including alpha. `palettegen` and `paletteuse` give a GIF its best 256 colors. WebP output takes `-lossless 1`, `-quality` from 0 to 100 and `-compression_level` from 0 to 6, and `-loop 0` repeats an animation without end. Lossless pictures convert to each other at any size and keep 16-bit samples and transparency where the output format can hold them. Video and JPEG need even sides from 16 to 4096. `-start_number` and `-loop` work as in FFmpeg. `-frames:v` also ends a video made from pictures.

### Work with other codecs

Install the optional libraries **before building**. The commands below use Homebrew on Apple silicon. On Debian, `apt install libvpx-dev libopus-dev libmp3lame-dev` covers all but AV1 encoding. HEVC encoding needs no library. AV1 and VP9 decoding need no library. VP9 and AV1 encoding require headers at build time. Rebuild if you installed them later.

```sh
brew install lame opus libvpx svt-av1
make build
bmpeg -i recording.mp3 -ac 1 -ar 16000 -af volume=0.5 speech.wav
bmpeg -i speech.wav -c:a libopus -b:a 64k speech.opus
bmpeg -i recording.wav -c:a libmp3lame -b:a 128k recording.mp3
bmpeg -i clip.mp4 -an -c:v libvpx-vp9 -b:v 800k clip.webm
bmpeg -i clip.webm -c copy clip.ivf
bmpeg -i av1.ivf frames.y4m
bmpeg -i camera.mp4 -c:v copy original.hevc
bmpeg -i camera.mp4 -an decoded.y4m
bmpeg -i frames.y4m -c:v hevc -b:v 2M preview.hevc
bmpeg -i frames.y4m -c:v av1 -b:v 800k video.ivf
bmpeg -i video.ivf -i speech.opus -c copy talk.webm
bmpeg -i frames.y4m -i speech.wav -c:v vp9 -c:a opus talk-vp9.webm
bmpeg -i talk.webm -c:a copy original.opus
bmpeg -i talk.webm -vn decoded.wav
```

- AC-3, E-AC-3, Ogg Vorbis and Apple Lossless inputs are decoded without a library, up to 256 MiB each. `-c:a alac` writes Apple Lossless to M4A. AC-3, E-AC-3 and Apple Lossless can be copied into MP4 and, except E-AC-3, into M4A. Vorbis can be converted but not copied.
- `-c:a ac3`, `-c:a mp2` and `-c:a vorbis` encode without a library, with `-b:a` or, for Vorbis, `-q:a`. MP1 and MP2 files can be inputs. The MPEG program stream output keeps MP3 sound.
- MP3 and Opus are decoded in Blood, without a library; Opus with up to 7.1 channels. LAME encodes MP3. Without `-b:a`, MP3 takes LAME's bitrate for the sample rate and channels: 128 kbit/s for stereo and 64 for mono at 44.1 and 48 kHz. Other values take the closest bitrate that MP3 has. libopus encodes Ogg Opus, at 48 kHz. Audio filters include `volume`, `afade`, `highpass`, `lowpass`, `areverse`, `adelay`, `atrim`, `asetpts`, `aresample`, `pan`, `equalizer`, `bass`, `treble` and `silencedetect`. The CLI trims before filtering. Use `-ac 1` or `-ac 2` for mono or stereo, also to mix 5.1 down. The level of the mix follows FFmpeg: into AAC, and from float sound into MP3 or Opus, it is about 3 dB louder than into WAV or FLAC, and loud passages can clip.
- VP9 from IVF, WebM and MKV is decoded in Blood in profiles 0 to 3. 4:2:2, 4:4:0 and 4:4:4 can only be written as Y4M, and a picture size that changes is refused. VP9 encoding uses libvpx. AV1 from IVF, WebM and MKV is decoded in Blood: 4:2:0 with 8 or 10 bits, including film grain. 12-bit, monochrome, 4:2:2, 4:4:4, spatial layers and a picture size that changes are refused. 10-bit video stays 10-bit only in Y4M without filters. AV1 encoding requires SVT-AV1 3 or newer with matching headers and library versions. Use progressive 8-bit 4:2:0 video with even dimensions from 64 to 4096 and rates from 1 to 240 fps. The output is IVF or WebM.
- WebM combines constant-rate VP9 or AV1 with one mono or stereo Opus track. Packet copy preserves the audio pre-skip and end trim. Use `-an` to drop audio when converting to video-only IVF. Laced tracks, timestamp gaps and multiple audio tracks are unsupported. For AAC in MP4 or FFV1 MKV, specify `-c:a opus` to include audio.
- HEVC can be copied into MP4 from an MP4 or a raw stream on every platform, including Main 10. On Linux, a Blood decoder handles 4:2:0 I, P and B pictures in Main and Main 10. On macOS, HEVC Main decoding uses Apple VideoToolbox.
- HEVC encoding with `-c:v libx265` or `-c:v hevc` is written in Blood: Main profile, 8-bit 4:2:0, progressive. It takes one of `-crf`, `-qp` and `-b:v`, plus `-preset`, `-g`, `-bf` and `-tag:v hvc1` or `hev1`. The output is MP4, MOV, MKV, MPEG-TS or a raw stream. It also takes `-maxrate` with `-bufsize`, two passes with `-pass`, `-level`, and `-tune` with `psnr`, `ssim` or `zerolatency`. Other tunes and `-x265-params` are refused. On macOS, `-c:v hevc_videotoolbox` uses the Apple encoder and writes raw Annex B with no timestamps.
- Raw `.hevc` and `.h265` inputs default to 25 fps. Copy from a regular HEVC MP4 with `-c:v copy`.
- Keep clips short when encoding AV1 or VP9, or HEVC with VideoToolbox. These paths buffer up to 256 MiB of Y4M frames before encoding.

### Mix audio

```sh
bmpeg -i left.wav -i right.wav -filter_complex amix mix.wav
bmpeg -i voice.wav -i bed.flac -filter_complex "[0:a][1:a]amix=inputs=2:duration=first:weights='1 0.3'[out]" -map '[out]' mix.flac
```

Use 2 to 16 inputs, with up to 256 MiB of decoded WAV data in total. Set `inputs=N` for more than two. Input labels set the order. Tracks start together at the first track's sample rate. The mix is stereo if any track is stereo. Use `-ar` and `-ac` for the output.

By default the mix lasts until the longest input ends. Choose `duration=shortest` or `duration=first` to end earlier. Weights are normalized by default. Use `normalize=0` to add samples directly, which can clip. When a track ends, the default gain adjustment takes two seconds. Use `dropout_transition=0` for an immediate change. The ramp uses 1024-frame blocks and can differ from FFmpeg.

### Use captions, tags, graphs and URLs

```sh
bmpeg -i captions.srt captions.vtt
bmpeg -i clip.mp4 -c copy -metadata title="Day one" tagged.mp4
bmpeg -i clip.mp4 -filter_complex '[0:v]split[a][b];[b]hflip[c];[a][c]hstack[out]' -map '[out]' pair.mp4
bmpeg -i https://example.org/clip.mp4 -c copy local.mp4
bmpeg -i https://example.org/show.m3u8 -c copy show.ts
bmpeg -i https://example.org/live.m3u8 -t 30 -c copy capture.ts
```

Replace the example URLs with trusted direct links. HTTP(S) uses libcurl and expects a 200 response. Only HLS playlists, keys and segments may redirect, up to five times and within the same origin. The filename must end in the format extension. Downloads are buffered up to 256 MiB. HLS accepts live or finished playlists with MPEG-TS, fragmented MP4, AAC, MP3 or AC-3 segments on the same origin. Each segment can be up to 64 MiB. A master playlist selects the variant with the largest picture. Separate audio renditions, discontinuities, AES-128 keys, byte ranges and a changing initialization section work. SAMPLE-AES and low-latency parts are refused. A local `.m3u8` path works too, and so does a static MPEG-DASH manifest (`.mpd`) with MP4 segments.

Live capture starts with the last three listed segments and writes each segment as it arrives. Use `-f mpegts -` to pipe it. With `-t` capture stops after the segment that reaches the requested duration. Otherwise it follows updates until the playlist ends. A missing sequence number or stalled stream stops capture with an error and leaves complete segments on disk.

Captions convert between standalone SRT, WebVTT and ASS files. Tags such as `title`, `artist`, `album` and `comment` are written to regular MP4, M4A, MP3, FLAC, Ogg Vorbis and Opus output. Encoding to these files, MOV or MKV keeps the tags, chapters, languages and track titles of the input, as FFmpeg does, and `-metadata` adds to them or replaces them. Video graphs can split one input, filter the branches and combine them with `hstack`, `vstack` or `overlay`. Use one output and map it as `[out]`.

```sh
bmpeg -i main.mp4 -i logo.mp4 -filter_complex "[0:v][1:v]overlay=10:10" marked.mp4
bmpeg -i one.mp4 -i two.mp4 -filter_complex "[0:v][0:a][1:v][1:a]concat=n=2:v=1:a=1[v][a]" -map "[v]" -map "[a]" joined.mp4
```

Graphs take 1 to 16 inputs. An input is an MP4, MOV, MKV or MPEG-TS video, a PNG or JPEG picture, or a sound file. Repeat a picture with `-loop 1 -t SECONDS` before its `-i`, or use `-shortest` to hold it until the sound ends. PNG alpha is kept, so a logo can be transparent.

```sh
bmpeg -i main.mp4 -i logo.png -filter_complex "[0:v][1:v]overlay=W-w-10:H-h-10:enable='between(t,1,4)'" logo.mp4
bmpeg -i one.mp4 -i two.mp4 -filter_complex "[0:v][1:v]xfade=transition=fade:duration=1:offset=4[v];[0:a][1:a]acrossfade=d=1[a]" -map "[v]" -map "[a]" faded.mp4
bmpeg -i one.mp4 -i music.wav -filter_complex "[0:v]hflip[v];[0:a][1:a]amix=inputs=2:duration=first[a]" -map "[v]" -map "[a]" scored.mp4
bmpeg -i silent.mp4 -f lavfi -i anullsrc=r=48000:cl=stereo -shortest -c:v copy -c:a aac quiet.mp4
bmpeg -f lavfi -i testsrc2=s=640x360:d=5 -f lavfi -i sine=440:r=48000:d=5 -c:a aac test.mp4
bmpeg -f lavfi -i 'aevalsrc=0.5*sin(2*PI*440*t):s=48000:d=1' tone.wav
bmpeg -f lavfi -i 'anoisesrc=color=white:seed=42:amplitude=0.2:d=1' noise.wav
```

A list of files joins them without a graph. With `-c copy` nothing is encoded again:

```sh
printf "file 'one.mp4'\nfile 'two.mp4'\n" > list.txt
bmpeg -f concat -safe 0 -i list.txt -c copy joined.mp4
printf "file first.png\nduration 2\nfile last.png\nduration 2\nfile last.png\n" > slides.txt
bmpeg -f concat -i slides.txt -r 25 -c:v libx264 slideshow.mp4
bmpeg -i 'concat:first.ts|second.ts' -c copy joined.ts
bmpeg -stream_loop 2 -i loop.mp4 -c copy three-times.mp4
bmpeg -i film.mp4 -stream_loop -1 -i music.mp3 -map 0:v -map 1:a -c:v copy -shortest scored.mp4
```

Names in the list are relative to the list. Without `-safe 0` they may hold only letters, digits, `_`, `-`, `.` and `/`. The files need the same picture size, codec and codec settings. `duration` sets how long a file lasts. For MP4 and MOV, put `inpoint 1.5` and `outpoint 4` after a file name to choose a time range. A copy can start at an earlier keyframe. For a slideshow, use PNG or JPEG files of the same size and pixel format, specify a duration after each picture, and repeat the last file to hold it for its full duration. URLs are refused. bmpeg writes the joined tracks to a temporary file next to the output and removes it afterwards. Sound that is not copied is decoded file by file, so nothing is heard where two files meet. `-stream_loop -1` needs `-t` or `-shortest`.

To extract the second audio track without decoding, use `bmpeg -i in.mkv -vn -map 0:a:1 -c:a copy out.ac3` for AC-3. Copy AAC from an audio-only transport stream to M4A or AAC the same way.

Copy the video and convert the audio with `bmpeg -i in.mkv -c:v copy -c:a aac out.mp4`. To extract sound from a transport stream, use `bmpeg -i in.ts -vn out.wav`. Matroska output uses AAC by default. Choose `-c:a libvorbis` for Vorbis. The audio track limit is 256 MiB.

Cut a film or a recording into numbered pieces:

```sh
bmpeg -i film.mp4 -c copy -map 0 -f segment -segment_time 10 -reset_timestamps 1 part%03d.mp4
bmpeg -i talk.mp3 -c copy -f segment -segment_time 60 -segment_list parts.csv talk%03d.mp3
```

Use `-segment_wrap 5` to reuse five filenames and `-segment_list_size 5` to keep only the last five entries in the final list. Zero disables either limit. The prefix in `-segment_list_entry_prefix clips/` changes the listed names only. Existing files still require `-y` on the first pass.

A piece starts at the first key picture at or after each multiple of `-segment_time`, or at the times in `-segment_times 5,12.5`. To split by video frame number, use `-segment_frames 60,120` instead. Each cut waits for a keyframe at or after the requested frame. Without `-c copy` the film is encoded once into a temporary file next to the output and then cut.

A graph can also make only sound, for a sound file or a film file without pictures:

```sh
bmpeg -i one.wav -i two.wav -filter_complex "[0:a][1:a]concat=n=2:v=0:a=1[a]" -map "[a]" joined.mp3
bmpeg -i talk.mp4 -i music.wav -filter_complex "[1:a]volume=0.2[m];[0:a][m]amix=inputs=2[a]" -map "[a]" talk.m4a
```

Every branch can use the filters of `-vf` and `-af`. Graphs add `split`, `overlay`, `hstack`, `vstack`, `xstack`, `blend`, `concat`, `xfade`, `acrossfade` and `amix`. The sources `color`, `nullsrc`, `smptebars`, `testsrc` and `testsrc2` can start a branch, or be an input as in `-f lavfi -i testsrc2=s=640x360:d=2`. The sound sources `sine`, `anullsrc`, `aevalsrc` and `anoisesrc` work in the same two places. With `aevalsrc`, use `c=5.1` and separate expressions with `|` in FL, FR, FC, LFE, BL, BR order. If you supply fewer than six expressions, the last feeds every remaining speaker. Use `c` for `aevalsrc` and `cl` for `anullsrc` to set a speaker mask such as `3` (stereo) or `0x3f` (5.1). Use the `c` suffix for channel counts, such as `cl=2c` for stereo. `anullsrc` accepts 1 to 65535 samples per frame with `n` or `nb_samples`. Omit the duration or use `d=-1us` for an unlimited source and set a job limit. bmpeg refuses zero-duration silence. For repeatable mono noise, give `anoisesrc` an explicit seed from 0 to 4294967295. White noise is the default. For other noise colors, use `color=pink`, `color=brown`, `color=blue` or `color=violet`. The default rate is 48000 Hz and the amplitude ranges from 0 to 1. bmpeg writes their sound to a temporary WAV file next to the output and removes it afterwards. A source without `d` needs `-t`, `-to` or `-shortest`. `xfade` knows every transition of FFmpeg, and `custom` with `expr`. `nullsink` and `anullsink` end a branch that no output needs. Joined clips need the same picture size, sample rate and channel count. Use `-ss`, `-t` and `-to` before each input, or after the inputs to cut the result. An output `-ss` between two pictures starts at the exact time, where FFmpeg rounds to the frame grid. Pictures need even sizes of at least 16. Pictures held in memory are limited to 1 GiB.

To convert to limited range, use `-vf scale=out_range=tv -pix_fmt yuv420p`. The scaler reads the input range from stream metadata and preceding filters. Use `in_range=pc` to override missing or incorrect metadata for full-range samples.

### Encode and remux

By default, MP4 output uses native H.264 at a constant quantizer of 23. Choose a quantizer with `-qp`, a quality target with `-crf` or an average bitrate with `-b:v`. `-preset` takes x264's names. Slower presets add B-frames, CABAC and a wider search. Lower values retain more detail. Use `-qp 0` for lossless coding or `-c copy` to keep the compressed packets. Every regular MP4 and M4A has its index at the front. The CLI accepts `-movflags +faststart`.

```sh
bmpeg -i out/source.mp4 -b:v 600k -g 48 -c:a aac -b:a 96k out/small.mp4
bmpeg -i out/source.mp4 -qp 18 out/detail.mp4
bmpeg -i out/source.mp4 -crf 21 -preset medium out/quality.mp4
bmpeg -i out/source.mp4 -crf 23 -maxrate 800k -bufsize 1600k out/stream.mp4
bmpeg -i out/source.mp4 -b:v 500k -pass 1 -passlogfile out/log out/first.mp4
bmpeg -i out/source.mp4 -b:v 500k -pass 2 -passlogfile out/log out/second.mp4
bmpeg -i out/source.mp4 -qp 0 out/lossless.mp4
bmpeg -i out/source.mp4 -c copy out/remux.mp4
bmpeg -i out/source.mp4 -an -c:v copy out/video.mp4
bmpeg -i out/source.mp4 -c:v copy out/video.h264
```

The encoded film keeps the matrix, primaries, transfer and range of its input. FFV1, MPEG-4, MPEG-2 and ProRes get limited range unless `-color_range pc` asks for full range. Put colour options after `-i`.

```sh
bmpeg -i out/source.mp4 -c:v libx264 -crf 20 -color_range pc out/full.mp4
bmpeg -i out/source.mp4 -c:v libx264 -crf 20 -colorspace smpte170m out/named.mp4
```

`-colorspace` names the matrix of the samples and does not convert them to another one.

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

A sound file can also be cut without encoding it again. The output must be of the same kind as the input:

```sh
bmpeg -ss 30 -t 10 -i song.mp3 -c copy part.mp3
```

Use M4A to preserve encoder delay and trailing padding. PCM conversion requires continuous AAC timestamps. Raw ADTS AAC has no equivalent trim metadata, so decoding an ADTS export can produce extra samples. WAV holds 16, 24 or 32-bit integers or 32-bit float, FLAC holds 16 or 24 bits. Pick the WAV format with `-c:a pcm_s24le` and similar names; `pcm_u8`, `pcm_alaw`, `pcm_mulaw` and `pcm_f64le` work as well. Raw samples are read with `-f s16le -ar 16000 -ac 1 -i speech.raw` and written with `-f s16le speech.raw`, or to `-` for standard output. You can convert between them in either direction. WAV and FLAC inputs are encoded to AAC-LC when the destination calls for AAC. Use `-c:a aac` or `-b:a` to re-encode an existing AAC track. The default target is 64 kb/s per channel or less at low sample rates. The encoder accepts one to eight channels at all 13 standard AAC rates. It targets an average bitrate across the whole input. Short clips can overshoot, and silence can use much less. The CLI reports the accepted range if a target is out of bounds.

### Stream video

```sh
ffmpeg -v error -i out/source.mp4 -f yuv4mpegpipe - | bmpeg -i - -b:v 600k -f mp4 - > out/pipe.mp4
bmpeg -i out/source.mp4 -c copy out/transport.ts
bmpeg -i out/source.mp4 -g 24 -hls_time 1 -b:v 600k -c:a aac -b:a 96k out/show.m3u8
bmpeg -i out/source.mp4 -movflags +empty_moov out/fragmented.mp4
bmpeg -i out/source.mp4 -c copy -f dash out/show.mpd
bmpeg -re -i out/source.mp4 -c copy -f mpegts udp://127.0.0.1:5000
bmpeg -re -i out/source.mp4 -c copy -f flv rtmp://127.0.0.1:1935/app/key
bmpeg -i rtmp://127.0.0.1:1935/app/key -t 5 -c copy received.mp4
```

Y4M files and stdin (`-` or `pipe:0`) are read one frame at a time. Send Annex B H.264, MPEG-TS or fragmented MP4 to stdout with `-f h264`, `-f mpegts` or `-f mp4` and `-` or `pipe:1`. The first frame can leave before the next one arrives. Fragmented MP4 uses one fragment per packet. Use `-c copy` to preserve H.264 packets, including B-frames, when converting a regular MP4 to fragmented MP4. ADTS audio can also go to stdout with `-f adts` after encoding finishes.

Raw Annex B video is read from `.h264`, `.264`, `.avc`, `.h26l`, `.hevc` and `.h265` files, or from any file or pipe with `-f h264` or `-f hevc` before `-i`. The frame rate comes from the stream. `-framerate 30` before `-i` sets it when the stream names none (25 otherwise), and `-r 30` before `-i` always sets it. The input has to start with an IDR picture and its parameter sets, and stay below 256 MiB.

Programs that draw or read pictures themselves can use raw pixels. Name the format, size and rate before `-i`, because the data has no header:

```sh
bmpeg -f rawvideo -pix_fmt bgr24 -s 640x480 -r 30 -i pipe:0 out.mp4
bmpeg -i talk.mp4 -f rawvideo -pix_fmt rgb24 -s 640x360 pipe:1
bmpeg -framerate 25 -f image2pipe -c:v png -i pipe:0 slides.mp4
bmpeg -i talk.mp4 -r 1 -f image2pipe -c:v mjpeg pipe:1
bmpeg -f image2pipe -c:v bmp -framerate 10 -i pipe:0 -c:v ppm -f image2pipe pipe:1
bmpeg -f image2pipe -c:v pbm -i pipe:0 -pix_fmt gray -f rawvideo pipe:1
```

For binary PBM (P4) input, use `-c:v pbm` or let bmpeg detect the format. Each row starts on a byte boundary. The default raw output is 8-bit gray. PBM output and text PBM (P1) input are unavailable in picture pipes.

For concatenated PAM images, use `-f image2pipe -c:v pam` before `-i` or before the output name. Direct PAM copies preserve alpha and 16-bit samples. Keep the same dimensions, channel count and bit depth throughout. Each header can be up to 64 KiB and a complete picture up to 256 MiB.

For a stream of 16-bit PNG, PPM or PAM pictures, use `-pix_fmt` to choose the output byte order and channel order. Use RGB48 or BGR48 for three channels. For PNG or PAM with a fourth alpha channel, use RGBA64 or BGRA64. For 16-bit grayscale PNG, use gray16le or gray16be without alpha and ya16le or ya16be with alpha. Keep the source channel count and omit filters, scaling, time cuts and frame rate changes. Use `-frames:v` to limit the picture count.

```sh
bmpeg -f image2pipe -c:v pam -i pipe:0 -frames:v 2 -pix_fmt bgra64le -f rawvideo out.raw
```

For one-bit raw input, use `monow` if a zero bit means white or `monob` if it means black. Each row starts at the most significant bit of a new byte. Unfiltered raw copies keep padding bits. For 8-bit output, use `-pix_fmt` with `gray`, `rgb24`, `bgr24`, `rgba` or `bgra`. Expansion ignores row padding and sets alpha to fully opaque. For a stream of pictures at the original rate, use `-c:v pgm -f image2pipe` for grayscale or `-c:v ppm -f image2pipe` for RGB.

Use `-pixel_format argb` or `-pixel_format abgr` before `-i` for alpha-first raw input. You can convert directly between these two formats and `rgba`, `bgra`, `rgb24` or `bgr24` with `-pix_fmt` and `-f rawvideo`. When both sides have alpha, bmpeg preserves it, including the colors of fully transparent pixels. Adding alpha to a three-channel input makes every pixel opaque. Alpha-first formats require an unfiltered raw input and output.

For packed RGB with a spare byte, select `rgb0`, `bgr0`, `0rgb` or `0bgr`. Copies keep the spare byte. When converting to a layout with alpha, bmpeg makes these pixels opaque.

For plain 8-bit grayscale, use `-pixel_format gray` before the raw input. Unfiltered `rgb24`, `bgr24`, `rgba` and `bgra` output at the original rate repeats each gray value across the color channels. Alpha is fully opaque.

For 8-bit grayscale with alpha, use `-pixel_format ya8` before the raw input. Each pixel stores a gray byte followed by an alpha byte. Rawvideo output preserves both bytes by default. Use `-pix_fmt gray` to drop alpha. To expand gray into all three color channels, choose `rgba` or `bgra` to retain alpha, or `rgb24` or `bgr24` to discard it. To write these samples as PAM images, use `-c:v pam -f image2pipe`. An 8-bit grayscale-alpha PAM stream also accepts `-pix_fmt ya8` for raw output.

For 16-bit grayscale, use `gray16le` or `gray16be` to copy raw samples or change their byte order. For a 16-bit grayscale PGM or PAM stream, put `-pix_fmt gray16le` or `-pix_fmt gray16be` after the input. For grayscale with alpha, use `ya16le` or `ya16be` with rawvideo or 16-bit grayscale-alpha PAM input. Both samples are preserved even at zero alpha. Use rawvideo output without filters or resizing.

To write 16-bit raw frames as a stream of pictures, use `-c:v png -f image2pipe` or `-c:v pam -f image2pipe`. Both preserve the original channels, including alpha. For grayscale without alpha you can also use `-c:v pgm`, and for RGB without alpha you can use `-c:v ppm`. These writers store each sample in big-endian order.

For 16 bits per channel, choose `rgb48le`, `rgb48be`, `bgr48le` or `bgr48be`. Each pixel occupies six bytes. For eight-byte pixels with a 16-bit alpha channel, use `rgba64le`, `rgba64be`, `bgra64le` or `bgra64be`. You can swap red and blue, change byte order or do both in one pass. The conversion preserves alpha and the color of transparent pixels. Keep the dimensions, channel count, bit depth and frame rate unchanged and omit filters.

```sh
bmpeg -f rawvideo -pixel_format rgb48le -video_size 1920x1080 -i camera.raw -pix_fmt bgr48be -f rawvideo out.raw
```

The other 8-bit formats are rgb24, bgr24, rgba, bgra, gray, yuv420p, yuv422p, yuv444p, nv12 and nv21. You can also copy packed camera frames in `yuyv422`, `yvyu422` and `uyvy422`, swap their byte order or convert to and from planar `yuv422p`. An odd-width packed row still uses four bytes for its last pair. Files named `.yuv` and `.rgb` are written the same way. Memory does not grow with the length of the video.

You can copy 10-bit raw frames or convert between planar `yuv420p10le` and interleaved `p010le` without losing samples. Both layouts convert to and from 8-bit `yuv420p`. You can also convert directly between `p010le` and `nv12`. These conversions keep the original dimensions and accept files or pipes. You can encode unfiltered packed 4:2:2 or 10-bit camera input to 8-bit H.264 in MP4 when both dimensions are even. Filters require 8-bit input.

```sh
bmpeg -f rawvideo -pix_fmt p010le -s 1920x1080 -i camera.yuv -pix_fmt yuv420p10le -f rawvideo planar.yuv
bmpeg -f rawvideo -pix_fmt yuyv422 -s 640x360 -framerate 30 -i pipe:0 -c:v libx264 -pix_fmt yuv420p capture.mp4
```

HLS writes an EVENT playlist and numbered MPEG-TS segments in the same directory. Use `-hls_segment_type fmp4` for fragmented MP4 segments, `-hls_playlist_type vod` for a finished playlist, or `-hls_list_size N` to keep only the last segments in it. Serve those files with a separate HTTP server. Segments start at IDR pictures, so use a regular keyframe interval close to `-hls_time` (1–60 seconds, default 2). An unexpectedly long keyframe gap can exceed the published target duration and stop the stream. Each segment is limited to 64 MiB, with up to 100,000 segments. MPEG-TS and HLS stop with the video. Fragmented MP4 keeps the full audio track. They can leave partial output if a later frame fails.

`-var_stream_map` writes several HLS playlists from one input, with `%v` in the output name, and `-master_pl_name` adds the master playlist. `agroup:NAME` makes a group of separate sound. `-hls_key_info_file` encrypts MPEG-TS segments with AES-128. The rate of a variant in the master playlist includes the sound of its group.

DASH output is a static manifest that appears when everything is written, with fragmented MP4 segments for each stream. `udp://`, `rtp://` and `tcp://` addresses carry MPEG-TS, and a TCP input may also be Matroska or MP4. A UDP or RTP input ends after five seconds of silence. These MPEG-TS outputs are made in full before the first byte is sent.

On x86-64 and arm64 Linux with the system `libsrt-gnutls.so.1.5`, bmpeg sends and receives unencrypted MPEG-TS over SRT. In caller mode it connects to a listener to send or receive. In listener mode it accepts one caller to send or receive a stream. Start the listener first. Use a numeric IPv4 or bracketed IPv6 address, or `localhost`. Passphrases and rendezvous mode are unsupported.

```sh
bmpeg -re -i out/source.mp4 -c copy -f mpegts 'srt://127.0.0.1:9000?mode=caller&pkt_size=1316'
bmpeg -i 'srt://127.0.0.1:9001?mode=caller&timeout=3000000' -c copy out/received.ts
bmpeg -i 'srt://127.0.0.1:9002?mode=listener&listen_timeout=5000000' -c copy out/capture.ts
bmpeg -re -i out/source.mp4 -c copy -f mpegts 'srt://127.0.0.1:9003?mode=listener&listen_timeout=5000000'
```

Input is recorded to a temporary file of up to 16 GiB before conversion. By default, recording ends when the peer closes or after five seconds of silence following the first message. Output is prepared in full before sending. Use `pkt_size` or `payload_size` for output in multiples of 188 bytes up to 1316.

Callers use `connect_timeout` in milliseconds. Listeners use `listen_timeout` in microseconds to limit the wait for a caller. The read or write timeout (`timeout` or `rw_timeout`) is in microseconds. Each timeout has a 10-second maximum. Sending to a peer with latency above two seconds is refused.

RTMP sends packets as they are read or encoded. Use `-re` for real-time pacing. Packet copy supports H.264 and HEVC. Live H.264 encoding needs an indexed H.264 MP4 source. RTMP input records a temporary FLV before conversion, up to 16 GiB. Set `-t` for a live source. Put `-listen 1` before the input or output URL to accept a connection. RTMPS is unavailable.

An RTSP camera can advertise up to 16 payload types for each track in its session description. Bloodmpeg uses the first supported type in the advertised order. The camera must send that payload throughout the recording. Bloodmpeg can reassemble an AAC-hbr frame split across several RTP packets.

Use `-rtsp_transport udp+tcp` or `-rtsp_transport tcp+udp` before `-i` to try UDP first. To try TCP first, use `-rtsp_flags prefer_tcp` alone or with either combination. For UDP, bmpeg always filters RTP and RTCP by the camera address and negotiated source ports. You can specify this with `-rtsp_flags filter_src` or combine the flags as `-rtsp_flags prefer_tcp+filter_src`. If the camera returns 461 (Unsupported Transport) on the first SETUP, Bloodmpeg tries the other allowed transport once. A single explicit `-rtsp_transport tcp` or `-rtsp_transport udp` limits the session to that transport. Other errors stop the recording.

RTSP control URLs must use the original camera host and port. Hostname case can differ, and omitting the port means 554. Paths and queries keep their original spelling.

Use `-user_agent "Camera Monitor/2.0"` before `-i` to identify the client to the RTSP server. The default is `bmpeg`. The value must contain a non-space character and fit in 1024 printable ASCII bytes. The same value is sent during setup, playback, keepalive and teardown.

To request just the picture or sound, put `-allowed_media_types video` or `-allowed_media_types audio` before `-i`. Bloodmpeg skips RTSP SETUP for the other track. The default requests both, as do `audio+video` and `video+audio`.

For a camera that sends H.264 or HEVC with AAC over RTSP, use `bmpeg -rtsp_transport tcp -i rtsp://127.0.0.1:8554/movie -t 5 -c copy out.mp4`. The input is recorded to a temporary file before conversion. Use a local output file. TCP is the default. For unicast UDP use `-rtsp_transport udp` before `-i`. The camera must send each track from the same host as the control connection, using consecutive RTP and RTCP ports. For UDP, bmpeg can put packets back in order and ignore identical duplicates. Use `-reorder_queue_size N` before `-i` to set the UDP window in packets. Values 0 and 1 disable reordering. Values 2 through 32 include the next expected packet. The default (`-1`) allows 32 packets. Each track can hold up to 512 KiB in total. Use `-max_delay` before `-i` to set the UDP gap timeout in microseconds. The default (`-1`) is 200000 microseconds. Values from 1 to 200000 set a custom timeout. Zero disables reordering. Recording stops on an expired gap or a conflicting duplicate. Login and publishing are unavailable.

### Use the Mac's video hardware

```sh
bmpeg -hwaccel videotoolbox -i out/source.mp4 -vf hflip \
  -c:v h264_videotoolbox -b:v 1.5M -g 48 -c:a copy out/hardware.mp4
```

The two switches work independently. `-hwaccel videotoolbox` requests hardware H.264 decoding from MP4. `-c:v h264_videotoolbox` requests hardware H.264 encoding with a default target of 4 Mb/s. Both fail if the requested hardware is unavailable. Filters and audio still run on the CPU.

### Keep every Nth frame

```sh
bmpeg -i clip.y4m -vf framestep=3 sampled.y4m
bmpeg -i clip.mp4 -filter_complex "[0:v]framestep=step=3[v]" -map "[v]" -an -c:v ffv1 sampled.mkv
```

`framestep=3` keeps frames 0, 3, 6 and so on. A 30 fps input becomes 10 fps. The filter keeps the original timestamps and counts from the first frame it receives, so a preceding `trim` changes where the count starts. The default step is 1. Use a positive integer. Timeline expressions with `enable` are unsupported.

### Other video workflows

```sh
bmpeg -i out/source.mp4 -c:v ffv1 out/archive.mkv
bmpeg -i out/archive.mkv -vf crop=256:144:20:10,vflip out/crop.mp4
bmpeg -i out/archive.mkv -vf gray -c:v ffv1 out/gray.mkv
```

Y4M input accepts progressive 8-bit 4:2:0 with untagged frames. Matroska output is H.264 unless `-c:v` names another encoder, as in FFmpeg. `-c:v ffv1` writes lossless FFV1 v3 video. Use unlaced video SimpleBlocks, millisecond timestamps and a default frame duration.

Chain up to 16 filters in order. Options use FFmpeg syntax: positional or `name=value`, quotes and backslash escapes, and expressions such as `iw/2`. Unknown options are refused by name. Filters: `hflip`, `vflip`, `gray` (neutral chroma), `negate`, `crop`, `scale` (FFmpeg's `-1`/`-2`, `force_original_aspect_ratio`, and `flags=` neighbor, bilinear, bicubic (default) or lanczos), `pad`, `transpose`, `drawbox`, `format=yuv420p|gray`, `setsar`/`setdar` (only values that change nothing), `eq` (contrast, brightness, saturation, gamma), `boxblur`, `gblur`, `unsharp`, `hue`, `lut`, `lutyuv`, `lutrgb`, `geq`, `colorkey`, `chromakey`, `noise`, `lenscorrection`, `perspective`, `deshake`, `tblend`, `showinfo`, `fps`, `setpts`, `trim`, `fade` (to black, or in alpha), `reverse`, `loop`, `tpad`, `select`, `framestep`, `tile`, `zoompan`, `rotate`, `curves`, `colorchannelmixer`, `vignette`, `hqdn3d`, `yadif`, `bwdif`, `interlace`, `tinterlace`, `setfield`, `fieldorder`, `framerate`, `minterpolate`, `thumbnail`, `cropdetect` (`mode=black`), `blackdetect`, `blackframe`, `freezedetect`, `mpdecimate`, `decimate`, `drawtext`, `subtitles` and `ass`. `-r` sets the output frame rate. Output sizes must be even and at least 16. `eq`, `boxblur`, `crop`, `pad`, `drawbox`, `transpose` and `scale` with `flags=neighbor` match FFmpeg exactly on yuv420p; the other scale kernels stay within 6 levels.

Draw text or burn in a subtitle file with `-vf`:

```sh
bmpeg -i out/source.mp4 -vf "drawtext=fontfile=DejaVuSans.ttf:text=Hello:x=20:y=20:fontsize=32:fontcolor=white" out/text.mp4
bmpeg -i out/source.mp4 -vf "subtitles=captions.srt:fontsdir=fonts" out/captions.mp4
```

Text needs a TrueType font. Fonts with CFF outlines are refused. Glyphs are drawn without hinting, ligatures or right-to-left layout. ASS clips, blur, rotation, karaoke and vector drawings work. The `Effect` field and nested `\t` tags do not.

## Compatibility and limits

- **Native H.264 input** supports one `avc1` track in MP4, MOV, MKV or MPEG-TS. Use square pixels, no rotation, 8-bit or 10-bit, progressive or interlaced, even dimensions from 16 to 4096. The decoder handles Baseline, Main and High, CABAC and CAVLC, I/P/B pictures, up to 16 references, several slices per picture, weighted prediction, custom scaling matrices and 8×8 transforms. It crops before filtering. It also handles long-term references, all adaptive reference marking, picture order count types 0 to 2, frame number gaps and lossless 4:2:0. It decodes on several threads. Interlaced streams can hold field pairs, single fields and frames that mix both. 10-bit, 4:2:2 and 4:4:4 pictures are exact in Y4M output, and other outputs convert them to 8-bit 4:2:0.
- **Native H.264 output** is Constrained Baseline with one reference and one slice per picture by default. Presets add CABAC, B-frames, the 8x8 transform, up to 4 references and, in large pictures, several slices that are coded in parallel. The quantized encoder inserts an IDR every 120 pictures by default. Set `-g` from 1 to 255 to change it. HLS chooses an interval based on the segment target. The lossless encoder uses exact prediction and falls back to raw macroblocks when needed, with an IDR every 60 pictures. Bitrate targets are approximate. `-maxrate` with `-bufsize` keeps the stream inside a decoder buffer, and `-pass` plans the bits of the whole video from a first pass. Both need CABAC. Large or noisy streams may exceed hardware decoder limits. Raw Annex B output contains video only and carries no container timestamps.
- **AAC-LC decoding** accepts mono to 7.1 except seven channels, one 1024-sample frame per packet and standard sample rates from 7350 to 96000 Hz. The decoder handles long and short windows, mid/side and intensity stereo, noise substitution and temporal noise shaping. HE-AAC v1 and v2 are decoded from ADTS, M4A and MP4, but not from MKV. AAC stream copy can carry more channels, subject to container limits.
- **Timing** uses rounded millisecond presentation times internally. The MP4 writer restores constant frame intervals when they fit that grid. For variable rates, the last picture uses the duration from the longest run of equal decode intervals. MP4 stream copy rebuilds decode timestamps. Complex edits, delayed audio and extra tracks can be rejected or lost.
- **Resource limits** apply to buffered inputs (including audio-only extraction), buffered encoded packets and decoded WAV output at 256 MiB each. Buffered MP4 and MKV output allows up to 100,000 pictures. Indexed MP4 and MKV copies have separate limits above. The display reorder queue holds at most 16 pictures or 256 MiB. The AAC input limit is 500,000 packets. Peak memory can exceed these individual limits. Use lowercase file extensions.

This prototype is for trusted clips. Blood is pre-alpha. Only the documented subset of FFmpeg options is supported.
