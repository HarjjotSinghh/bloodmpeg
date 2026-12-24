// The VideoToolbox half of the vtdec package. Blood validates the bitstream
// framing; this file only holds the CoreFoundation objects and the callback.
#include <stddef.h>
#include <stdint.h>

// Result codes shared with src/vtdec.blood.
enum {
    VTDEC_OK = 0,
    VTDEC_UNSUPPORTED = 1,
    VTDEC_MEMORY = 2,
    VTDEC_CONFIG = 3,
    VTDEC_SIZE = 4,
    VTDEC_SESSION = 5,
    VTDEC_SOFTWARE = 6,
    VTDEC_DECODE = 7,
    VTDEC_NO_FRAME = 8,
    VTDEC_PIXELS = 9,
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
    // Written by the callback, read once the synchronous decode has returned.
    CVImageBufferRef image;
    OSStatus status;
    uint32_t frames;
} VtdecState;

static void vtdec_output(void *context, void *frame, OSStatus status, VTDecodeInfoFlags flags,
                         CVImageBufferRef image, CMTime pts, CMTime duration) {
    (void)frame; (void)flags; (void)pts; (void)duration;
    VtdecState *state = context;
    if (status != noErr) {
        if (state->status == noErr) state->status = status;
        return;
    }
    if (!image) return;
    state->frames++;
    if (!state->image) state->image = CVPixelBufferRetain(image);
}

static void vtdec_free(VtdecState *state) {
    if (state->session) {
        VTDecompressionSessionWaitForAsynchronousFrames(state->session);
        VTDecompressionSessionInvalidate(state->session);
        CFRelease(state->session);
    }
    if (state->image) CVPixelBufferRelease(state->image);
    if (state->format) CFRelease(state->format);
    free(state);
}

static CFMutableDictionaryRef vtdec_dictionary(void) {
    return CFDictionaryCreateMutable(kCFAllocatorDefault, 0, &kCFTypeDictionaryKeyCallBacks,
                                     &kCFTypeDictionaryValueCallBacks);
}

static uint32_t vtdec_start(VtdecState *state, const uint8_t *sets, const uint64_t *sizes,
                            size_t count, uint32_t length_size, int32_t *status) {
    const uint8_t **pointers = calloc(count, sizeof *pointers);
    size_t *lengths = calloc(count, sizeof *lengths);
    if (!pointers || !lengths) {
        free(pointers);
        free(lengths);
        return VTDEC_MEMORY;
    }
    for (size_t i = 0; i < count; i++) {
        pointers[i] = sets;
        lengths[i] = (size_t)sizes[i];
        sets += sizes[i];
    }
    *status = CMVideoFormatDescriptionCreateFromH264ParameterSets(
        kCFAllocatorDefault, count, pointers, lengths, (int)length_size, &state->format);
    free(pointers);
    free(lengths);
    if (*status != noErr) return VTDEC_CONFIG;

    CGSize shown = CMVideoFormatDescriptionGetPresentationDimensions(state->format, false, true);
    if (shown.width != (CGFloat)state->width || shown.height != (CGFloat)state->height) {
        return VTDEC_SIZE;
    }

    // Ask for the range the stream already uses, so that no sample is rescaled.
    CFTypeRef full = CMFormatDescriptionGetExtension(
        state->format, kCMFormatDescriptionExtension_FullRangeVideo);
    state->pixel_format = full && CFEqual(full, kCFBooleanTrue)
        ? kCVPixelFormatType_420YpCbCr8BiPlanarFullRange
        : kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange;

    uint32_t result = VTDEC_MEMORY;
    int32_t pixel_format = (int32_t)state->pixel_format;
    CFMutableDictionaryRef decoder = vtdec_dictionary();
    CFMutableDictionaryRef image = vtdec_dictionary();
    CFNumberRef number = CFNumberCreate(kCFAllocatorDefault, kCFNumberSInt32Type, &pixel_format);
    if (decoder && image && number) {
        CFDictionarySetValue(decoder,
            kVTVideoDecoderSpecification_RequireHardwareAcceleratedVideoDecoder, kCFBooleanTrue);
        CFDictionarySetValue(image, kCVPixelBufferPixelFormatTypeKey, number);
        VTDecompressionOutputCallbackRecord callback = { vtdec_output, state };
        *status = VTDecompressionSessionCreate(kCFAllocatorDefault, state->format, decoder, image,
                                               &callback, &state->session);
        result = *status == noErr ? VTDEC_OK : VTDEC_SESSION;
    }
    if (number) CFRelease(number);
    if (image) CFRelease(image);
    if (decoder) CFRelease(decoder);
    if (result != VTDEC_OK) return result;

    CFTypeRef hardware = NULL;
    *status = VTSessionCopyProperty(state->session,
        kVTDecompressionPropertyKey_UsingHardwareAcceleratedVideoDecoder,
        kCFAllocatorDefault, &hardware);
    if (*status != noErr || !hardware || !CFEqual(hardware, kCFBooleanTrue)) result = VTDEC_SOFTWARE;
    if (hardware) CFRelease(hardware);
    return result;
}

