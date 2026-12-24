// The part of av1enc that has to be C: it finds an installed SVT-AV1 when an encoder is opened, and
// moves pictures in and packets out. File formats and limits are in src/av1enc.blood.
//
// Nothing here links to SVT-AV1. Without its headers at build time, or without the library at run
// time, opening gives a handle that has already failed. bmpeg_svtav1_error tells why, and such a
// handle only needs bmpeg_svtav1_close.

#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#if (defined(__APPLE__) || defined(__linux__)) && defined(__has_include)
#if __has_include(<svt-av1/EbSvtAv1Enc.h>)
#include <svt-av1/EbSvtAv1Enc.h>
#elif __has_include("/opt/homebrew/opt/svt-av1/include/svt-av1/EbSvtAv1Enc.h")
#include "/opt/homebrew/opt/svt-av1/include/svt-av1/EbSvtAv1Enc.h"
#elif __has_include("/usr/local/opt/svt-av1/include/svt-av1/EbSvtAv1Enc.h")
#include "/usr/local/opt/svt-av1/include/svt-av1/EbSvtAv1Enc.h"
#endif
// Version 3 changed svt_av1_enc_init_handle and the threading field, so older headers do not fit.
#if defined(SVT_AV1_VERSION_MAJOR) && SVT_AV1_VERSION_MAJOR >= 3
#define HAVE_SVT 1
#endif
#endif

#ifdef HAVE_SVT

#include <dlfcn.h>
#include <unistd.h>

#define TEXT_(x) #x
#define TEXT(x) TEXT_(x)
#define MAJOR TEXT(SVT_AV1_VERSION_MAJOR)

// Absolute paths only, so neither the working directory nor the environment picks the library. The
// file name carries the major version. The plain names only tell a wrong version from none.
static const char *const LIBRARIES[] = {
#if defined(__APPLE__)
    "/opt/homebrew/opt/svt-av1/lib/libSvtAv1Enc." MAJOR ".dylib",
    "/usr/local/opt/svt-av1/lib/libSvtAv1Enc." MAJOR ".dylib",
    "/opt/homebrew/opt/svt-av1/lib/libSvtAv1Enc.dylib",
    "/usr/local/opt/svt-av1/lib/libSvtAv1Enc.dylib",
#else
#if defined(__x86_64__)
    "/usr/lib/x86_64-linux-gnu/libSvtAv1Enc.so." MAJOR,
    "/usr/lib/x86_64-linux-gnu/libSvtAv1Enc.so",
#elif defined(__aarch64__)
    "/usr/lib/aarch64-linux-gnu/libSvtAv1Enc.so." MAJOR,
    "/usr/lib/aarch64-linux-gnu/libSvtAv1Enc.so",
#endif
    "/usr/lib64/libSvtAv1Enc.so." MAJOR, "/usr/lib/libSvtAv1Enc.so." MAJOR,
    "/usr/local/lib/libSvtAv1Enc.so." MAJOR,
    "/usr/lib64/libSvtAv1Enc.so", "/usr/lib/libSvtAv1Enc.so", "/usr/local/lib/libSvtAv1Enc.so",
#endif
};

typedef struct {
    __typeof__(svt_av1_get_version) *version;
    __typeof__(svt_av1_enc_init_handle) *create;
    __typeof__(svt_av1_enc_set_parameter) *configure;
    __typeof__(svt_av1_enc_init) *init;
    __typeof__(svt_av1_enc_send_picture) *send;
    __typeof__(svt_av1_enc_get_packet) *get_packet;
    __typeof__(svt_av1_enc_release_out_buffer) *release;
    __typeof__(svt_av1_enc_deinit) *deinit;
    __typeof__(svt_av1_enc_deinit_handle) *destroy;
} Api;

typedef struct {
    Api api;
    EbComponentType *encoder;
    uint32_t width, height;
    // The packet that bmpeg_svtav1_copy reads. It goes back to the library before the next one.
    EbBufferHeaderType *packet;
    int flushing, finished;
    char error[256];
} Codec;

// svt_av1_enc_init_handle fills in the defaults. The structure is meant to keep its size within a
// major version, and the extra room keeps a library that breaks this from writing past it.
typedef union {
    EbSvtAv1EncConfiguration cfg;
    char room[sizeof(EbSvtAv1EncConfiguration) + 8192];
} Config;

static void stop(Codec *c) {
    if (c->packet) c->api.release(&c->packet);
    c->packet = NULL;
    if (c->encoder) {
        c->api.deinit(c->encoder);
        c->api.destroy(c->encoder);
    }
    c->encoder = NULL;
}

static int32_t failed(Codec *c, const char *what, EbErrorType code) {
    if (code == EB_ErrorNone) snprintf(c->error, sizeof c->error, "%s", what);
    else if (code == EB_ErrorInsufficientResources) snprintf(c->error, sizeof c->error, "%s (out of memory)", what);
    else snprintf(c->error, sizeof c->error, "%s (error 0x%08x)", what, (unsigned)code);
    stop(c);
    return -1;
}

