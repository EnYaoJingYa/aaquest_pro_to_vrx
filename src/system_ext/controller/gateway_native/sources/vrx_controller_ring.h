#pragma once
#include <array>
#include <cerrno>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstring>

namespace vrx {
// 1154 Nordic HAL writer at 0x79b4 / 0x7a88, libprediction feedImu at
// 0x14b8..0x16c0. Keep native axes and the timestamp passed to SCTRL_CLI.
// The low byte belongs to the factory format, not an independent clock.
struct NordicImuSample {
    std::array<float, 4> rotation_xyzw;
    std::array<float, 3> gyro;
    std::array<float, 3> acceleration;
    uint64_t stamp_ns;
    uint32_t buttons = 0;
    float stick_x = 0, stick_y = 0;
    uint8_t unused_3c[24]{};
    float squeeze = 0, trigger = 0;
    uint8_t unused_5c[24]{};
    uint32_t touches = 0;
};
static_assert(sizeof(NordicImuSample) == 0x78 &&
              offsetof(NordicImuSample, stamp_ns) == 40 &&
              offsetof(NordicImuSample, buttons) == 0x30 &&
              offsetof(NordicImuSample, stick_x) == 0x34 &&
              offsetof(NordicImuSample, squeeze) == 0x54 &&
              offsetof(NordicImuSample, touches) == 0x74);

class NordicCursor {
public:
    static constexpr int capacity = 1000;
    static constexpr int stride = 256;
    static constexpr int bytes = 8 + 2 * capacity * stride;

    // Consume one new record per call. Never replay a stale sample on open,
    // on an observed disconnect, or after a stalled consumer misses a lap.
    int Read(const void* memory, size_t length, unsigned hand, uint64_t now_ns,
             NordicImuSample& result) {
        if (!memory || length != bytes || hand > 1 ||
                reinterpret_cast<uintptr_t>(memory) % 8) return -EINVAL;
        const auto* head = static_cast<const int32_t*>(memory) + hand;
        const int published = __atomic_load_n(head, __ATOMIC_ACQUIRE);
        if (published < 0 || published >= capacity) {
            last_ = -1;
            stamp_ = 0;
            return published == -1 ? -ENOTCONN : -EPROTO;
        }
        if (last_ == -1 || now_ns < poll_ || now_ns - poll_ > 250000000ULL) {
            poll_ = now_ns;
            last_ = published;
            stamp_ = 0;
            return 0;
        }
        poll_ = now_ns;
        if (last_ == published) return 0;
        const int next = (last_ + 1) % capacity;
        const auto* entry = static_cast<const uint8_t*>(memory) + 8 +
                            (hand * capacity + next) * stride;
        NordicImuSample sample;
        std::memcpy(&sample, entry, sizeof(sample));
        __atomic_thread_fence(__ATOMIC_ACQUIRE);
        if (published != __atomic_load_n(head, __ATOMIC_ACQUIRE)) return -EAGAIN;
        last_ = next;
        if (!sample.stamp_ns || sample.stamp_ns <= stamp_) return -ESTALE;
        float norm = 0;
        for (float x : sample.rotation_xyzw) norm += x*x;
        if (!(norm > 0.98f && norm < 1.02f)) return -EBADMSG;
        for (float x : sample.gyro) if (!std::isfinite(x)) return -EBADMSG;
        for (float x : sample.acceleration) if (!std::isfinite(x)) return -EBADMSG;
        stamp_ = sample.stamp_ns;
        result = sample;
        return 1;
    }

private:
    int last_ = -1;
    uint64_t poll_ = 0;
    uint64_t stamp_ = 0;
};
} // namespace vrx
