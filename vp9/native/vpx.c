// The part of vp9 that has to be C: it finds an installed libvpx when a stream is opened, and moves
// pictures and packets in and out. File formats, limits and stream checks are in src/vp9.blood.
//
// Nothing here links to libvpx. Without its headers at build time, or without the library at run
// time, opening gives a handle that has already failed. bmpeg_vpx_error tells why, and such a handle
// only needs bmpeg_vpx_close.

#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#if (defined(__APPLE__) || defined(__linux__)) && defined(__has_include)
#if __has_include(<vpx/vp8cx.h>) && __has_include(<vpx/vp8dx.h>)
#include <vpx/vp8cx.h>
#include <vpx/vp8dx.h>
#include <vpx/vpx_decoder.h>
#define HAVE_VPX 1
#elif __has_include("/opt/homebrew/opt/libvpx/include/vpx/vp8cx.h")
#include "/opt/homebrew/opt/libvpx/include/vpx/vp8cx.h"
#include "/opt/homebrew/opt/libvpx/include/vpx/vp8dx.h"
#include "/opt/homebrew/opt/libvpx/include/vpx/vpx_decoder.h"
#define HAVE_VPX 1
#elif __has_include("/usr/local/opt/libvpx/include/vpx/vp8cx.h")
#include "/usr/local/opt/libvpx/include/vpx/vp8cx.h"
#include "/usr/local/opt/libvpx/include/vpx/vp8dx.h"
#include "/usr/local/opt/libvpx/include/vpx/vpx_decoder.h"
#define HAVE_VPX 1
#endif
#endif

#ifdef HAVE_VPX

#include <dlfcn.h>
#include <unistd.h>

// Absolute paths only, so neither the working directory nor the environment picks the library.
static const char *const LIBRARIES[] = {
#if defined(__APPLE__)
    "/opt/homebrew/opt/libvpx/lib/libvpx.dylib",
    "/usr/local/opt/libvpx/lib/libvpx.dylib",
#else
#if defined(__x86_64__)
#define MULTIARCH "/usr/lib/x86_64-linux-gnu/"
#elif defined(__aarch64__)
#define MULTIARCH "/usr/lib/aarch64-linux-gnu/"
#endif
#ifdef MULTIARCH
    MULTIARCH "libvpx.so", MULTIARCH "libvpx.so.12", MULTIARCH "libvpx.so.11", MULTIARCH "libvpx.so.9",
    MULTIARCH "libvpx.so.7",
#endif
    "/usr/lib64/libvpx.so", "/usr/lib64/libvpx.so.12", "/usr/lib64/libvpx.so.11", "/usr/lib64/libvpx.so.9",
    "/usr/lib/libvpx.so", "/usr/lib/libvpx.so.12", "/usr/lib/libvpx.so.11", "/usr/lib/libvpx.so.9",
#endif
};

typedef struct {
    __typeof__(vpx_codec_vp9_dx) *dx;
    __typeof__(vpx_codec_vp9_cx) *cx;
    __typeof__(vpx_codec_dec_init_ver) *dec_init;
    __typeof__(vpx_codec_decode) *decode;
    __typeof__(vpx_codec_get_frame) *get_frame;
    __typeof__(vpx_codec_enc_config_default) *enc_default;
    __typeof__(vpx_codec_enc_init_ver) *enc_init;
    __typeof__(vpx_codec_encode) *encode;
    __typeof__(vpx_codec_get_cx_data) *get_packet;
    __typeof__(vpx_codec_control_) *control;
    __typeof__(vpx_img_wrap) *wrap;
    __typeof__(vpx_codec_destroy) *destroy;
    __typeof__(vpx_codec_err_to_string) *explain;
} Api;

typedef struct {
    Api api;
    vpx_codec_ctx_t ctx;
    int live;
    unsigned width, height;
    // The picture or packet that bmpeg_vpx_copy reads. libvpx owns it until the next call.
    const vpx_image_t *image;
    const vpx_codec_cx_pkt_t *packet;
    vpx_codec_iter_t iter;
    char error[256];
} Codec;

