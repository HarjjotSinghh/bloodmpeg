// The libdav1d half of the av1 package. The library is loaded at run time from a
// fixed absolute path, so nothing links to it. Without its headers at build time,
// every call reports that AV1 is unavailable. Containers and limits live in Blood.
#include <stddef.h>
#include <stdint.h>

// Result codes shared with src/av1.blood.
enum {
    AV1_OK = 0,
    AV1_AGAIN = 1,
    AV1_NOT_BUILT = 2,
    AV1_NO_LIBRARY = 3,
    AV1_WRONG_LIBRARY = 4,
    AV1_MEMORY = 5,
    AV1_OPEN = 6,
    AV1_DECODE = 7,
    AV1_PICTURE = 8,
};

// Order of the values that bmpeg_av1_next writes.
enum { INFO_WIDTH, INFO_HEIGHT, INFO_LAYOUT, INFO_BITS, INFO_FULL_RANGE, INFO_SITING, INFO_COUNT };

// Define BMPEG_NO_DAV1D to leave AV1 out even when the headers are there.
#if !defined(BMPEG_NO_DAV1D) && (defined(__APPLE__) || defined(__linux__)) && defined(__has_include)
#if __has_include(<dav1d/dav1d.h>)
#include <dav1d/dav1d.h>
#define BMPEG_HAVE_DAV1D 1
#elif __has_include("/opt/homebrew/include/dav1d/dav1d.h")
#include "/opt/homebrew/include/dav1d/dav1d.h"
#define BMPEG_HAVE_DAV1D 1
#elif __has_include("/usr/local/include/dav1d/dav1d.h")
#include "/usr/local/include/dav1d/dav1d.h"
#define BMPEG_HAVE_DAV1D 1
#endif
#endif

// Struct layouts are only known to match for the major version used here.
#if defined(BMPEG_HAVE_DAV1D) && defined(DAV1D_API_VERSION_MAJOR)
#if DAV1D_API_VERSION_MAJOR == 7
#define BMPEG_USE_DAV1D 1
#endif
#endif

#if defined(BMPEG_USE_DAV1D)

#include <dlfcn.h>
#include <stdlib.h>
#include <string.h>

static const char *const av1_paths[] = {
#if defined(__APPLE__)
    "/opt/homebrew/lib/libdav1d.7.dylib",
    "/usr/local/lib/libdav1d.7.dylib",
#else
    "/usr/lib/x86_64-linux-gnu/libdav1d.so.7",
    "/usr/lib/aarch64-linux-gnu/libdav1d.so.7",
    "/usr/lib64/libdav1d.so.7",
    "/usr/lib/libdav1d.so.7",
    "/usr/local/lib/libdav1d.so.7",
#endif
};

typedef struct {
    Dav1dContext *context;
    Dav1dPicture picture;
    int held;
    __typeof__(&dav1d_version_api) version_api;
    __typeof__(&dav1d_default_settings) default_settings;
    __typeof__(&dav1d_open) open;
    __typeof__(&dav1d_send_data) send_data;
    __typeof__(&dav1d_get_picture) get_picture;
    __typeof__(&dav1d_close) close;
    __typeof__(&dav1d_picture_unref) picture_unref;
    __typeof__(&dav1d_data_create) data_create;
    __typeof__(&dav1d_data_unref) data_unref;
} Av1State;

