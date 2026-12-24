// The part of hevcenc that has to be C: it owns a VideoToolbox session and copies samples in and out.
// Limits, Y4M and stream checks are in src/hevcenc.blood.
//
// Every function takes the handle that bmpeg_hevcenc_open returned. A nonzero result means failure,
// and bmpeg_hevcenc_text then holds the reason. A failed handle only needs bmpeg_hevcenc_close.

#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#if defined(__APPLE__)
#include <TargetConditionals.h>
#endif

// What bmpeg_hevcenc_text copies. SETS and PACKET hold NAL units, each after a 4-byte length.
enum { SETS = 0, PACKET = 1, ERROR = 2 };

#if defined(__APPLE__) && TARGET_OS_OSX

#include <CoreFoundation/CoreFoundation.h>
#include <CoreMedia/CoreMedia.h>
#include <CoreVideo/CoreVideo.h>
#include <VideoToolbox/VideoToolbox.h>

typedef struct {
    uint8_t *data;
    size_t len, cap;
} Buffer;

typedef struct {
    VTCompressionSessionRef session;
    size_t width, height;
    int64_t num, den;
    // Written by the output callback. VTCompressionSessionCompleteFrames waits for it.
    CMSampleBufferRef sample;
    OSStatus status;
    uint32_t outputs;
    int dropped;
    Buffer sets, packet;
    char error[256];
} Encoder;

static void end_session(Encoder *e) {
    if (e->session) {
        // No callback runs after this returns.
        VTCompressionSessionInvalidate(e->session);
        CFRelease(e->session);
        e->session = NULL;
    }
    if (e->sample) CFRelease(e->sample);
    e->sample = NULL;
}

static int32_t failed(Encoder *e, const char *what, OSStatus status) {
    if (status) snprintf(e->error, sizeof e->error, "%s (OSStatus %d)", what, (int)status);
    else snprintf(e->error, sizeof e->error, "%s", what);
    e->packet.len = 0;
    end_session(e);
    return -1;
}

// Makes room for `more` bytes after the ones in use.
static int reserve(Buffer *b, size_t more) {
    if (more > SIZE_MAX - b->len) return 0;
    size_t need = b->len + more;
    if (need <= b->cap) return 1;
    uint8_t *p = realloc(b->data, need);
    if (!p) return 0;
    b->data = p;
    b->cap = need;
    return 1;
}

static void on_output(void *ctx, void *frame, OSStatus status, VTEncodeInfoFlags flags, CMSampleBufferRef sample) {
    (void)frame;
    Encoder *e = ctx;
    e->outputs++;
    if (status) e->status = status;
    if (flags & kVTEncodeInfo_FrameDropped) e->dropped = 1;
    if (sample && !e->sample) e->sample = (CMSampleBufferRef)CFRetain(sample);
}

static OSStatus set_number(VTCompressionSessionRef s, CFStringRef key, CFNumberType type, const void *value) {
    CFNumberRef n = CFNumberCreate(NULL, type, value);
    if (!n) return kVTAllocationFailedErr;
    OSStatus status = VTSessionSetProperty(s, key, n);
    CFRelease(n);
    return status;
}

static CFDictionaryRef source_attributes(size_t width, size_t height, int full) {
    // The encoder takes the range it writes into the stream from the pixel format.
    int32_t format = full ? kCVPixelFormatType_420YpCbCr8BiPlanarFullRange
                          : kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange;
    int32_t w = (int32_t)width, h = (int32_t)height;
    CFNumberRef nf = CFNumberCreate(NULL, kCFNumberSInt32Type, &format);
    CFNumberRef nw = CFNumberCreate(NULL, kCFNumberSInt32Type, &w);
    CFNumberRef nh = CFNumberCreate(NULL, kCFNumberSInt32Type, &h);
    CFDictionaryRef surface = CFDictionaryCreate(NULL, NULL, NULL, 0, &kCFTypeDictionaryKeyCallBacks,
                                                 &kCFTypeDictionaryValueCallBacks);
    CFDictionaryRef d = NULL;
    if (nf && nw && nh && surface) {
        const void *keys[] = {kCVPixelBufferPixelFormatTypeKey, kCVPixelBufferWidthKey, kCVPixelBufferHeightKey,
                              kCVPixelBufferIOSurfacePropertiesKey};
        const void *values[] = {nf, nw, nh, surface};
        d = CFDictionaryCreate(NULL, keys, values, 4, &kCFTypeDictionaryKeyCallBacks,
                               &kCFTypeDictionaryValueCallBacks);
    }
    if (nf) CFRelease(nf);
    if (nw) CFRelease(nw);
    if (nh) CFRelease(nh);
    if (surface) CFRelease(surface);
    return d;
}