// vpx_codec_enc_config_default has no version check, so a library newer than the headers could
// write a longer structure. The init call that follows does check.
typedef union {
    vpx_codec_enc_cfg_t cfg;
    char room[sizeof(vpx_codec_enc_cfg_t) + 8192];
} Config;

typedef struct {
    uint64_t width, height, num, den, kbps, gop;
    uint32_t full;
} Settings;

static int32_t failed(Codec *c, const char *what, vpx_codec_err_t code) {
    if (code && c->api.explain) snprintf(c->error, sizeof c->error, "%s (%s)", what, c->api.explain(code));
    else snprintf(c->error, sizeof c->error, "%s", what);
    c->image = NULL;
    c->packet = NULL;
    if (c->live) c->api.destroy(&c->ctx);
    c->live = 0;
    return -1;
}

static int load(Api *a, const char *path) {
    // The library stays loaded for the life of the process.
    void *lib = dlopen(path, RTLD_NOW | RTLD_LOCAL);
    if (!lib) return 0;
#define FIND(field, name) (*(void **)&a->field = dlsym(lib, name))
    int ok = FIND(dx, "vpx_codec_vp9_dx") && FIND(cx, "vpx_codec_vp9_cx") &&
             FIND(dec_init, "vpx_codec_dec_init_ver") && FIND(decode, "vpx_codec_decode") &&
             FIND(get_frame, "vpx_codec_get_frame") && FIND(enc_default, "vpx_codec_enc_config_default") &&
             FIND(enc_init, "vpx_codec_enc_init_ver") && FIND(encode, "vpx_codec_encode") &&
             FIND(get_packet, "vpx_codec_get_cx_data") && FIND(control, "vpx_codec_control_") &&
             FIND(wrap, "vpx_img_wrap") && FIND(destroy, "vpx_codec_destroy") &&
             FIND(explain, "vpx_codec_err_to_string");
#undef FIND
    if (!ok) dlclose(lib);
    return ok;
}

static unsigned threads(void) {
    long n = sysconf(_SC_NPROCESSORS_ONLN);
    return n < 1 ? 1 : n > 8 ? 8 : (unsigned)n;
}

static vpx_codec_err_t start_decoder(Codec *c) {
    vpx_codec_dec_cfg_t cfg = {.threads = threads()};
    return c->api.dec_init(&c->ctx, c->api.dx(), &cfg, 0, VPX_DECODER_ABI_VERSION);
}

static vpx_codec_err_t start_encoder(Codec *c, const Settings *s) {
    Config room;
    memset(&room, 0, sizeof room);
    vpx_codec_enc_cfg_t *cfg = &room.cfg;
    vpx_codec_err_t code = c->api.enc_default(c->api.cx(), cfg, 0);
    if (code) return code;
    cfg->g_w = (unsigned)s->width;
    cfg->g_h = (unsigned)s->height;
    cfg->g_timebase.num = (int)s->den;
    cfg->g_timebase.den = (int)s->num;
    cfg->g_threads = threads();
    cfg->g_pass = VPX_RC_ONE_PASS;
    cfg->rc_end_usage = VPX_VBR;
    cfg->rc_target_bitrate = (unsigned)s->kbps;
    cfg->rc_dropframe_thresh = 0;
    cfg->rc_resize_allowed = 0;
    cfg->kf_mode = VPX_KF_AUTO;
    cfg->kf_min_dist = 0;
    cfg->kf_max_dist = (unsigned)s->gop;
    return c->api.enc_init(&c->ctx, c->api.cx(), cfg, 0, VPX_ENCODER_ABI_VERSION);
}

static int32_t tune(Codec *c, const Settings *s) {
    // A tile column is at least 256 samples wide. libvpx lowers a count that is too high.
    int columns = s->width >= 2048 ? 3 : s->width >= 1024 ? 2 : s->width >= 512 ? 1 : 0;
    vpx_codec_err_t code = c->api.control(&c->ctx, VP8E_SET_CPUUSED, 4);
    if (!code) code = c->api.control(&c->ctx, VP9E_SET_TILE_COLUMNS, columns);
    if (!code) code = c->api.control(&c->ctx, VP9E_SET_ROW_MT, 1u);
    if (!code) code = c->api.control(&c->ctx, VP9E_SET_COLOR_RANGE, s->full ? 1 : 0);
    return code ? failed(c, "libvpx refused the VP9 encoder settings", code) : 0;
}

