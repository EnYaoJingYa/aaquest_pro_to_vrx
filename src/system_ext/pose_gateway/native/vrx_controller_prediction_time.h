#pragma once

#include <cstdint>

namespace vrx {

inline constexpr int32_t kS1154ImuBytes = 512008;

// S1154 getPoseWithPrediction (0x1e50..0x1e90) reads this byte from
// the first shared mapping for BOTH hands. Its table at 0x5b90 shifts
// the SCTRL query by -11 or -22 ms after converting to CLOCK_BOOTTIME.
// Only invert that API convention. The observation and wire times stay
// in CLOCK_MONOTONIC and the IMU horizon remains under SCTRL's control.
inline uint64_t PredictorRequestNs(const uint8_t* imu, uint64_t target_ns) {
    constexpr uint32_t mode_offset = 0x3e888;
    static_assert(mode_offset < kS1154ImuBytes);
    if (!imu || !target_ns) return 0;
    const auto mode = __atomic_load_n(imu + mode_offset, __ATOMIC_ACQUIRE);
    const uint64_t lag = mode == 1 ? 22'000'000 : 11'000'000;
    return target_ns <= INT64_MAX - lag ? target_ns + lag : 0;
}

}  // namespace vrx