static int32_t start(Encoder *e, uint64_t bitrate, uint64_t gop, int full) {
    CFDictionaryRef source = source_attributes(e->width, e->height, full);
    if (!source) return failed(e, "out of memory", 0);
    // Without a specification VideoToolbox prefers hardware, and may use Apple's software encoder.
    OSStatus status = VTCompressionSessionCreate(NULL, (int32_t)e->width, (int32_t)e->height, kCMVideoCodecType_HEVC,
                                                 NULL, source, NULL, on_output, e, &e->session);
    CFRelease(source);
    if (status) return failed(e, "no HEVC encoder is available for this video", status);

    VTCompressionSessionRef s = e->session;
    int64_t average = (int64_t)bitrate, interval = (int64_t)gop;
    double fps = (double)e->num / (double)e->den;
    if ((status = VTSessionSetProperty(s, kVTCompressionPropertyKey_AllowFrameReordering, kCFBooleanFalse)))
        return failed(e, "cannot turn off frame reordering", status);
    if ((status = VTSessionSetProperty(s, kVTCompressionPropertyKey_ProfileLevel, kVTProfileLevel_HEVC_Main_AutoLevel)))
        return failed(e, "cannot select the HEVC Main profile", status);
    if ((status = set_number(s, kVTCompressionPropertyKey_AverageBitRate, kCFNumberSInt64Type, &average)))
        return failed(e, "cannot set the bitrate", status);
    if ((status = set_number(s, kVTCompressionPropertyKey_MaxKeyFrameInterval, kCFNumberSInt64Type, &interval)))
        return failed(e, "cannot set the keyframe interval", status);
    // Hints. The stream is still correct if an encoder refuses them.
    (void)VTSessionSetProperty(s, kVTCompressionPropertyKey_AllowOpenGOP, kCFBooleanFalse);
    (void)VTSessionSetProperty(s, kVTCompressionPropertyKey_RealTime, kCFBooleanFalse);
    (void)set_number(s, kVTCompressionPropertyKey_ExpectedFrameRate, kCFNumberDoubleType, &fps);

    if ((status = VTCompressionSessionPrepareToEncodeFrames(s)))
        return failed(e, "cannot start the HEVC encoder", status);
    return 0;
}

// The caller keeps width and height in 16..8192 and even, and num and den in 1..1000000.
uint64_t bmpeg_hevcenc_open(uint64_t width, uint64_t height, uint64_t num, uint64_t den, uint64_t bitrate,
                            uint64_t gop, uint32_t full) {
    Encoder *e = calloc(1, sizeof *e);
    if (!e) return 0;
    e->width = (size_t)width;
    e->height = (size_t)height;
    e->num = (int64_t)num;
    e->den = (int64_t)den;
    (void)start(e, bitrate, gop, full != 0);
    return (uint64_t)(uintptr_t)e;
}

