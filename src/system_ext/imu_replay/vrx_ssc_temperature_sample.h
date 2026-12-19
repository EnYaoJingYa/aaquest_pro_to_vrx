#pragma once

#include <cstddef>
#include <cstdint>
#include <array>

namespace vrx {
constexpr char ssc_temperature_socket_name[] = "vrx_imu_temperature";
constexpr char ssc_temperature_socket_path[] = "/dev/socket/vrx_imu_temperature";

struct SscTemperatureSample {
    uint64_t ssc_ticks;
    uint64_t received_monotonic_ns;
    float celsius;
    uint32_t reserved = 0;
};
static_assert(sizeof(SscTemperatureSample) == 24);
static_assert(offsetof(SscTemperatureSample, celsius) == 16);

// Retain the two newest distinct physical samples, newest first. Binder
// replies can be delayed and need not arrive in capture-time order.
inline void InsertSscTemperatureSample(std::array<SscTemperatureSample, 2>& samples,
                                       const SscTemperatureSample& received) noexcept {
    if (!received.ssc_ticks || received.ssc_ticks == samples[0].ssc_ticks ||
            received.ssc_ticks == samples[1].ssc_ticks) return;
    if (received.ssc_ticks > samples[0].ssc_ticks) {
        samples[1] = samples[0];
        samples[0] = received;
    } else if (received.ssc_ticks > samples[1].ssc_ticks) {
        samples[1] = received;
    }
}
} // namespace vrx
