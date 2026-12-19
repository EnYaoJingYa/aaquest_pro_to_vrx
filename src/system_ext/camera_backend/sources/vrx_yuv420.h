#pragma once

#include <array>
#include <atomic>
#include <cerrno>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <thread>

namespace vrx {

// Addresses and byte strides supplied by the allocator. The two chroma
// channels may be interleaved in either order or stored in separate planes.
struct VrxYuv420 {
    uint8_t* y;
    uint8_t* cb;
    uint8_t* cr;
    uint32_t y_stride;
    uint32_t c_stride;
    uint32_t c_step;
    uint32_t width;
    uint32_t height;
    uint64_t allocation;
};

inline int CheckYuv420(const VrxYuv420& v) noexcept {
    if (!v.y || !v.cb || !v.cr || !v.width || !v.height || v.width > 8192 || v.height > 8192 ||
            (v.width | v.height) % 2 || v.y_stride < v.width || (v.c_step != 1 && v.c_step != 2) ||
            v.c_stride < v.width / 2 * v.c_step || !v.allocation) return -EINVAL;
    const auto y = reinterpret_cast<uintptr_t>(v.y);
    const auto cb = reinterpret_cast<uintptr_t>(v.cb);
    const auto cr = reinterpret_cast<uintptr_t>(v.cr);
    const uint64_t y_bytes = uint64_t{v.height - 1} * v.y_stride + v.width;
    const uint64_t c_bytes = uint64_t{v.height / 2 - 1} * v.c_stride + (v.width / 2 - 1) * v.c_step + 1;
    if (v.allocation > UINTPTR_MAX - y || v.allocation < y_bytes || v.allocation < c_bytes ||
            cb < y + y_bytes || cr < y + y_bytes ||
            cb - y > v.allocation - c_bytes || cr - y > v.allocation - c_bytes) return -ERANGE;
    const auto separation = cb > cr ? cb - cr : cr - cb;
    if (v.c_step == 2 ? separation != 1 || v.c_stride % 2 : separation < c_bytes) return -EPROTO;
    return 0;
}

inline bool YuvOverlaps(const VrxYuv420& a, const VrxYuv420& b) noexcept {
    const auto first = reinterpret_cast<uintptr_t>(a.y);
    const auto second = reinterpret_cast<uintptr_t>(b.y);
    return first <= second ? second - first < a.allocation : first - second < b.allocation;
}

// Validate both eyes before the first write. No padding or vendor metadata
// is copied into the consumer's allocation.
inline int ValidateYuvStereo(const VrxYuv420 (&src)[2],
                             const VrxYuv420 (&dst)[2]) noexcept {
    if (src[0].width != src[1].width || src[0].height != src[1].height) return -EINVAL;
    for (unsigned i = 0; i < 2; ++i) {
        const int input = CheckYuv420(src[i]);
        if (input) return input;
        const int output = CheckYuv420(dst[i]);
        if (output) return output;
        if (src[i].width != dst[i].width || src[i].height != dst[i].height ||
                YuvOverlaps(src[i], dst[0]) || YuvOverlaps(src[i], dst[1])) return -EINVAL;
    }
    if (YuvOverlaps(src[0], src[1]) || YuvOverlaps(dst[0], dst[1])) return -EINVAL;
    return 0;
}

inline int CopyYuvStereo(const VrxYuv420 (&src)[2], const VrxYuv420 (&dst)[2]) noexcept {
    const int valid = ValidateYuvStereo(src, dst);
    if (valid) return valid;
    for (unsigned i = 0; i < 2; ++i) {
        const auto& s = src[i];
        const auto& d = dst[i];
        for (size_t row = 0; row < s.height; ++row)
            std::memcpy(d.y + row * d.y_stride, s.y + row * s.y_stride, s.width);
        for (size_t row = 0; row < s.height / 2; ++row) {
            const size_t a = row * s.c_stride, b = row * d.c_stride;
            if (s.c_step == 1 && d.c_step == 1) {
                std::memcpy(d.cb + b, s.cb + a, s.width / 2);
                std::memcpy(d.cr + b, s.cr + a, s.width / 2);
            } else if (s.c_step == 2 && d.c_step == 2 && (s.cb < s.cr) == (d.cb < d.cr)) {
                std::memcpy((d.cb < d.cr ? d.cb : d.cr) + b,
                            (s.cb < s.cr ? s.cb : s.cr) + a, s.width);
            } else {
                for (size_t x = 0; x < s.width / 2; ++x) {
                    d.cb[b + x * d.c_step] = s.cb[a + x * s.c_step];
                    d.cr[b + x * d.c_step] = s.cr[a + x * s.c_step];
                }
            }
        }
    }
    return 0;
}

inline void CopyYuvBand(const VrxYuv420& s, const VrxYuv420& d,
                        unsigned part, unsigned parts) noexcept {
    const uint32_t y_begin = uint64_t{s.height} * part / parts;
    const uint32_t y_end = uint64_t{s.height} * (part + 1) / parts;
    for (uint32_t row = y_begin; row < y_end; ++row) {
        std::memcpy(d.y + size_t{row} * d.y_stride,
                    s.y + size_t{row} * s.y_stride, s.width);
    }
    const uint32_t c_height = s.height / 2;
    const uint32_t c_begin = uint64_t{c_height} * part / parts;
    const uint32_t c_end = uint64_t{c_height} * (part + 1) / parts;
    for (uint32_t row = c_begin; row < c_end; ++row) {
        const size_t a = size_t{row} * s.c_stride;
        const size_t b = size_t{row} * d.c_stride;
        if (s.c_step == 1 && d.c_step == 1) {
            std::memcpy(d.cb + b, s.cb + a, s.width / 2);
            std::memcpy(d.cr + b, s.cr + a, s.width / 2);
        } else if (s.c_step == 2 && d.c_step == 2 &&
                   (s.cb < s.cr) == (d.cb < d.cr)) {
            std::memcpy((d.cb < d.cr ? d.cb : d.cr) + b,
                        (s.cb < s.cr ? s.cb : s.cr) + a, s.width);
        } else {
            for (size_t x = 0; x < s.width / 2; ++x) {
                d.cb[b + x * d.c_step] = s.cb[a + x * s.c_step];
                d.cr[b + x * d.c_step] = s.cr[a + x * s.c_step];
            }
        }
    }
}

// The native RGB source is 18 MB per stereo pair. The single-threaded copy
// exceeded the QXR 90 Hz frame lease window by ~6x, so split both eyes into
// disjoint row bands while retaining the complete serial validation above.
inline int CopyYuvStereoParallel(const VrxYuv420 (&src)[2],
                                 const VrxYuv420 (&dst)[2]) noexcept {
    const int valid = ValidateYuvStereo(src, dst);
    if (valid) return valid;
    constexpr unsigned parts_per_eye = 8;
    constexpr unsigned task_count = parts_per_eye * 2;
    std::array<std::thread, task_count> workers{};
    unsigned started = 0;
    try {
        for (unsigned task = 0; task < task_count; ++task) {
            const unsigned eye = task / parts_per_eye;
            const unsigned part = task % parts_per_eye;
            workers[started++] = std::thread([&src, &dst, eye, part] {
                CopyYuvBand(src[eye], dst[eye], part, parts_per_eye);
            });
        }
    } catch (...) {
        for (unsigned i = 0; i < started; ++i) {
            if (workers[i].joinable()) workers[i].join();
        }
        return CopyYuvStereo(src, dst);
    }
    for (auto& worker : workers) worker.join();
    std::atomic_thread_fence(std::memory_order_release);
    return 0;
}
} // namespace vrx