// Copies packed I420 samples into a locked NV12 buffer.
static void copy_picture(CVPixelBufferRef image, const uint8_t *from, size_t w, size_t h) {
    uint8_t *to = CVPixelBufferGetBaseAddressOfPlane(image, 0);
    size_t stride = CVPixelBufferGetBytesPerRowOfPlane(image, 0);
    for (size_t y = 0; y < h; y++) memcpy(to + y * stride, from + y * w, w);
    const uint8_t *cb = from + w * h, *cr = cb + w * h / 4;
    to = CVPixelBufferGetBaseAddressOfPlane(image, 1);
    stride = CVPixelBufferGetBytesPerRowOfPlane(image, 1);
    for (size_t y = 0; y < h / 2; y++) {
        for (size_t x = 0; x < w / 2; x++) {
            to[y * stride + x * 2] = cb[y * (w / 2) + x];
            to[y * stride + x * 2 + 1] = cr[y * (w / 2) + x];
        }
    }
}

// Keeps the VPS, SPS and PPS of the first sample. Later samples must carry the same ones, because an
// MP4 track written from this stream stores them once.
static int32_t take_sets(Encoder *e, CMFormatDescriptionRef format) {
    size_t count = 0;
    int prefix = 0;
    if (!format) return failed(e, "the encoder gave no parameter sets", 0);
    OSStatus status = CMVideoFormatDescriptionGetHEVCParameterSetAtIndex(format, 0, NULL, NULL, &count, &prefix);
    if (status || !count) return failed(e, "the encoder gave no parameter sets", status);
    if (prefix != 4) return failed(e, "the encoder gave an unsupported NAL unit length size", 0);
    Buffer now = {0};
    for (size_t i = 0; i < count; i++) {
        const uint8_t *set = NULL;
        size_t n = 0;
        status = CMVideoFormatDescriptionGetHEVCParameterSetAtIndex(format, i, &set, &n, NULL, NULL);
        if (status || !set || !n || n > 65535 || !reserve(&now, n + 4)) {
            free(now.data);
            return failed(e, "cannot read the parameter sets", status);
        }
        uint8_t *to = now.data + now.len;
        to[0] = to[1] = 0;
        to[2] = (uint8_t)(n >> 8);
        to[3] = (uint8_t)n;
        memcpy(to + 4, set, n);
        now.len += n + 4;
    }
    if (!e->sets.data) {
        e->sets = now;
        return 0;
    }
    int same = now.len == e->sets.len && !memcmp(now.data, e->sets.data, now.len);
    free(now.data);
    return same ? 0 : failed(e, "the encoder changed its parameter sets", 0);
}

static int32_t take_packet(Encoder *e, CMSampleBufferRef sample) {
    CMBlockBufferRef block = CMSampleBufferGetDataBuffer(sample);
    size_t n = block ? CMBlockBufferGetDataLength(block) : 0;
    if (!n) return failed(e, "the encoder gave an empty packet", 0);
    if (!reserve(&e->packet, n)) return failed(e, "out of memory", 0);
    OSStatus status = CMBlockBufferCopyDataBytes(block, 0, n, e->packet.data);
    if (status) return failed(e, "cannot read the encoded packet", status);
    e->packet.len = n;
    return 0;
}

