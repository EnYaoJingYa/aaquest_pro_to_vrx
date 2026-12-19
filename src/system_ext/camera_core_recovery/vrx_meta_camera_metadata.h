#pragma once

#include "vrx_meta_image_buffer.h"
#include <hidl/HidlSupport.h>
#include <cstddef>
#include <span>
#include <vector>

namespace vendor::oculus::hardware::sensors::V1_0 {
using ::android::hardware::hidl_handle;
using ::android::hardware::hidl_vec;

// Pinned v74 CameraStream::getMetadata/Convert::intoHidl and generated
// transport. The first handle is shared ImageBufferMetadata, NOT pixels.
struct ImageBufferHandle {
    hidl_handle metadata;
    hidl_handle graphics;
};
struct ImageMetadataBufferHandle { hidl_handle metadata; };
struct CameraMetadata {
    // ERS ID from the original CameraStream camera list, not its translated
    // HAL ID or a QVR source-list index (service getMetadata at 0x58b78).
    uint32_t camera_id;
    uint32_t stream_type;
    hidl_vec<ImageBufferHandle> image_buffers;
    hidl_vec<ImageMetadataBufferHandle> metadata_buffers;
};
struct CameraStreamMetadata { hidl_vec<CameraMetadata> cameras; };
static_assert(sizeof(ImageBufferHandle) == 32);
static_assert(offsetof(ImageBufferHandle, graphics) == 16);
static_assert(sizeof(ImageMetadataBufferHandle) == 16);
static_assert(sizeof(CameraMetadata) == 40);
static_assert(offsetof(CameraMetadata, stream_type) == 4);
static_assert(offsetof(CameraMetadata, image_buffers) == 8);
static_assert(offsetof(CameraMetadata, metadata_buffers) == 24);
static_assert(sizeof(CameraStreamMetadata) == 16);
} // namespace vendor::oculus::hardware::sensors::V1_0

namespace vrx {
struct MetaCameraMetadataGroup {
    // Explicit reviewed Meta ERS identity; never inferred from eye or order.
    uint32_t camera_id;
    uint32_t stream_type;
    std::vector<MetaImageBufferDescriptor> images;
    // Extra per-frame statistics buffers are separate from each image's
    // shared header. Empty is appropriate only for a source without them.
    std::vector<const native_handle*> statistics;
};

// Build the actual HIDL getMetadata response with independent FD ownership.
// Keeps caller order, rejects duplicate (camera, stream) keys and incomplete
// descriptors, and leaves output untouched on failure. It neither registers a
// provider nor supplies calibration, frame timestamps or sensor identities.
int MakeMetaCameraStreamMetadata(std::span<const MetaCameraMetadataGroup> groups,
    ::vendor::oculus::hardware::sensors::V1_0::CameraStreamMetadata& output);
} // namespace vrx
