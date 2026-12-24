// The VideoToolbox half of the hevc package. Blood parses the bitstream; this file only holds
// the CoreFoundation objects and copies the decoded samples.
#include <stddef.h>
#include <stdint.h>

// Result codes shared with src/hevc.blood.
enum {
    HEVC_OK = 0,
    HEVC_UNSUPPORTED = 1,
    HEVC_MEMORY = 2,
    HEVC_CONFIG = 3,
    HEVC_SIZE = 4,
    HEVC_SESSION = 5,
    HEVC_DECODE = 6,
    HEVC_NO_FRAME = 7,
    HEVC_PIXELS = 8,
};

#if defined(__APPLE__)
#include <TargetConditionals.h>
#endif

#if defined(__APPLE__) && TARGET_OS_OSX

#include <CoreFoundation/CoreFoundation.h>
#include <CoreMedia/CoreMedia.h>
#include <CoreVideo/CoreVideo.h>
#include <VideoToolbox/VideoToolbox.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    CMVideoFormatDescriptionRef format;
    VTDecompressionSessionRef session;
    OSType pixel_format;
    size_t width;
    size_t height;
    // Written by the callback, read once the decode has finished.
    CVImageBufferRef image;
    OSStatus status;
    uint32_t frames;
} HevcState;

static void hevc_output(void *context, void *frame, OSStatus status, VTDecodeInfoFlags flags,
                        CVImageBufferRef image, CMTime pts, CMTime duration) {
    (void)frame; (void)flags; (void)pts; (void)duration;
    HevcState *state = context;
    if (status != noErr) {
        if (state->status == noErr) state->status = status;
        return;
    }
    if (!image) return;
    state->frames++;
    if (!state->image) state->image = CVPixelBufferRetain(image);
}

static void hevc_free(HevcState *state) {
    if (state->session) {
        VTDecompressionSessionWaitForAsynchronousFrames(state->session);
        VTDecompressionSessionInvalidate(state->session);
        CFRelease(state->session);
    }
    if (state->image) CVPixelBufferRelease(state->image);
    if (state->format) CFRelease(state->format);
    free(state);
}

static uint32_t hevc_number(CFDictionaryRef dictionary, CFStringRef key) {
    int32_t value = 0;
    CFTypeRef number = CFDictionaryGetValue(dictionary, key);
    if (!number || CFGetTypeID(number) != CFNumberGetTypeID()
        || !CFNumberGetValue(number, kCFNumberSInt32Type, &value) || value < 0) return 0;
    return (uint32_t)value;
}

