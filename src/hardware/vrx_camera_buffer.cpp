#include "vrx_camera_buffer.h"

#include <cutils/native_handle.h>
#include <dlfcn.h>
#include <errno.h>
#include <string.h>

#include <algorithm>
#include <atomic>
#include <limits>

extern "C" void VrxCallImageBufferFactory(
    void* factory, void** output, uint32_t id, uint32_t width, uint32_t height,
    uint32_t format, uint64_t usage, const void* optional_window);

namespace vrx {
namespace {
constexpr char kFactoryName[] =
    "_ZN3OVR7Sensors11ImageBuffer6CreateEjjjN5OSSDK7Sensors2v311PixelFormatEm"
    "NSt3__18optionalINS0_11ImageWindowEEE";
constexpr char kNativeBufferName[] =
    "_ZNK7android13GraphicBuffer15getNativeBufferEv";
constexpr uint64_t kCpuReadWriteOften = 0x33;

template <class T>
T ReadField(const void* object, size_t offset) {
    T value{};
    memcpy(&value, static_cast<const std::byte*>(object) + offset, sizeof(value));
    return value;
}

template <class Result>
Result CallSlot(void* object, size_t offset) {
    const auto* table = ReadField<const std::byte*>(object, 0);
    const auto method = ReadField<Result (*)(void*)>(table, offset);
    return method(object);
}

bool Overlap(const void* a, size_t a_size, const void* b, size_t b_size) {
    const auto left = reinterpret_cast<uintptr_t>(a);
    const auto right = reinterpret_cast<uintptr_t>(b);
    return left <= right ? right - left < a_size : left - right < b_size;
}
}  // namespace

CameraImageBuffer::~CameraImageBuffer() {
    if (object_) CallSlot<void>(object_, 8);
    if (library_) dlclose(library_);
    object_ = nullptr;
    library_ = nullptr;
}

int CameraImageBuffer::Create(uint32_t id, uint32_t width, uint32_t height,
                              uint16_t format, CameraImageBuffer*& output) {
    output = nullptr;
    if (!width || !height || width % 16 || height % 2 || width > 8192 ||
        height > 8192 || (format != 1 && format != 12)) {
        return -EINVAL;
    }
    void* library = dlopen("libimagebuffer.so", RTLD_NOW | RTLD_LOCAL);
    if (!library) return -ENOENT;
    void* factory = dlsym(library, kFactoryName);
    const auto native_buffer =
        reinterpret_cast<const void* (*)(const void*)>(dlsym(library, kNativeBufferName));
    if (!factory || !native_buffer) {
        dlclose(library);
        return -EPROTONOSUPPORT;
    }
    // The original factory reads the optional's engaged byte at +20.
    alignas(4) const std::byte no_window[24]{};
    void* object = nullptr;
    VrxCallImageBufferFactory(factory, &object, id, width, height, format,
                              kCpuReadWriteOften, no_window);
    if (!object) {
        dlclose(library);
        return -ENOMEM;
    }
    auto* candidate = new CameraImageBuffer;
    candidate->object_ = object;
    candidate->library_ = library;
    const auto* metadata = ReadField<const void*>(object, 0x10);
    if (!metadata || ReadField<uint32_t>(metadata, 0) != id ||
        ReadField<uint32_t>(metadata, 8) != width ||
        ReadField<uint32_t>(metadata, 12) != height ||
        ReadField<uint16_t>(metadata, 0x10) != format ||
        CallSlot<bool>(object, 0x20)) {
        delete candidate;
        return -EPROTO;
    }
    const uint32_t window_width = ReadField<uint32_t>(metadata, 0x40);
    const uint32_t window_height = ReadField<uint32_t>(metadata, 0x44);
    const uint32_t stride = ReadField<uint32_t>(metadata, 0x48);
    const uint32_t offset = ReadField<uint32_t>(metadata, 0x4c);
    const uint64_t allocation = ReadField<uint64_t>(metadata, 0x20);
    const uint64_t extent = uint64_t{height - 1} * stride + width;
    if (window_width != width || window_height != height || stride < width ||
        ReadField<uint16_t>(metadata, 0x50) != format || offset > allocation ||
        extent > allocation - offset ||
        extent > std::numeric_limits<ptrdiff_t>::max()) {
        delete candidate;
        return -EPROTO;
    }
    auto* base = CallSlot<uint8_t*>(object, 0x10);
    auto* window = CallSlot<uint8_t*>(object, 0x18);
    if (!base || !window || window != base + offset) {
        delete candidate;
        return -EPROTO;
    }
    const auto* graphic_buffer = ReadField<const void*>(object, 0x58);
    const auto* native = graphic_buffer ? native_buffer(graphic_buffer) : nullptr;
    const auto* graphics_handle =
        native ? ReadField<const native_handle*>(native, 0x60) : nullptr;
    if (!graphics_handle || !ReadField<const void*>(object, 0x28)) {
        delete candidate;
        return -EPROTO;
    }
    candidate->pixels_ = window;
    candidate->extent_ = static_cast<size_t>(extent);
    candidate->width_ = width;
    candidate->height_ = height;
    candidate->stride_ = stride;
    candidate->format_ = format;
    candidate->metadata_handle_ = ReadField<const native_handle*>(object, 0x28);
    candidate->graphics_handle_ = graphics_handle;
    output = candidate;
    return 0;
}

int CameraImageBuffer::Copy(const CameraPixelPlane& source) {
    if (!object_ || !pixels_ || !source.pixels || source.width != width_ ||
        source.height != height_ || source.stride < width_ ||
        Overlap(source.pixels, size_t{source.stride} * source.height, pixels_,
                extent_)) {
        return -EINVAL;
    }
    for (uint32_t row = 0; row < height_; ++row) {
        memcpy(pixels_ + size_t{row} * stride_,
               source.pixels + size_t{row} * source.stride, width_);
    }
    std::atomic_thread_fence(std::memory_order_release);
    return 0;
}

int SplitVrxGrayPair(const uint8_t* pixels, uint32_t bytes, uint32_t width,
                     uint32_t height, bool horizontal, uint32_t eye_width,
                     uint32_t eye_height, CameraPixelPlane(&planes)[2]) {
    planes[0] = {};
    planes[1] = {};
    if (!pixels || !eye_width || !eye_height) return -EINVAL;
    const uint64_t expected_width = uint64_t{eye_width} * (horizontal ? 2 : 1);
    const uint64_t expected_height = uint64_t{eye_height} * (horizontal ? 1 : 2);
    if (width != expected_width || height != expected_height ||
        uint64_t{bytes} != uint64_t{width} * height) {
        return -EPROTO;
    }
    const size_t stride = width;
    const size_t extent = size_t{eye_height - 1} * stride + eye_width;
    const size_t second_offset =
        horizontal ? eye_width : size_t{eye_height} * stride;
    if (uint64_t{second_offset} + extent > bytes) return -EPROTO;
    planes[0] = {pixels, width, eye_width, eye_height};
    planes[1] = {pixels + second_offset, width, eye_width, eye_height};
    return 0;
}
}  // namespace vrx
