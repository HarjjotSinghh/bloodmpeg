// The LAME half of the mp3 package. The library is optional: it is opened on first use from fixed
// system directories, never through a search path or the environment. Blood decodes MP3 and parses
// the files; this file only passes buffers to LAME.
#include <stdint.h>
#include <stddef.h>
#include <string.h>

// Result codes shared with src/mp3.blood. Byte counts use the other values.
enum { MP3_OK = 0, MP3_MISSING = 1, MP3_REFUSED = 2 };

#if defined(__APPLE__) || defined(__linux__)

#include <dlfcn.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdio.h>

#if defined(__APPLE__)
#define LAME_FILE "libmp3lame.0.dylib"
static const char *const DIRS[] = { "/opt/homebrew/lib", "/usr/local/lib", "/opt/local/lib" };
#else
#define LAME_FILE "libmp3lame.so.0"
static const char *const DIRS[] = {
#if defined(__x86_64__)
    "/usr/lib/x86_64-linux-gnu", "/lib/x86_64-linux-gnu",
#elif defined(__aarch64__)
    "/usr/lib/aarch64-linux-gnu", "/lib/aarch64-linux-gnu",
#endif
    "/usr/lib64", "/usr/lib", "/usr/local/lib"
};
#endif

typedef struct { const char *name; void **slot; } Symbol;

static int load(const char *file, const Symbol *symbols, size_t count) {
    for (size_t d = 0; d < sizeof DIRS / sizeof *DIRS; d++) {
        char path[128];
        snprintf(path, sizeof path, "%s/%s", DIRS[d], file);
        void *library = dlopen(path, RTLD_NOW | RTLD_LOCAL);
        if (!library) continue;
        size_t found = 0;
        while (found < count && (*symbols[found].slot = dlsym(library, symbols[found].name))) found++;
        // Kept open for the life of the process.
        if (found == count) return 1;
        dlclose(library);
    }
    return 0;
}

typedef void (*Report)(const char *, va_list);

static struct {
    void *(*init)(void);
    int (*close)(void *);
    int (*in_samplerate)(void *, int);
    int (*out_samplerate)(void *, int);
    int (*num_channels)(void *, int);
    int (*mode)(void *, int);
    int (*vbr)(void *, int);
    int (*vbr_q)(void *, int);
    int (*brate)(void *, int);
    int (*quality)(void *, int);
    int (*vbr_tag)(void *, int);
    void (*id3_automatic)(void *, int);
    int (*errorf)(void *, Report);
    int (*debugf)(void *, Report);
    int (*msgf)(void *, Report);
    int (*init_params)(void *);
    int (*encode)(void *, const short *, const short *, int, unsigned char *, int);
    int (*encode_interleaved)(void *, short *, int, unsigned char *, int);
    int (*flush)(void *, unsigned char *, int);
    int (*delay)(const void *);
} lame;
static int lame_ready;
static pthread_once_t lame_once = PTHREAD_ONCE_INIT;

static void lame_load(void) {
    const Symbol symbols[] = {
        { "lame_init", (void **)&lame.init },
        { "lame_close", (void **)&lame.close },
        { "lame_set_in_samplerate", (void **)&lame.in_samplerate },
        { "lame_set_out_samplerate", (void **)&lame.out_samplerate },
        { "lame_set_num_channels", (void **)&lame.num_channels },
        { "lame_set_mode", (void **)&lame.mode },
        { "lame_set_VBR", (void **)&lame.vbr },
        { "lame_set_VBR_q", (void **)&lame.vbr_q },
        { "lame_set_brate", (void **)&lame.brate },
        { "lame_set_quality", (void **)&lame.quality },
        { "lame_set_bWriteVbrTag", (void **)&lame.vbr_tag },
        { "lame_set_write_id3tag_automatic", (void **)&lame.id3_automatic },
        { "lame_set_errorf", (void **)&lame.errorf },
        { "lame_set_debugf", (void **)&lame.debugf },
        { "lame_set_msgf", (void **)&lame.msgf },
        { "lame_init_params", (void **)&lame.init_params },
        { "lame_encode_buffer", (void **)&lame.encode },
        { "lame_encode_buffer_interleaved", (void **)&lame.encode_interleaved },
        { "lame_encode_flush", (void **)&lame.flush },
        { "lame_get_encoder_delay", (void **)&lame.delay },
    };
    lame_ready = load(LAME_FILE, symbols, sizeof symbols / sizeof *symbols);
}