static uint32_t hevc_start(HevcState *state, const uint8_t *sets, const uint64_t *sizes,
                           size_t count, uint32_t *info, int32_t *status) {
    const uint8_t **pointers = calloc(count, sizeof *pointers);
    size_t *lengths = calloc(count, sizeof *lengths);
    if (!pointers || !lengths) {
        free(pointers);
        free(lengths);
        return HEVC_MEMORY;
    }
    for (size_t i = 0; i < count; i++) {
        pointers[i] = sets;
        lengths[i] = (size_t)sizes[i];
        sets += sizes[i];
    }
    *status = CMVideoFormatDescriptionCreateFromHEVCParameterSets(
        kCFAllocatorDefault, count, pointers, lengths, 4, NULL, &state->format);
    free(pointers);
    free(lengths);
    if (*status != noErr) return HEVC_CONFIG;

    CGSize shown = CMVideoFormatDescriptionGetPresentationDimensions(state->format, false, true);
    if (shown.width != (CGFloat)state->width || shown.height != (CGFloat)state->height) {
        return HEVC_SIZE;
    }

    // Ask for the range the stream already uses, so that no sample is rescaled.
    CFTypeRef full = CMFormatDescriptionGetExtension(
        state->format, kCMFormatDescriptionExtension_FullRangeVideo);
    info[0] = full && CFEqual(full, kCFBooleanTrue);
    state->pixel_format = info[0] ? kCVPixelFormatType_420YpCbCr8BiPlanarFullRange
                                  : kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange;
    CFTypeRef aspect = CMFormatDescriptionGetExtension(
        state->format, kCMFormatDescriptionExtension_PixelAspectRatio);
    if (aspect && CFGetTypeID(aspect) == CFDictionaryGetTypeID()) {
        info[1] = hevc_number(aspect, kCMFormatDescriptionKey_PixelAspectRatioHorizontalSpacing);
        info[2] = hevc_number(aspect, kCMFormatDescriptionKey_PixelAspectRatioVerticalSpacing);
    }

    int32_t pixel_format = (int32_t)state->pixel_format;
    CFNumberRef number = CFNumberCreate(kCFAllocatorDefault, kCFNumberSInt32Type, &pixel_format);
    if (!number) return HEVC_MEMORY;
    const void *keys[] = { kCVPixelBufferPixelFormatTypeKey };
    const void *values[] = { number };
    CFDictionaryRef image = CFDictionaryCreate(kCFAllocatorDefault, keys, values, 1,
        &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFRelease(number);
    if (!image) return HEVC_MEMORY;
    VTDecompressionOutputCallbackRecord callback = { hevc_output, state };
    *status = VTDecompressionSessionCreate(kCFAllocatorDefault, state->format, NULL, image,
                                           &callback, &state->session);
    CFRelease(image);
    return *status == noErr ? HEVC_OK : HEVC_SESSION;
}

// info receives the full range flag and the pixel aspect ratio, which stays 0:0 when unknown.
uint32_t bmpeg_hevc_open(const uint8_t *sets, size_t sets_len, const uint64_t *sizes, size_t count,
                         uint64_t width, uint64_t height, uint32_t *info, size_t info_len,
                         uint64_t *handle, int32_t *status) {
    (void)sets_len;
    *handle = 0;
    *status = 0;
    if (info_len != 3) return HEVC_CONFIG;
    HevcState *state = calloc(1, sizeof *state);
    if (!state) return HEVC_MEMORY;
    state->width = (size_t)width;
    state->height = (size_t)height;
    uint32_t result = hevc_start(state, sets, sizes, count, info, status);
    if (result != HEVC_OK) {
        hevc_free(state);
        return result;
    }
    *handle = (uint64_t)(uintptr_t)state;
    return HEVC_OK;
}

// Copies the visible NV12 samples to packed I420.
static uint32_t hevc_copy(const HevcState *state, uint8_t *out, size_t out_len) {
    CVPixelBufferRef image = state->image;
    size_t w = state->width, h = state->height;
    if (out_len != w * h + w * h / 2 || CVPixelBufferGetPixelFormatType(image) != state->pixel_format
        || CVPixelBufferGetPlaneCount(image) != 2) return HEVC_PIXELS;

    // The clean rectangle is measured from the lower left corner. Blood only lets cropping at the
    // right and the bottom through, so the picture has to start at the first sample.
    CGRect clean = CVImageBufferGetCleanRect(image);
    double top = (double)CVPixelBufferGetHeight(image) - clean.origin.y - clean.size.height;
    if (clean.size.width != (CGFloat)w || clean.size.height != (CGFloat)h
        || clean.origin.x != 0 || top != 0) return HEVC_PIXELS;
    if (w > CVPixelBufferGetWidthOfPlane(image, 0) || h > CVPixelBufferGetHeightOfPlane(image, 0)
        || w / 2 > CVPixelBufferGetWidthOfPlane(image, 1)
        || h / 2 > CVPixelBufferGetHeightOfPlane(image, 1)) return HEVC_PIXELS;

    if (CVPixelBufferLockBaseAddress(image, kCVPixelBufferLock_ReadOnly) != kCVReturnSuccess) {
        return HEVC_PIXELS;
    }
    uint32_t result = HEVC_PIXELS;
    const uint8_t *luma = CVPixelBufferGetBaseAddressOfPlane(image, 0);
    const uint8_t *chroma = CVPixelBufferGetBaseAddressOfPlane(image, 1);
    if (luma && chroma) {
        size_t luma_stride = CVPixelBufferGetBytesPerRowOfPlane(image, 0);
        size_t chroma_stride = CVPixelBufferGetBytesPerRowOfPlane(image, 1);
        for (size_t row = 0; row < h; row++) memcpy(out + row * w, luma + row * luma_stride, w);
        uint8_t *cb = out + w * h, *cr = cb + w * h / 4;
        for (size_t row = 0; row < h / 2; row++) {
            const uint8_t *pairs = chroma + row * chroma_stride;
            for (size_t col = 0; col < w / 2; col++) {
                *cb++ = pairs[col * 2];
                *cr++ = pairs[col * 2 + 1];
            }
        }
        result = HEVC_OK;
    }
    CVPixelBufferUnlockBaseAddress(image, kCVPixelBufferLock_ReadOnly);
    return result;
}

// An empty out decodes a picture that is never shown, but that others may refer to.
uint32_t bmpeg_hevc_decode(uint64_t handle, const uint8_t *packet, size_t packet_len,
                           uint8_t *out, size_t out_len, int32_t *status) {
    HevcState *state = (HevcState *)(uintptr_t)handle;
    *status = 0;
    if (!state) return HEVC_SESSION;

    // Both buffers borrow the packet, which outlives the synchronous decode below.
    CMBlockBufferRef block = NULL;
    CMSampleBufferRef sample = NULL;
    *status = CMBlockBufferCreateWithMemoryBlock(kCFAllocatorDefault, (void *)(uintptr_t)packet,
        packet_len, kCFAllocatorNull, NULL, 0, packet_len, 0, &block);
    if (*status == noErr) {
        *status = CMSampleBufferCreateReady(kCFAllocatorDefault, block, state->format, 1, 0, NULL,
                                            1, &packet_len, &sample);
    }
    if (*status == noErr) {
        state->status = noErr;
        state->frames = 0;
        // No flags: pictures come out one by one, in decode order.
        *status = VTDecompressionSessionDecodeFrame(state->session, sample, 0, NULL, NULL);
        OSStatus waited = VTDecompressionSessionWaitForAsynchronousFrames(state->session);
        if (*status == noErr) *status = state->status;
        if (*status == noErr) *status = waited;
    }
    if (sample) CFRelease(sample);
    if (block) CFRelease(block);

    uint32_t result = HEVC_DECODE;
    if (*status == noErr) {
        if (out_len == 0) result = HEVC_OK;
        else result = state->frames == 1 ? hevc_copy(state, out, out_len) : HEVC_NO_FRAME;
    }
    if (state->image) {
        CVPixelBufferRelease(state->image);
        state->image = NULL;
    }
    return result;
}

void bmpeg_hevc_close(uint64_t handle) {
    if (handle) hevc_free((HevcState *)(uintptr_t)handle);
}

#else

uint32_t bmpeg_hevc_open(const uint8_t *sets, size_t sets_len, const uint64_t *sizes, size_t count,
                         uint64_t width, uint64_t height, uint32_t *info, size_t info_len,
                         uint64_t *handle, int32_t *status) {
    (void)sets; (void)sets_len; (void)sizes; (void)count;
    (void)width; (void)height; (void)info; (void)info_len;
    *handle = 0;
    *status = 0;
    return HEVC_UNSUPPORTED;
}

uint32_t bmpeg_hevc_decode(uint64_t handle, const uint8_t *packet, size_t packet_len,
                           uint8_t *out, size_t out_len, int32_t *status) {
    (void)handle; (void)packet; (void)packet_len; (void)out; (void)out_len;
    *status = 0;
    return HEVC_UNSUPPORTED;
}

void bmpeg_hevc_close(uint64_t handle) {
    (void)handle;
}

#endif