// The library writes its settings and progress to standard error unless a callback takes them.
static void quiet(void *context, int level, const char *tag, const char *format, va_list args) {
    (void)context, (void)level, (void)tag, (void)format, (void)args;
}

// Gives 1 for a usable library, 0 for none, -1 for one of another major version.
static int load(Api *a, const char *path) {
    // The library stays loaded for the life of the process.
    void *lib = dlopen(path, RTLD_NOW | RTLD_LOCAL);
    if (!lib) return 0;
#define FIND(field, name) (*(void **)&a->field = dlsym(lib, name))
    int ok = 0;
    if (FIND(version, "svt_av1_get_version")) {
        const char *text = a->version();
        if (text && *text == 'v') text++;
        ok = text && strtol(text, NULL, 10) == SVT_AV1_VERSION_MAJOR;
    }
    ok = ok && FIND(create, "svt_av1_enc_init_handle") && FIND(configure, "svt_av1_enc_set_parameter") &&
         FIND(init, "svt_av1_enc_init") && FIND(send, "svt_av1_enc_send_picture") &&
         FIND(get_packet, "svt_av1_enc_get_packet") && FIND(release, "svt_av1_enc_release_out_buffer") &&
         FIND(deinit, "svt_av1_enc_deinit") && FIND(destroy, "svt_av1_enc_deinit_handle");
#undef FIND
    if (!ok) {
        dlclose(lib);
        return -1;
    }
    // Version 3 lacks this and goes on writing to standard error, unless SVT_LOG is set to 1.
    void (*set_log)(void (*)(void *, int, const char *, const char *, va_list), void *);
    *(void **)&set_log = dlsym(lib, "svt_av1_set_log_callback");
    if (set_log) set_log(quiet, NULL);
    return 1;
}

// More parallelism takes more memory, so large machines do not get the library's own choice.
static uint32_t parallelism(void) {
    long n = sysconf(_SC_NPROCESSORS_ONLN);
    return n < 1 ? 1 : n > 4 ? 4 : (uint32_t)n;
}

uint64_t bmpeg_svtav1_open(uint64_t width, uint64_t height, uint64_t num, uint64_t den, uint64_t bitrate,
                           uint64_t gop, uint32_t full) {
    Codec *c = calloc(1, sizeof *c);
    if (!c) return 0;
    int found = 0;
    for (size_t i = 0; i < sizeof LIBRARIES / sizeof *LIBRARIES && found != 1; i++) {
        int got = load(&c->api, LIBRARIES[i]);
        if (got) found = got;
    }
    if (found != 1) {
        failed(c, found ? "the installed SVT-AV1 does not match the version this program was built for"
                        : "AV1 encoding needs SVT-AV1, which is not installed", EB_ErrorNone);
        return (uint64_t)(uintptr_t)c;
    }
    Config room;
    memset(&room, 0, sizeof room);
    EbSvtAv1EncConfiguration *cfg = &room.cfg;
    EbErrorType code = c->api.create(&c->encoder, cfg);
    if (code != EB_ErrorNone || !c->encoder) {
        // The library has already freed what it made.
        c->encoder = NULL;
        failed(c, "SVT-AV1 could not start", code);
        return (uint64_t)(uintptr_t)c;
    }
    c->width = cfg->source_width = (uint32_t)width;
    c->height = cfg->source_height = (uint32_t)height;
    cfg->frame_rate_numerator = (uint32_t)num;
    cfg->frame_rate_denominator = (uint32_t)den;
    cfg->encoder_bit_depth = 8;
    cfg->encoder_color_format = EB_YUV420;
    cfg->profile = MAIN_PROFILE;
    cfg->color_range = full ? EB_CR_FULL_RANGE : EB_CR_STUDIO_RANGE;
    cfg->enc_mode = 8;
    cfg->rate_control_mode = SVT_AV1_RC_MODE_VBR;
    cfg->target_bit_rate = (uint32_t)bitrate;
    // Counts the pictures between two keyframes. Closed groups make every one a place to seek to.
    cfg->intra_period_length = (int32_t)gop - 1;
    cfg->intra_refresh_type = SVT_AV1_KF_REFRESH;
    cfg->level_of_parallelism = parallelism();
    code = c->api.configure(c->encoder, cfg);
    if (code != EB_ErrorNone) failed(c, "SVT-AV1 refused the encoder settings", code);
    else if ((code = c->api.init(c->encoder)) != EB_ErrorNone) failed(c, "SVT-AV1 could not start", code);
    return (uint64_t)(uintptr_t)c;
}

// Encodes packed I420 samples as picture `index`.
int32_t bmpeg_svtav1_encode(uint64_t handle, const uint8_t *samples, size_t n, uint64_t index) {
    Codec *c = (Codec *)(uintptr_t)handle;
    if (!c->encoder) return -1;
    size_t luma = (size_t)c->width * c->height;
    if (c->flushing || n != luma * 3 / 2) return failed(c, "bad picture", EB_ErrorNone);
    // The encoder only reads the samples, and copies them before it returns.
    uint8_t *from = (uint8_t *)(uintptr_t)samples;
    EbSvtIOFormat picture = {
        .luma = from, .cb = from + luma, .cr = from + luma + luma / 4,
        .y_stride = c->width, .cb_stride = c->width / 2, .cr_stride = c->width / 2,
    };
    EbBufferHeaderType input = {
        .size = sizeof input, .p_buffer = (uint8_t *)&picture, .n_filled_len = (uint32_t)n,
        .n_alloc_len = (uint32_t)n, .pts = (int64_t)index, .pic_type = EB_AV1_INVALID_PICTURE,
    };
    EbErrorType code = c->api.send(c->encoder, &input);
    return code == EB_ErrorNone ? 0 : failed(c, "SVT-AV1 could not encode a picture", code);
}

