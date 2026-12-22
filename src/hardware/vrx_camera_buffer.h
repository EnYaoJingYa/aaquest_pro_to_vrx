#pragma once

#include <cstddef>
#include <cstdint>

struct native_handle;

namespace vrx {

struct CameraPixelPlane {
    const uint8_t* pixels = nullptr;
    uint32_t stride = 0;
    uint32_t width = 0;
    uint32_t height = 0;
};

// Owns one original Quest v74 OVR::Sensors::ImageBuffer created by
// libimagebuffer.so. The original allocator supplies both the graphics buffer
// handle and the metadata handle expected by CameraStream::getMetadata.
class CameraImageBuffer final {
public:
    CameraImageBuffer() = default;
    ~CameraImageBuffer();
    CameraImageBuffer(const CameraImageBuffer&) = delete;
    CameraImageBuffer& operator=(const CameraImageBuffer&) = delete;

    static int Create(uint32_t id, uint32_t width, uint32_t height,
                      uint16_t format, CameraImageBuffer*& output);
    int Copy(const CameraPixelPlane& source);
    const native_handle* MetadataHandle() const { return metadata_handle_; }
    const native_handle* GraphicsHandle() const { return graphics_handle_; }
    uint32_t Width() const { return width_; }
    uint32_t Height() const { return height_; }
    uint32_t Stride() const { return stride_; }
    uint16_t Format() const { return format_; }

private:
    void* object_ = nullptr;
    void* library_ = nullptr;
    uint8_t* pixels_ = nullptr;
    size_t extent_ = 0;
    uint32_t width_ = 0;
    uint32_t height_ = 0;
    uint32_t stride_ = 0;
    uint16_t format_ = 0;
    const native_handle* metadata_handle_ = nullptr;
    const native_handle* graphics_handle_ = nullptr;
};

// Splits S1154 QVR's side-by-side or stacked 1280x480 / 640x960 Y8 image
// into two 640x480 planes. Source stride is the composite frame width.
int SplitVrxGrayPair(const uint8_t* pixels, uint32_t bytes, uint32_t width,
                     uint32_t height, bool horizontal, uint32_t eye_width,
                     uint32_t eye_height, CameraPixelPlane(&planes)[2]);
}  // namespace vrx
