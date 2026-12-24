// The part of vtenc that has to be C: it owns a VideoToolbox session and copies samples in and out.
// Argument checks, chroma interleaving and stream checks are in src/vtenc.blood.
//
// Every function takes the handle that bvt_open returned. A nonzero result means failure, and
// bvt_text then holds the reason. A handle that has failed stays failed and only needs bvt_close.

#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#if defined(__APPLE__)
#include <TargetConditionals.h>
#endif

enum { BVT_CONFIG = 0, BVT_PACKET = 1, BVT_ERROR = 2 };

#if defined(__APPLE__) && TARGET_OS_OSX

#include <CoreFoundation/CoreFoundation.h>
#include <CoreMedia/CoreMedia.h>
#include <CoreVideo/CoreVideo.h>
#include <VideoToolbox/VideoToolbox.h>

typedef struct {
    VTCompressionSessionRef session;
    size_t width, height;
    int64_t frame_ns;
    // Written by the output callback. VTCompressionSessionCompleteFrames waits for it.
    CMSampleBufferRef sample;
    OSStatus status;
    uint32_t outputs;
    int dropped;
    CFDataRef config;
    uint8_t *packet;
    size_t packet_len, packet_cap;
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
    e->packet_len = 0;
    end_session(e);
    return -1;
}

static void on_output(void *ctx, void *frame, OSStatus status, VTEncodeInfoFlags flags, CMSampleBufferRef sample) {
    (void)frame;
    Encoder *e = ctx;
    e->outputs++;
    if (status) e->status = status;
    if (flags & kVTEncodeInfo_FrameDropped) e->dropped = 1;
    if (sample && !e->sample) e->sample = (CMSampleBufferRef)CFRetain(sample);
}

static OSStatus set_int(VTCompressionSessionRef s, CFStringRef key, int64_t value) {
    CFNumberRef n = CFNumberCreate(NULL, kCFNumberSInt64Type, &value);
    if (!n) return kVTAllocationFailedErr;
    OSStatus status = VTSessionSetProperty(s, key, n);
    CFRelease(n);
    return status;
}

static OSStatus set_double(VTCompressionSessionRef s, CFStringRef key, double value) {
    CFNumberRef n = CFNumberCreate(NULL, kCFNumberDoubleType, &value);
    if (!n) return kVTAllocationFailedErr;
    OSStatus status = VTSessionSetProperty(s, key, n);
    CFRelease(n);
    return status;
}