// Ends the video. After this, bmpeg_svtav1_next waits for the packets that are left.
int32_t bmpeg_svtav1_finish(uint64_t handle) {
    Codec *c = (Codec *)(uintptr_t)handle;
    if (!c->encoder) return -1;
    if (c->flushing) return 0;
    EbBufferHeaderType input = {
        .size = sizeof input, .flags = EB_BUFFERFLAG_EOS, .pic_type = EB_AV1_INVALID_PICTURE,
    };
    EbErrorType code = c->api.send(c->encoder, &input);
    if (code != EB_ErrorNone) return failed(c, "SVT-AV1 could not finish the video", code);
    c->flushing = 1;
    return 0;
}

// Moves to the next packet. `info` receives its size and picture index. Gives 1 for a packet, and 0
// if there is none yet or, after bmpeg_svtav1_finish, at the end.
int32_t bmpeg_svtav1_next(uint64_t handle, uint64_t *info, size_t info_len) {
    Codec *c = (Codec *)(uintptr_t)handle;
    if (!c->encoder) return -1;
    if (info_len < 2) return failed(c, "bad packet request", EB_ErrorNone);
    if (c->packet) c->api.release(&c->packet);
    c->packet = NULL;
    // Asking again after the last packet could wait forever.
    if (c->finished) return 0;
    EbBufferHeaderType *p = NULL;
    EbErrorType code = c->api.get_packet(c->encoder, &p, c->flushing ? 1 : 0);
    if (code == EB_NoErrorEmptyQueue) return 0;
    c->packet = p;
    if (code != EB_ErrorNone) return failed(c, "SVT-AV1 could not encode the video", code);
    if (!p) return failed(c, "SVT-AV1 gave an unusable packet", EB_ErrorNone);
    if (p->flags & EB_BUFFERFLAG_EOS) c->finished = 1;
    // The end can come as a packet of its own, without data.
    if (c->finished && !p->n_filled_len) return 0;
    if (!p->n_filled_len || !p->p_buffer || p->pts < 0)
        return failed(c, "SVT-AV1 gave an unusable packet", EB_ErrorNone);
    info[0] = p->n_filled_len;
    info[1] = (uint64_t)p->pts;
    return 1;
}

// Copies the current packet. `out` must have its exact size.
int32_t bmpeg_svtav1_copy(uint64_t handle, uint8_t *out, size_t cap) {
    Codec *c = (Codec *)(uintptr_t)handle;
    if (!c->encoder) return -1;
    if (!c->packet || cap != c->packet->n_filled_len) return failed(c, "bad packet buffer", EB_ErrorNone);
    memcpy(out, c->packet->p_buffer, cap);
    return 0;
}

static const char *reason(uint64_t handle) { return ((Codec *)(uintptr_t)handle)->error; }

void bmpeg_svtav1_close(uint64_t handle) {
    Codec *c = (Codec *)(uintptr_t)handle;
    if (!c) return;
    stop(c);
    free(c);
}

#else

uint64_t bmpeg_svtav1_open(uint64_t width, uint64_t height, uint64_t num, uint64_t den, uint64_t bitrate,
                           uint64_t gop, uint32_t full) {
    (void)width, (void)height, (void)num, (void)den, (void)bitrate, (void)gop, (void)full;
    return 1;
}

int32_t bmpeg_svtav1_encode(uint64_t handle, const uint8_t *samples, size_t n, uint64_t index) {
    (void)handle, (void)samples, (void)n, (void)index;
    return -1;
}

int32_t bmpeg_svtav1_finish(uint64_t handle) {
    (void)handle;
    return -1;
}

int32_t bmpeg_svtav1_next(uint64_t handle, uint64_t *info, size_t info_len) {
    (void)handle, (void)info, (void)info_len;
    return -1;
}

int32_t bmpeg_svtav1_copy(uint64_t handle, uint8_t *out, size_t cap) {
    (void)handle, (void)out, (void)cap;
    return -1;
}

static const char *reason(uint64_t handle) {
    (void)handle;
    return "this program was built without AV1 encoding, because the SVT-AV1 headers (version 3 or later) "
           "were not installed";
}

void bmpeg_svtav1_close(uint64_t handle) { (void)handle; }

#endif

// Copies what fits of the error text into `out` and returns its full length, 0 if nothing failed.
uint64_t bmpeg_svtav1_error(uint64_t handle, uint8_t *out, size_t cap) {
    const char *text = reason(handle);
    size_t n = strlen(text), m = n < cap ? n : cap;
    if (m) memcpy(out, text, m);
    return n;
}
