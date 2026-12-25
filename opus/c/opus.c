// Finds libopus at run time, so building and starting need neither its headers nor the library. It only
// encodes: Blood decodes, holds all of the Ogg logic and checks sizes. This file only makes the calls.
#include <stddef.h>
#include <stdint.h>

// Result codes shared with src/opus.blood.
enum {
    OPUS_LOADED = 0,
    OPUS_MISSING = 1,
    OPUS_SYMBOLS = 2,
    OPUS_REFUSED = 3,
    OPUS_NO_MEMORY = 4,
};

#if defined(__APPLE__) || defined(__linux__)

#include <dlfcn.h>
#include <stdlib.h>

// From the public libopus API.
enum {
    APPLICATION_AUDIO = 2049,
    SET_BITRATE = 4002,
    SET_VBR_CONSTRAINT = 4020,
    GET_LOOKAHEAD = 4027,
};

typedef void *(*EncoderCreate)(int32_t rate, int channels, int application, int *error);
typedef int32_t (*Encode)(void *codec, const int16_t *pcm, int samples, unsigned char *out, int32_t size);
typedef int (*Control)(void *codec, int request, ...);
typedef void (*Destroy)(void *codec);

typedef struct {
    void *library;
    void *codec;
    int channels;
    Encode encode;
    Destroy destroy;
} Session;

void bmpeg_opus_close(uint64_t raw) {
    Session *s = (Session *)(uintptr_t)raw;
    if (!s) return;
    if (s->codec) s->destroy(s->codec);
    if (s->library) dlclose(s->library);
    free(s);
}

static uint32_t give_up(Session *s, uint32_t code) {
    bmpeg_opus_close((uint64_t)(uintptr_t)s);
    return code;
}

// `path` ends in a zero byte.
uint32_t bmpeg_opus_open(const uint8_t *path, size_t path_size, uint32_t channels, int32_t bitrate,
                         uint64_t *raw, int32_t *lookahead, int32_t *status) {
    *raw = 0;
    *lookahead = 0;
    *status = 0;
    if (path_size < 2 || path[0] != '/' || path[path_size - 1] != 0) return OPUS_MISSING;
    Session *s = calloc(1, sizeof *s);
    if (!s) return OPUS_NO_MEMORY;
    s->channels = (int)channels;
    s->library = dlopen((const char *)path, RTLD_NOW | RTLD_LOCAL);
    if (!s->library) return give_up(s, OPUS_MISSING);

    int error = 0;
    EncoderCreate create = (EncoderCreate)dlsym(s->library, "opus_encoder_create");
    Control control = (Control)dlsym(s->library, "opus_encoder_ctl");
    s->encode = (Encode)dlsym(s->library, "opus_encode");
    s->destroy = (Destroy)dlsym(s->library, "opus_encoder_destroy");
    if (!create || !control || !s->encode || !s->destroy) return give_up(s, OPUS_SYMBOLS);
    s->codec = create(48000, s->channels, APPLICATION_AUDIO, &error);
    if (s->codec && !error) error = control(s->codec, SET_BITRATE, bitrate);
    // The limit on bitrate swings is for live streams. A file can spend bits where they help.
    if (s->codec && !error) error = control(s->codec, SET_VBR_CONSTRAINT, 0);
    if (s->codec && !error) error = control(s->codec, GET_LOOKAHEAD, lookahead);
    if (!s->codec || error) {
        *status = error;
        return give_up(s, OPUS_REFUSED);
    }
    *raw = (uint64_t)(uintptr_t)s;
    return OPUS_LOADED;
}

// Returns what libopus does: a size, or a negative error. -1 is its "bad argument".
int32_t bmpeg_opus_encode(uint64_t raw, const int16_t *pcm, size_t pcm_size, uint8_t *out, size_t out_size) {
    Session *s = (Session *)(uintptr_t)raw;
    if (!s || pcm_size > 11520 || out_size > INT32_MAX) return -1;
    return s->encode(s->codec, pcm, (int)pcm_size / s->channels, out, (int32_t)out_size);
}

#else

uint32_t bmpeg_opus_open(const uint8_t *path, size_t path_size, uint32_t channels, int32_t bitrate,
                         uint64_t *raw, int32_t *lookahead, int32_t *status) {
    (void)path; (void)path_size; (void)channels; (void)bitrate;
    *raw = 0;
    *lookahead = 0;
    *status = 0;
    return OPUS_MISSING;
}

int32_t bmpeg_opus_encode(uint64_t raw, const int16_t *pcm, size_t pcm_size, uint8_t *out, size_t out_size) {
    (void)raw; (void)pcm; (void)pcm_size; (void)out; (void)out_size;
    return -1;
}

void bmpeg_opus_close(uint64_t raw) { (void)raw; }

#endif