static void lame_silent(const char *format, va_list arguments) {
    (void)format;
    (void)arguments;
}

int32_t bmpeg_mp3_encoder_open(uint32_t rate, uint32_t channels, uint32_t kbps, uint32_t quality, uint64_t *handle) {
    *handle = 0;
    pthread_once(&lame_once, lame_load);
    if (!lame_ready) return MP3_MISSING;
    void *encoder = lame.init();
    if (!encoder) return MP3_REFUSED;
    lame.errorf(encoder, lame_silent);
    lame.debugf(encoder, lame_silent);
    lame.msgf(encoder, lame_silent);
    lame.id3_automatic(encoder, 0);
    // Blood writes the info frame, since LAME leaves it out at low bitrates.
    // Mode 4 is LAME vbr_mtrh. Zero quality here selects CBR, 1..10 select V0..V9.
    if (lame.in_samplerate(encoder, (int)rate) != 0 || lame.out_samplerate(encoder, (int)rate) != 0
        || lame.num_channels(encoder, (int)channels) != 0
        || lame.mode(encoder, channels == 1 ? 3 : 1) != 0
        || lame.vbr(encoder, quality ? 4 : 0) != 0
        || (quality ? lame.vbr_q(encoder, (int)quality - 1) : lame.brate(encoder, (int)kbps)) != 0
        || lame.quality(encoder, 3) != 0 || lame.vbr_tag(encoder, 0) != 0
        || lame.init_params(encoder) < 0) {
        lame.close(encoder);
        return MP3_REFUSED;
    }
    *handle = (uint64_t)(uintptr_t)encoder;
    return MP3_OK;
}

// Encodes at most 1152 samples per channel. Returns the bytes written, or a negative error.
int32_t bmpeg_mp3_encoder_write(uint64_t handle, const uint8_t *pcm, size_t size, uint32_t channels,
                                uint8_t *out, size_t out_size) {
    short samples[1152 * 2];
    if (channels < 1 || channels > 2 || size > 1152 * 2 * (size_t)channels || out_size > INT32_MAX) return -1;
    memcpy(samples, pcm, size);
    int count = (int)(size / 2 / channels);
    void *encoder = (void *)(uintptr_t)handle;
    return channels == 1 ? lame.encode(encoder, samples, samples, count, out, (int)out_size)
                         : lame.encode_interleaved(encoder, samples, count, out, (int)out_size);
}

int32_t bmpeg_mp3_encoder_flush(uint64_t handle, uint8_t *out, size_t out_size) {
    if (out_size > INT32_MAX) return -1;
    return lame.flush((void *)(uintptr_t)handle, out, (int)out_size);
}

// Samples of silence that LAME put in front.
int32_t bmpeg_mp3_encoder_delay(uint64_t handle) {
    return lame.delay((void *)(uintptr_t)handle);
}

void bmpeg_mp3_encoder_close(uint64_t handle) {
    if (handle) lame.close((void *)(uintptr_t)handle);
}

#else

int32_t bmpeg_mp3_encoder_open(uint32_t rate, uint32_t channels, uint32_t kbps, uint32_t quality, uint64_t *handle) {
    (void)rate; (void)channels; (void)kbps; (void)quality;
    *handle = 0;
    return MP3_MISSING;
}
int32_t bmpeg_mp3_encoder_write(uint64_t handle, const uint8_t *pcm, size_t size, uint32_t channels,
                                uint8_t *out, size_t out_size) {
    (void)handle; (void)pcm; (void)size; (void)channels; (void)out; (void)out_size;
    return -1;
}
int32_t bmpeg_mp3_encoder_flush(uint64_t handle, uint8_t *out, size_t out_size) {
    (void)handle; (void)out; (void)out_size;
    return -1;
}
int32_t bmpeg_mp3_encoder_delay(uint64_t handle) {
    (void)handle;
    return -1;
}
void bmpeg_mp3_encoder_close(uint64_t handle) { (void)handle; }

#endif
