#pragma once

#include "vrx_qvr_camera.h"
#include "vrx_yuv420.h"

#include <memory>

struct native_handle;
namespace OVR::Sensors { class ImageBuffer; }

namespace vrx {

// Original v74 object ownership, suitable for CameraBase's buffer collections.
// The original object's implementation and its library remain alive together.
using MetaImageBufferRef = std::shared_ptr<OVR::Sensors::ImageBuffer>;
struct MetaCameraImageLayout {
    uint32_t width;
    uint32_t height;
    uint32_t stride;
    uint16_t format;
    bool operator==(const MetaCameraImageLayout&) const = default;
};

// A descriptor snapshot holds the original object alive while its native
// handles are borrowed. A HIDL response must duplicate the handles before
// releasing this snapshot; publishing pixels still requires a frame lease.
struct MetaImageBufferDescriptor {
    MetaImageBufferRef owner;
    const native_handle* metadata;
    const native_handle* graphics;
};

class MetaImageBuffer {
public:
    // Both accepted format codes follow the original Y8 allocation branch.
    // Selection of the camera's actual Meta format remains a binding decision.
    static int Create(uint32_t id, uint32_t width, uint32_t height, uint16_t format,
                      std::unique_ptr<MetaImageBuffer>& output);
    static int CreateColor(uint32_t id, uint32_t width, uint32_t height,
                           std::unique_ptr<MetaImageBuffer>& output);
    const VrxYuv420& ColorPlanes() const { return color_; }
    // Caller must own an available buffer, not one leased to a frame consumer.
    int CanCopyFrom(const QvrCameraPlane& source) const;
    int CopyFrom(const QvrCameraPlane& source);
    MetaImageBufferRef Original() const { return object_; }
    const native_handle* SharedMetadataHandle() const;
    const native_handle* GraphicsHandle() const { return graphics_handle_; }
    const void* NativeWindowBuffer() const { return window_buffer_; }
    std::span<const uint8_t> Pixels() const { return {pixels_, static_cast<ptrdiff_t>(extent_)}; }
    uint32_t Width() const { return width_; }
    uint32_t Height() const { return height_; }
    uint32_t Stride() const { return stride_; }
    uint16_t Format() const { return format_; }

private:
    static int Allocate(uint32_t id, uint32_t width, uint32_t height, uint16_t format,
                        std::unique_ptr<MetaImageBuffer>& output);
    VrxYuv420 color_{};
    MetaImageBuffer() = default;
    MetaImageBufferRef object_;
    uint8_t* pixels_ = nullptr;
    size_t extent_ = 0;
    uint32_t width_ = 0;
    uint32_t height_ = 0;
    uint32_t stride_ = 0;
    uint16_t format_ = 0;
    const native_handle* graphics_handle_ = nullptr;
    const void* window_buffer_ = nullptr;
};

// Pixel delivery only. Preserve the native timestamp separately until the Meta
// frame clock/metadata contract is connected; no clock or camera identity guess.
int CopyQvrToMetaStereo(const QvrCameraFrame& frame, const QvrCameraLayout& layout,
    const QvrCameraCalibration& sensor, MetaImageBuffer& first, MetaImageBuffer& second);
} // namespace vrx