static CFDictionaryRef source_attributes(size_t width, size_t height) {
    int32_t format = kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange;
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

static int32_t start(Encoder *e, uint64_t bitrate, uint64_t gop) {
    const void *keys[] = {kVTVideoEncoderSpecification_RequireHardwareAcceleratedVideoEncoder};
    const void *values[] = {kCFBooleanTrue};
    CFDictionaryRef spec = CFDictionaryCreate(NULL, keys, values, 1, &kCFTypeDictionaryKeyCallBacks,
                                              &kCFTypeDictionaryValueCallBacks);
    CFDictionaryRef source = source_attributes(e->width, e->height);
    OSStatus status = kVTAllocationFailedErr;
    if (spec && source)
        status = VTCompressionSessionCreate(NULL, (int32_t)e->width, (int32_t)e->height, kCMVideoCodecType_H264, spec,
                                            source, NULL, on_output, e, &e->session);
    if (spec) CFRelease(spec);
    if (source) CFRelease(source);
    if (status) return failed(e, "no hardware H.264 encoder is available", status);

    VTCompressionSessionRef s = e->session;
    if ((status = VTSessionSetProperty(s, kVTCompressionPropertyKey_AllowFrameReordering, kCFBooleanFalse)))
        return failed(e, "cannot turn off frame reordering", status);
    if ((status = VTSessionSetProperty(s, kVTCompressionPropertyKey_ProfileLevel, kVTProfileLevel_H264_High_AutoLevel)))
        return failed(e, "cannot select High profile", status);
    if ((status = set_int(s, kVTCompressionPropertyKey_AverageBitRate, (int64_t)bitrate)))
        return failed(e, "cannot set the bitrate", status);
    if ((status = set_int(s, kVTCompressionPropertyKey_MaxKeyFrameInterval, (int64_t)gop)))
        return failed(e, "cannot set the keyframe interval", status);
    // Hints. The stream is still correct if an encoder refuses them.
    (void)VTSessionSetProperty(s, kVTCompressionPropertyKey_RealTime, kCFBooleanFalse);
    (void)set_double(s, kVTCompressionPropertyKey_ExpectedFrameRate, 1e9 / (double)e->frame_ns);

    if ((status = VTCompressionSessionPrepareToEncodeFrames(s)))
        return failed(e, "cannot start the hardware encoder", status);

    CFTypeRef hardware = NULL;
    status = VTSessionCopyProperty(s, kVTCompressionPropertyKey_UsingHardwareAcceleratedVideoEncoder, NULL, &hardware);
    int yes = !status && hardware && CFGetTypeID(hardware) == CFBooleanGetTypeID() && CFBooleanGetValue(hardware);
    if (hardware) CFRelease(hardware);
    if (!yes) return failed(e, "VideoToolbox did not confirm that it is using a hardware encoder", status);
    return 0;
}

uint64_t bvt_open(uint64_t width, uint64_t height, uint64_t bitrate, uint64_t frame_ns, uint64_t gop) {
    Encoder *e = calloc(1, sizeof *e);
    if (!e) return 0;
    e->width = width;
    e->height = height;
    e->frame_ns = (int64_t)frame_ns;
    (void)start(e, bitrate, gop);
    return (uint64_t)(uintptr_t)e;
}

static void copy_plane(CVPixelBufferRef image, size_t plane, const uint8_t *from, size_t row, size_t rows) {
    uint8_t *to = CVPixelBufferGetBaseAddressOfPlane(image, plane);
    size_t stride = CVPixelBufferGetBytesPerRowOfPlane(image, plane);
    for (size_t y = 0; y < rows; y++) memcpy(to + y * stride, from + y * row, row);
}

// Keeps the avcC record of the first sample. Later samples must carry the same one, because an MP4
// track written from this stream stores it once.
static int32_t take_config(Encoder *e, CMFormatDescriptionRef format) {
    CFDictionaryRef atoms = NULL;
    if (format) atoms = CMFormatDescriptionGetExtension(format, kCMFormatDescriptionExtension_SampleDescriptionExtensionAtoms);
    CFTypeRef record = NULL;
    if (atoms && CFGetTypeID(atoms) == CFDictionaryGetTypeID()) record = CFDictionaryGetValue(atoms, CFSTR("avcC"));
    if (!record || CFGetTypeID(record) != CFDataGetTypeID()) return failed(e, "the encoder gave no avcC record", 0);
    if (!e->config) e->config = CFRetain(record);
    else if (!CFEqual(e->config, record)) return failed(e, "the encoder changed its parameter sets", 0);
    return 0;
}

static int32_t take_packet(Encoder *e, CMSampleBufferRef sample) {
    CMBlockBufferRef block = CMSampleBufferGetDataBuffer(sample);
    size_t n = block ? CMBlockBufferGetDataLength(block) : 0;
    if (!n) return failed(e, "the encoder gave an empty packet", 0);
    if (n > e->packet_cap) {
        uint8_t *p = realloc(e->packet, n);
        if (!p) return failed(e, "out of memory", 0);
        e->packet = p;
        e->packet_cap = n;
    }
    OSStatus status = CMBlockBufferCopyDataBytes(block, 0, n, e->packet);
    if (status) return failed(e, "cannot read the encoded packet", status);
    e->packet_len = n;
    return 0;
}

// Encodes picture `index` and waits for its packet. `chroma` holds interleaved Cb and Cr.
int32_t bvt_encode(uint64_t handle, const uint8_t *luma, size_t luma_len, const uint8_t *chroma, size_t chroma_len,
                   uint64_t index, uint32_t key) {
    Encoder *e = (Encoder *)(uintptr_t)handle;
    if (!e->session) return -1;
    e->packet_len = 0;
    if (luma_len != e->width * e->height || chroma_len != luma_len / 2) return failed(e, "bad picture size", 0);

    CVPixelBufferPoolRef pool = VTCompressionSessionGetPixelBufferPool(e->session);
    CVPixelBufferRef image = NULL;
    CVReturn got = pool ? CVPixelBufferPoolCreatePixelBuffer(NULL, pool, &image) : kCVReturnInvalidArgument;
    if (got) return failed(e, "cannot get a pixel buffer", got);
    if ((got = CVPixelBufferLockBaseAddress(image, 0))) {
        CVPixelBufferRelease(image);
        return failed(e, "cannot map a pixel buffer", got);
    }
    copy_plane(image, 0, luma, e->width, e->height);
    copy_plane(image, 1, chroma, e->width, e->height / 2);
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
    CMTime time = CMTimeMake((int64_t)index * e->frame_ns, 1000000000);
    OSStatus status = VTCompressionSessionEncodeFrame(e->session, image, time, CMTimeMake(e->frame_ns, 1000000000),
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
    int32_t result = take_config(e, CMSampleBufferGetFormatDescription(sample));
    if (!result) result = take_packet(e, sample);
    CFRelease(sample);
    return result;
}

static const uint8_t *text(uint64_t handle, uint32_t which, size_t *n) {
    Encoder *e = (Encoder *)(uintptr_t)handle;
    if (which == BVT_CONFIG) {
        *n = e->config ? (size_t)CFDataGetLength(e->config) : 0;
        return e->config ? CFDataGetBytePtr(e->config) : NULL;
    }
    if (which == BVT_PACKET) {
        *n = e->packet_len;
        return e->packet;
    }
    *n = strlen(e->error);
    return (const uint8_t *)e->error;
}

void bvt_close(uint64_t handle) {
    Encoder *e = (Encoder *)(uintptr_t)handle;
    if (!e) return;
    end_session(e);
    if (e->config) CFRelease(e->config);
    free(e->packet);
    free(e);
}

#else

// Other systems. Opening gives a handle that has already failed, so callers see an ordinary error.

static const char UNSUPPORTED[] = "hardware H.264 encoding needs macOS";

uint64_t bvt_open(uint64_t width, uint64_t height, uint64_t bitrate, uint64_t frame_ns, uint64_t gop) {
    (void)width, (void)height, (void)bitrate, (void)frame_ns, (void)gop;
    return 1;
}

int32_t bvt_encode(uint64_t handle, const uint8_t *luma, size_t luma_len, const uint8_t *chroma, size_t chroma_len,
                   uint64_t index, uint32_t key) {
    (void)handle, (void)luma, (void)luma_len, (void)chroma, (void)chroma_len, (void)index, (void)key;
    return -1;
}

static const uint8_t *text(uint64_t handle, uint32_t which, size_t *n) {
    (void)handle;
    *n = which == BVT_ERROR ? sizeof UNSUPPORTED - 1 : 0;
    return (const uint8_t *)UNSUPPORTED;
}

void bvt_close(uint64_t handle) { (void)handle; }

#endif

// Copies what fits of the config, packet or error text into `out` and returns its full length.
uint64_t bvt_text(uint64_t handle, uint32_t which, uint8_t *out, size_t cap) {
    size_t n = 0;
    const uint8_t *p = text(handle, which, &n);
    size_t m = n < cap ? n : cap;
    if (m) memcpy(out, p, m);
    return n;
}
