#include "vrx_meta_image_buffer.h"

#include <android/hardware_buffer.h>
#include <algorithm>
#include <atomic>
#include <cerrno>
#include <cstring>
#include <dlfcn.h>
#include <limits>

extern "C" void VrxCallOriginalImageBufferFactory(void* factory, void** output, uint32_t id,
    uint32_t width, uint32_t height, uint32_t format, uint64_t usage, const void* optional_window);

namespace vrx {
namespace {
constexpr const char* factory_name = "_ZN3OVR7Sensors11ImageBuffer6CreateEjjjN5OSSDK7Sensors2v311PixelFormatEmNSt3__18optionalINS0_11ImageWindowEEE";

struct OriginalLibrary {
    void* handle;
    ~OriginalLibrary() { if (handle) dlclose(handle); }
};

template <typename T> T Read(const void* object, size_t offset) {
    T value;
    std::memcpy(&value, static_cast<const std::byte*>(object) + offset, sizeof(value));
    return value;
}

template <typename Result> Result CallSlot(void* object, size_t offset) {
    const auto table = Read<const std::byte*>(object, 0);
    const auto method = Read<Result (*)(void*)>(table, offset);
    return method(object);
}

bool Overlap(const uint8_t* a, size_t a_size, const uint8_t* b, size_t b_size) {
    const auto left = reinterpret_cast<uintptr_t>(a);
    const auto right = reinterpret_cast<uintptr_t>(b);
    // Differences avoid wrapping either end pointer.
    return left <= right ? right - left < a_size : left - right < b_size;
}
} // namespace

int MetaImageBuffer::Create(uint32_t id, uint32_t width, uint32_t height, uint16_t format,
                          std::unique_ptr<MetaImageBuffer>& output) {
    // The Y8 GraphicBuffer allocator requires sixteen-pixel width alignment
    // and even height. Reject invalid dimensions before its fatal failure path.
    if (!width || !height || width % 16 || height % 2 ||
        width > 8192 || height > 8192 || (format != 1 && format != 12)) return -EINVAL;
    return Allocate(id, width, height, format, output);
}

int MetaImageBuffer::CreateColor(uint32_t id, uint32_t width, uint32_t height,
                                 std::unique_ptr<MetaImageBuffer>& output) {
    if (!width || !height || width > 8192 || height > 8192 || (width | height) % 2) return -EINVAL;
    // v74 libimagebuffer 0x3134, 0x3b54 and libmrengine 0x51f910.
    // Format 3 preserves the allocator's Cb and Cr offsets unchanged.
    return Allocate(id, width, height, 3, output);
}

int MetaImageBuffer::Allocate(uint32_t id, uint32_t width, uint32_t height, uint16_t format,
                             std::unique_ptr<MetaImageBuffer>& output) {
    const bool color = format == 3;
    auto library = std::make_shared<OriginalLibrary>();
    library->handle = dlopen("libimagebuffer.so", RTLD_NOW | RTLD_LOCAL);
    if (!library->handle) return -ENOENT;
    void* factory = dlsym(library->handle, factory_name);
    const auto native_buffer = reinterpret_cast<const void* (*)(const void*)>(
        dlsym(library->handle, "_ZNK7android13GraphicBuffer15getNativeBufferEv"));
    if (!factory || !native_buffer) return -EPROTONOSUPPORT;
    // Original factory only reads the optional's engaged byte at +20 here.
    // Disengaged storage is passed by address according to its verified ABI.
    alignas(4) const std::byte no_window[24]{};
    void* original = nullptr;
    constexpr uint64_t cpu_read_write_often = 0x33;
    constexpr uint64_t color_gpu_usage =
        cpu_read_write_often | AHARDWAREBUFFER_USAGE_GPU_SAMPLED_IMAGE |
        AHARDWAREBUFFER_USAGE_GPU_FRAMEBUFFER;
    VrxCallOriginalImageBufferFactory(factory, &original, id, width, height, format,
                                      color ? color_gpu_usage : cpu_read_write_often,
                                      no_window);
    if (!original) return -ENOMEM;
    std::shared_ptr<void> owner(original, [library](void* value) {
        CallSlot<void>(value, 8);
        (void)library; // Keep the original destructor's module loaded until it returns.
    });
    auto candidate = std::unique_ptr<MetaImageBuffer>(new MetaImageBuffer);
    candidate->object_ = MetaImageBufferRef(owner, static_cast<OVR::Sensors::ImageBuffer*>(original));
    const auto metadata = Read<const void*>(original, 0x10);
    if (!metadata || Read<uint32_t>(metadata, 0) != id ||
        Read<uint32_t>(metadata, 8) != width || Read<uint32_t>(metadata, 12) != height ||
        Read<uint16_t>(metadata, 0x10) != format || CallSlot<bool>(original, 0x20) != color) return -EPROTO;
    const uint32_t window_width = Read<uint32_t>(metadata, 0x40);
    const uint32_t window_height = Read<uint32_t>(metadata, 0x44);
    const uint32_t stride = Read<uint32_t>(metadata, 0x48);
    const uint32_t offset = Read<uint32_t>(metadata, 0x4c);
    const uint64_t allocation = Read<uint64_t>(metadata, 0x20);
    const uint64_t extent = uint64_t{height - 1} * stride + width;
    if (window_width != width || window_height != height || stride < width ||
        Read<uint16_t>(metadata, 0x50) != format || offset > allocation ||
        extent > allocation - offset || extent > std::numeric_limits<ptrdiff_t>::max()) return -EPROTO;
    auto* base = CallSlot<uint8_t*>(original, 0x10);
    auto* window = CallSlot<uint8_t*>(original, 0x18);
    if (!base || !window || window != base + offset || !Read<const void*>(original, 0x28)) return -EPROTO;
    const auto graphic_buffer = Read<const void*>(original, 0x58);
    const auto native = graphic_buffer ? native_buffer(graphic_buffer) : nullptr;
    const auto graphics_handle = native ? Read<const native_handle*>(native, 0x60) : nullptr;
    if (!graphics_handle) return -EPROTO;
    if (color) {
        // The factory has already called lockYCbCr. Its android_ycbcr at
        // +0x68 must agree with the exported metadata used by the peer.
        if (offset || Read<uint64_t>(original, 0x80) != stride ||
                Read<uint32_t>(metadata, 0x34) != stride ||
                Read<uint64_t>(original, 0x88) != Read<uint32_t>(metadata, 0x38) ||
                Read<uint64_t>(original, 0x90) != Read<uint32_t>(metadata, 0x3c)) return -EPROTO;
        candidate->color_ = {base, Read<uint8_t*>(original, 0x70), Read<uint8_t*>(original, 0x78),
            stride, Read<uint32_t>(metadata, 0x38), Read<uint32_t>(metadata, 0x3c),
            width, height, allocation};
        const int checked = CheckYuv420(candidate->color_);
        if (checked) return checked;
        if (reinterpret_cast<uintptr_t>(candidate->color_.cb) - reinterpret_cast<uintptr_t>(base) !=
                    Read<uint32_t>(metadata, 0x2c) ||
                reinterpret_cast<uintptr_t>(candidate->color_.cr) - reinterpret_cast<uintptr_t>(base) !=
                    Read<uint32_t>(metadata, 0x30)) return -EPROTO;
    }
    candidate->pixels_ = window;
    candidate->extent_ = static_cast<size_t>(extent);
    candidate->width_ = width;
    candidate->height_ = height;
    candidate->stride_ = stride;
    candidate->format_ = format;
    candidate->graphics_handle_ = graphics_handle;
    candidate->window_buffer_ = native;
    output = std::move(candidate);
    return 0;
}

int MetaImageBuffer::CanCopyFrom(const QvrCameraPlane& source) const {
    if (color_.y) return -ENOTSUP;
    if (!object_ || !source.pixels.data() || source.pixels.size() <= 0 || source.stride < width_ ||
        static_cast<uint64_t>(source.pixels.size()) < uint64_t{height_ - 1} * source.stride + width_ ||
        Overlap(source.pixels.data(), source.pixels.size(), pixels_, extent_)) return -EINVAL;
    return 0;
}

int MetaImageBuffer::CopyFrom(const QvrCameraPlane& source) {
    const int valid = CanCopyFrom(source);
    if (valid != 0) return valid;
    for (uint32_t row = 0; row < height_; ++row) {
        std::copy_n(source.pixels.data() + size_t{row} * source.stride, width_,
                    pixels_ + size_t{row} * stride_);
    }
    // CPU-only producer. Cross-process publication still needs the original
    // frame/FMQ notification; this fence does not claim GPU cache ownership.
    std::atomic_thread_fence(std::memory_order_release);
    return 0;
}

const native_handle* MetaImageBuffer::SharedMetadataHandle() const {
    return object_ ? Read<const native_handle*>(object_.get(), 0x28) : nullptr;
}

int CopyQvrToMetaStereo(const QvrCameraFrame& frame, const QvrCameraLayout& layout,
    const QvrCameraCalibration& sensor, MetaImageBuffer& first, MetaImageBuffer& second) {
    if (first.Width() != sensor.width || first.Height() != sensor.height ||
        second.Width() != sensor.width || second.Height() != sensor.height ||
        first.Original() == second.Original()) return -EINVAL;
    std::array<QvrCameraPlane, 2> planes;
    const int split = SplitQvrCameraY8(frame, layout, sensor, planes);
    if (split != 0) return split;
    // Validate both planes before touching either destination.
    const int first_valid = first.CanCopyFrom(planes[0]);
    if (first_valid != 0) return first_valid;
    const int second_valid = second.CanCopyFrom(planes[1]);
    if (second_valid != 0) return second_valid;
    const int copied = first.CopyFrom(planes[0]);
    return copied == 0 ? second.CopyFrom(planes[1]) : copied;
}
} // namespace vrx