// Opens a decoder if `s` is NULL.
static uint64_t start(const Settings *s) {
    Codec *c = calloc(1, sizeof *c);
    if (!c) return 0;
    int mismatch = 0;
    for (size_t i = 0; i < sizeof LIBRARIES / sizeof *LIBRARIES; i++) {
        if (!load(&c->api, LIBRARIES[i])) continue;
        vpx_codec_err_t code = s ? start_encoder(c, s) : start_decoder(c);
        if (!code) {
            c->live = 1;
            if (s) {
                c->width = (unsigned)s->width;
                c->height = (unsigned)s->height;
                (void)tune(c, s);
            }
            return (uint64_t)(uintptr_t)c;
        }
        if (code != VPX_CODEC_ABI_MISMATCH) {
            failed(c, s ? "libvpx could not start the VP9 encoder" : "libvpx could not start the VP9 decoder", code);
            return (uint64_t)(uintptr_t)c;
        }
        mismatch = 1;
        memset(&c->ctx, 0, sizeof c->ctx);
    }
    failed(c, mismatch ? "the installed libvpx does not match the version this program was built for"
                       : "VP9 needs libvpx, which is not installed", 0);
    return (uint64_t)(uintptr_t)c;
}

uint64_t bmpeg_vpx_open_decoder(void) { return start(NULL); }

uint64_t bmpeg_vpx_open_encoder(uint64_t width, uint64_t height, uint64_t num, uint64_t den, uint64_t kbps,
                                uint64_t gop, uint32_t full) {
    Settings s = {width, height, num, den, kbps, gop, full};
    return start(&s);
}

// Decodes one packet. `info` receives the number of pictures, 0 or 1, then width, height and whether
// samples use the full range.
int32_t bmpeg_vpx_decode(uint64_t handle, const uint8_t *data, size_t n, uint64_t *info, size_t info_len) {
    Codec *c = (Codec *)(uintptr_t)handle;
    if (!c->live) return -1;
    c->image = NULL;
    if (info_len < 4 || !n || n > UINT32_MAX) return failed(c, "bad VP9 packet size", 0);
    vpx_codec_err_t code = c->api.decode(&c->ctx, data, (unsigned)n, NULL, 0);
    if (code) return failed(c, "libvpx could not decode a VP9 frame", code);
    vpx_codec_iter_t iter = NULL;
    const vpx_image_t *image = c->api.get_frame(&c->ctx, &iter);
    info[0] = 0;
    if (!image) return 0;
    if (image->fmt != VPX_IMG_FMT_I420 || image->bit_depth != 8)
        return failed(c, "only 8-bit 4:2:0 VP9 is supported", 0);
    c->image = image;
    info[0] = 1;
    info[1] = image->d_w;
    info[2] = image->d_h;
    info[3] = image->range == VPX_CR_FULL_RANGE;
    return 0;
}

// Encodes packed I420 samples as picture `index`. No samples means the end of the video, and has to
// be repeated until it gives no more packets.
int32_t bmpeg_vpx_encode(uint64_t handle, const uint8_t *samples, size_t n, uint64_t index) {
    Codec *c = (Codec *)(uintptr_t)handle;
    if (!c->live) return -1;
    c->packet = NULL;
    c->iter = NULL;
    vpx_image_t image;
    if (n) {
        if (n != (size_t)c->width * c->height * 3 / 2) return failed(c, "bad picture size", 0);
        // The encoder only reads the samples, and copies them before it returns.
        if (!c->api.wrap(&image, VPX_IMG_FMT_I420, c->width, c->height, 1, (unsigned char *)(uintptr_t)samples))
            return failed(c, "libvpx refused a picture", 0);
    }
    vpx_codec_err_t code = c->api.encode(&c->ctx, n ? &image : NULL, (vpx_codec_pts_t)index, 1, 0, VPX_DL_GOOD_QUALITY);
    return code ? failed(c, "libvpx could not encode a picture", code) : 0;
}