uint32_t bmpeg_vtdec_open(const uint8_t *sets, size_t sets_len, const uint64_t *sizes, size_t count,
                          uint32_t length_size, uint64_t width, uint64_t height,
                          uint64_t *handle, int32_t *status) {
    (void)sets_len;
    *handle = 0;
    *status = 0;
    VtdecState *state = calloc(1, sizeof *state);
    if (!state) return VTDEC_MEMORY;
    state->width = (size_t)width;
    state->height = (size_t)height;
    uint32_t result = vtdec_start(state, sets, sizes, count, length_size, status);
    if (result != VTDEC_OK) {
        vtdec_free(state);
        return result;
    }
    *handle = (uint64_t)(uintptr_t)state;
    return VTDEC_OK;
}

// Copies the visible NV12 samples to packed I420.
static uint32_t vtdec_copy(const VtdecState *state, uint8_t *out, size_t out_len) {
    CVPixelBufferRef image = state->image;
    size_t w = state->width, h = state->height;
    if (out_len != w * h + w * h / 2 || CVPixelBufferGetPixelFormatType(image) != state->pixel_format
        || CVPixelBufferGetPlaneCount(image) != 2) return VTDEC_PIXELS;

    // The clean rectangle is measured from the lower left corner.
    CGRect clean = CVImageBufferGetCleanRect(image);
    size_t full_h = CVPixelBufferGetHeight(image);
    double top = (double)full_h - clean.origin.y - clean.size.height;
    if (clean.size.width != (CGFloat)w || clean.size.height != (CGFloat)h
        || clean.origin.x < 0 || top < 0) return VTDEC_PIXELS;
    size_t x = (size_t)clean.origin.x, y = (size_t)top;
    if ((double)x != clean.origin.x || (double)y != top || x % 2 || y % 2) return VTDEC_PIXELS;
    if (x + w > CVPixelBufferGetWidthOfPlane(image, 0)
        || y + h > CVPixelBufferGetHeightOfPlane(image, 0)
        || (x + w) / 2 > CVPixelBufferGetWidthOfPlane(image, 1)
        || (y + h) / 2 > CVPixelBufferGetHeightOfPlane(image, 1)) return VTDEC_PIXELS;

    if (CVPixelBufferLockBaseAddress(image, kCVPixelBufferLock_ReadOnly) != kCVReturnSuccess) {
        return VTDEC_PIXELS;
    }
    uint32_t result = VTDEC_PIXELS;
    const uint8_t *luma = CVPixelBufferGetBaseAddressOfPlane(image, 0);
    const uint8_t *chroma = CVPixelBufferGetBaseAddressOfPlane(image, 1);
    if (luma && chroma) {
        size_t luma_stride = CVPixelBufferGetBytesPerRowOfPlane(image, 0);
        size_t chroma_stride = CVPixelBufferGetBytesPerRowOfPlane(image, 1);
        for (size_t row = 0; row < h; row++) {
            memcpy(out + row * w, luma + (y + row) * luma_stride + x, w);
        }
        uint8_t *cb = out + w * h, *cr = cb + w * h / 4;
        for (size_t row = 0; row < h / 2; row++) {
            const uint8_t *pairs = chroma + (y / 2 + row) * chroma_stride + x;
            for (size_t col = 0; col < w / 2; col++) {
                *cb++ = pairs[col * 2];
                *cr++ = pairs[col * 2 + 1];
            }
        }
        result = VTDEC_OK;
    }
    CVPixelBufferUnlockBaseAddress(image, kCVPixelBufferLock_ReadOnly);
    return result;
}

uint32_t bmpeg_vtdec_decode(uint64_t handle, const uint8_t *packet, size_t packet_len,
                            uint8_t *out, size_t out_len, int32_t *status) {
    VtdecState *state = (VtdecState *)(uintptr_t)handle;
    *status = 0;
    if (!state) return VTDEC_SESSION;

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
        // No flags: the picture is output before the call returns, in decode order.
        *status = VTDecompressionSessionDecodeFrame(state->session, sample, 0, NULL, NULL);
        OSStatus waited = VTDecompressionSessionWaitForAsynchronousFrames(state->session);
        if (*status == noErr) *status = state->status;
        if (*status == noErr) *status = waited;
    }
    if (sample) CFRelease(sample);
    if (block) CFRelease(block);

    uint32_t result = VTDEC_DECODE;
    if (*status == noErr) {
        result = state->frames == 1 ? vtdec_copy(state, out, out_len) : VTDEC_NO_FRAME;
    }
    if (state->image) {
        CVPixelBufferRelease(state->image);
        state->image = NULL;
    }
    return result;
}

void bmpeg_vtdec_close(uint64_t handle) {
    if (handle) vtdec_free((VtdecState *)(uintptr_t)handle);
}

#else

uint32_t bmpeg_vtdec_open(const uint8_t *sets, size_t sets_len, const uint64_t *sizes, size_t count,
                          uint32_t length_size, uint64_t width, uint64_t height,
                          uint64_t *handle, int32_t *status) {
    (void)sets; (void)sets_len; (void)sizes; (void)count;
    (void)length_size; (void)width; (void)height;
    *handle = 0;
    *status = 0;
    return VTDEC_UNSUPPORTED;
}

uint32_t bmpeg_vtdec_decode(uint64_t handle, const uint8_t *packet, size_t packet_len,
                            uint8_t *out, size_t out_len, int32_t *status) {
    (void)handle; (void)packet; (void)packet_len; (void)out; (void)out_len;
    *status = 0;
    return VTDEC_UNSUPPORTED;
}

void bmpeg_vtdec_close(uint64_t handle) {
    (void)handle;
}

#endif