// The library stays loaded for the life of the process, as its threads may outlast a session.
static uint32_t av1_load(Av1State *s) {
    void *library = NULL;
    for (size_t i = 0; !library && i < sizeof av1_paths / sizeof *av1_paths; i++) {
        library = dlopen(av1_paths[i], RTLD_NOW | RTLD_LOCAL);
    }
    if (!library) return AV1_NO_LIBRARY;
#define AV1_SYMBOL(field) \
    do { \
        void *address = dlsym(library, "dav1d_" #field); \
        if (!address) return AV1_WRONG_LIBRARY; \
        memcpy(&s->field, &address, sizeof address); \
    } while (0)
    AV1_SYMBOL(version_api);
    AV1_SYMBOL(default_settings);
    AV1_SYMBOL(open);
    AV1_SYMBOL(send_data);
    AV1_SYMBOL(get_picture);
    AV1_SYMBOL(close);
    AV1_SYMBOL(picture_unref);
    AV1_SYMBOL(data_create);
    AV1_SYMBOL(data_unref);
#undef AV1_SYMBOL
    return DAV1D_API_MAJOR(s->version_api()) == DAV1D_API_VERSION_MAJOR ? AV1_OK : AV1_WRONG_LIBRARY;
}

static void av1_drop(Av1State *s) {
    if (s->held) s->picture_unref(&s->picture);
    s->held = 0;
}

uint32_t bmpeg_av1_open(uint32_t max_pixels, uint64_t *handle, int32_t *status) {
    *handle = 0;
    *status = 0;
    Av1State *s = calloc(1, sizeof *s);
    if (!s) return AV1_MEMORY;
    uint32_t result = av1_load(s);
    if (result == AV1_OK) {
        Dav1dSettings settings;
        s->default_settings(&settings);
        settings.max_frame_delay = 1;
        settings.all_layers = 0;
        settings.frame_size_limit = max_pixels;
        settings.logger.callback = NULL;
        *status = s->open(&s->context, &settings);
        if (*status < 0) result = AV1_OPEN;
    }
    if (result != AV1_OK) {
        free(s);
        return result;
    }
    *handle = (uint64_t)(uintptr_t)s;
    return AV1_OK;
}

// AV1_AGAIN means that pictures have to be taken before the same packet is sent again.
uint32_t bmpeg_av1_send(uint64_t handle, const uint8_t *packet, size_t size, int32_t *status) {
    Av1State *s = (Av1State *)(uintptr_t)handle;
    *status = 0;
    if (!s || size == 0) return AV1_DECODE;
    Dav1dData data = { 0 };
    uint8_t *copy = s->data_create(&data, size);
    if (!copy) return AV1_MEMORY;
    memcpy(copy, packet, size);
    *status = s->send_data(s->context, &data);
    if (*status == 0) return AV1_OK;
    s->data_unref(&data);
    return *status == DAV1D_ERR(EAGAIN) ? AV1_AGAIN : AV1_DECODE;
}

// AV1_AGAIN means that no picture is ready. A picture is held until the next call.
uint32_t bmpeg_av1_next(uint64_t handle, uint64_t *info, size_t count, int32_t *status) {
    Av1State *s = (Av1State *)(uintptr_t)handle;
    *status = 0;
    if (!s || count != INFO_COUNT) return AV1_PICTURE;
    av1_drop(s);
    memset(&s->picture, 0, sizeof s->picture);
    *status = s->get_picture(s->context, &s->picture);
    if (*status == DAV1D_ERR(EAGAIN)) return AV1_AGAIN;
    if (*status < 0) return AV1_DECODE;
    s->held = 1;
    const Dav1dPicture *p = &s->picture;
    if (p->p.w <= 0 || p->p.h <= 0 || !p->seq_hdr) return AV1_PICTURE;
    info[INFO_WIDTH] = (uint64_t)p->p.w;
    info[INFO_HEIGHT] = (uint64_t)p->p.h;
    info[INFO_LAYOUT] = (uint64_t)p->p.layout;
    info[INFO_BITS] = (uint64_t)p->p.bpc;
    info[INFO_FULL_RANGE] = p->seq_hdr->color_range ? 1 : 0;
    info[INFO_SITING] = (uint64_t)p->seq_hdr->chr;
    return AV1_OK;
}

// Copies the held 8-bit 4:2:0 picture as packed I420. Odd sizes round the chroma up.
uint32_t bmpeg_av1_copy(uint64_t handle, uint8_t *out, size_t size) {
    const Av1State *s = (const Av1State *)(uintptr_t)handle;
    if (!s || !s->held) return AV1_PICTURE;
    const Dav1dPicture *p = &s->picture;
    if (p->p.bpc != 8 || p->p.layout != DAV1D_PIXEL_LAYOUT_I420) return AV1_PICTURE;
    size_t w = (size_t)p->p.w, h = (size_t)p->p.h;
    size_t cw = (w + 1) / 2, ch = (h + 1) / 2;
    if (size != w * h + 2 * cw * ch) return AV1_PICTURE;
    for (int plane = 0; plane < 3; plane++) {
        size_t row_size = plane ? cw : w, rows = plane ? ch : h;
        const uint8_t *row = p->data[plane];
        if (!row) return AV1_PICTURE;
        for (size_t y = 0; y < rows; y++) {
            memcpy(out, row, row_size);
            out += row_size;
            row += p->stride[plane ? 1 : 0];
        }
    }
    return AV1_OK;
}

void bmpeg_av1_close(uint64_t handle) {
    Av1State *s = (Av1State *)(uintptr_t)handle;
    if (!s) return;
    av1_drop(s);
    s->close(&s->context);
    free(s);
}

#else

uint32_t bmpeg_av1_open(uint32_t max_pixels, uint64_t *handle, int32_t *status) {
    (void)max_pixels;
    *handle = 0;
    *status = 0;
    return AV1_NOT_BUILT;
}

uint32_t bmpeg_av1_send(uint64_t handle, const uint8_t *packet, size_t size, int32_t *status) {
    (void)handle; (void)packet; (void)size;
    *status = 0;
    return AV1_NOT_BUILT;
}

uint32_t bmpeg_av1_next(uint64_t handle, uint64_t *info, size_t count, int32_t *status) {
    (void)handle; (void)info; (void)count;
    *status = 0;
    return AV1_NOT_BUILT;
}

uint32_t bmpeg_av1_copy(uint64_t handle, uint8_t *out, size_t size) {
    (void)handle; (void)out; (void)size;
    return AV1_NOT_BUILT;
}

void bmpeg_av1_close(uint64_t handle) {
    (void)handle;
}

#endif