// Moves to the next packet of the last encode call. `info` receives its size and picture index.
// Gives 1 for a packet, 0 at the end.
int32_t bmpeg_vpx_next(uint64_t handle, uint64_t *info, size_t info_len) {
    Codec *c = (Codec *)(uintptr_t)handle;
    if (!c->live) return -1;
    if (info_len < 2) return failed(c, "bad packet request", 0);
    c->packet = NULL;
    const vpx_codec_cx_pkt_t *p;
    while ((p = c->api.get_packet(&c->ctx, &c->iter))) {
        if (p->kind != VPX_CODEC_CX_FRAME_PKT) continue;
        if (!p->data.frame.sz || p->data.frame.pts < 0) return failed(c, "libvpx gave an unusable packet", 0);
        c->packet = p;
        info[0] = p->data.frame.sz;
        info[1] = (uint64_t)p->data.frame.pts;
        return 1;
    }
    return 0;
}

// Copies the current packet, or the current picture as packed I420. `out` must have its exact size.
int32_t bmpeg_vpx_copy(uint64_t handle, uint8_t *out, size_t cap) {
    Codec *c = (Codec *)(uintptr_t)handle;
    if (!c->live) return -1;
    if (c->packet) {
        if (cap != c->packet->data.frame.sz) return failed(c, "bad packet buffer", 0);
        memcpy(out, c->packet->data.frame.buf, cap);
        return 0;
    }
    if (!c->image) return failed(c, "there is no picture to copy", 0);
    size_t w = c->image->d_w, h = c->image->d_h, cw = (w + 1) / 2, ch = (h + 1) / 2;
    if (cap != w * h + cw * ch * 2) return failed(c, "bad picture buffer", 0);
    for (int plane = 0; plane < 3; plane++) {
        size_t row = plane ? cw : w, rows = plane ? ch : h;
        const uint8_t *from = c->image->planes[plane];
        for (size_t y = 0; y < rows; y++, out += row, from += c->image->stride[plane]) memcpy(out, from, row);
    }
    return 0;
}

static const char *reason(uint64_t handle) { return ((Codec *)(uintptr_t)handle)->error; }

void bmpeg_vpx_close(uint64_t handle) {
    Codec *c = (Codec *)(uintptr_t)handle;
    if (!c) return;
    if (c->live) c->api.destroy(&c->ctx);
    free(c);
}

#else

uint64_t bmpeg_vpx_open_decoder(void) { return 1; }

uint64_t bmpeg_vpx_open_encoder(uint64_t width, uint64_t height, uint64_t num, uint64_t den, uint64_t kbps,
                                uint64_t gop, uint32_t full) {
    (void)width, (void)height, (void)num, (void)den, (void)kbps, (void)gop, (void)full;
    return 1;
}

int32_t bmpeg_vpx_decode(uint64_t handle, const uint8_t *data, size_t n, uint64_t *info, size_t info_len) {
    (void)handle, (void)data, (void)n, (void)info, (void)info_len;
    return -1;
}

int32_t bmpeg_vpx_encode(uint64_t handle, const uint8_t *samples, size_t n, uint64_t index) {
    (void)handle, (void)samples, (void)n, (void)index;
    return -1;
}

int32_t bmpeg_vpx_next(uint64_t handle, uint64_t *info, size_t info_len) {
    (void)handle, (void)info, (void)info_len;
    return -1;
}

int32_t bmpeg_vpx_copy(uint64_t handle, uint8_t *out, size_t cap) {
    (void)handle, (void)out, (void)cap;
    return -1;
}

static const char *reason(uint64_t handle) {
    (void)handle;
    return "this program was built without VP9, because the libvpx headers were not installed";
}

void bmpeg_vpx_close(uint64_t handle) { (void)handle; }

#endif

// Copies what fits of the error text into `out` and returns its full length, 0 if nothing failed.
uint64_t bmpeg_vpx_error(uint64_t handle, uint8_t *out, size_t cap) {
    const char *text = reason(handle);
    size_t n = strlen(text), m = n < cap ? n : cap;
    if (m) memcpy(out, text, m);
    return n;
}