// Encodes picture `index`, given as packed I420 samples, and waits for its packet.
int32_t bmpeg_hevcenc_encode(uint64_t handle, const uint8_t *samples, size_t len, uint64_t index, uint32_t key) {
    Encoder *e = (Encoder *)(uintptr_t)handle;
    if (!e->session) return -1;
    e->packet.len = 0;
    if (len != e->width * e->height / 2 * 3) return failed(e, "bad picture size", 0);

    CVPixelBufferPoolRef pool = VTCompressionSessionGetPixelBufferPool(e->session);
    CVPixelBufferRef image = NULL;
    CVReturn got = pool ? CVPixelBufferPoolCreatePixelBuffer(NULL, pool, &image) : kCVReturnInvalidArgument;
    if (got) return failed(e, "cannot get a pixel buffer", got);
    if ((got = CVPixelBufferLockBaseAddress(image, 0))) {
        CVPixelBufferRelease(image);
        return failed(e, "cannot map a pixel buffer", got);
    }
    copy_picture(image, samples, e->width, e->height);
    CVPixelBufferUnlockBaseAddress(image, 0);

    CFDictionaryRef options = NULL;
    if (key) {
        const void *keys[] = {kVTEncodeFrameOptionKey_ForceKeyFrame};
        const void *values[] = {kCFBooleanTrue};
        options = CFDictionaryCreate(NULL, keys, values, 1, &kCFTypeDictionaryKeyCallBacks,
                                     &kCFTypeDictionaryValueCallBacks);
        if (!options) {
            CVPixelBufferRelease(image);
            return failed(e, "out of memory", 0);
        }
    }
    e->outputs = 0;
    e->status = 0;
    e->dropped = 0;
    // A clock of `num` ticks a second makes every time exact, also for rates such as 30000/1001.
    CMTime time = CMTimeMake((int64_t)index * e->den, (int32_t)e->num);
    OSStatus status = VTCompressionSessionEncodeFrame(e->session, image, time, CMTimeMake(e->den, (int32_t)e->num),
                                                      options, NULL, NULL);
    if (options) CFRelease(options);
    CVPixelBufferRelease(image);
    if (status) return failed(e, "the encoder refused a picture", status);
    status = VTCompressionSessionCompleteFrames(e->session, kCMTimeInvalid);
    if (status) return failed(e, "the encoder did not finish a picture", status);
    if (e->status) return failed(e, "the encoder failed on a picture", e->status);
    if (e->dropped) return failed(e, "the encoder dropped a picture", 0);
    if (e->outputs != 1 || !e->sample) return failed(e, "the encoder did not give one packet for a picture", 0);

    CMSampleBufferRef sample = e->sample;
    e->sample = NULL;
    int32_t result = take_sets(e, CMSampleBufferGetFormatDescription(sample));
    if (!result) result = take_packet(e, sample);
    CFRelease(sample);
    return result;
}

static const uint8_t *text(uint64_t handle, uint32_t which, size_t *n) {
    Encoder *e = (Encoder *)(uintptr_t)handle;
    if (which == ERROR) {
        *n = strlen(e->error);
        return (const uint8_t *)e->error;
    }
    const Buffer *b = which == SETS ? &e->sets : &e->packet;
    *n = b->len;
    return b->data;
}

void bmpeg_hevcenc_close(uint64_t handle) {
    Encoder *e = (Encoder *)(uintptr_t)handle;
    if (!e) return;
    end_session(e);
    free(e->sets.data);
    free(e->packet.data);
    free(e);
}

#else

// Other systems. Opening gives a handle that has already failed, so callers see an ordinary error.

static const char UNSUPPORTED[] = "HEVC encoding needs macOS";

uint64_t bmpeg_hevcenc_open(uint64_t width, uint64_t height, uint64_t num, uint64_t den, uint64_t bitrate,
                            uint64_t gop, uint32_t full) {
    (void)width, (void)height, (void)num, (void)den, (void)bitrate, (void)gop, (void)full;
    return 1;
}

int32_t bmpeg_hevcenc_encode(uint64_t handle, const uint8_t *samples, size_t len, uint64_t index, uint32_t key) {
    (void)handle, (void)samples, (void)len, (void)index, (void)key;
    return -1;
}

static const uint8_t *text(uint64_t handle, uint32_t which, size_t *n) {
    (void)handle;
    *n = which == ERROR ? sizeof UNSUPPORTED - 1 : 0;
    return (const uint8_t *)UNSUPPORTED;
}

void bmpeg_hevcenc_close(uint64_t handle) { (void)handle; }

#endif

// Copies what fits of the parameter sets, packet or error text into `out` and returns its full length.
uint64_t bmpeg_hevcenc_text(uint64_t handle, uint32_t which, uint8_t *out, size_t cap) {
    size_t n = 0;
    const uint8_t *p = text(handle, which, &n);
    size_t m = n < cap ? n : cap;
    if (m) memcpy(out, p, m);
    return n;
}
