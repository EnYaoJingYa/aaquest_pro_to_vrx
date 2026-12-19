#pragma once

#include <cerrno>
#include <cstddef>
#include <cstdint>
#include <array>

namespace vrx {
constexpr char ssc_temperature_socket_name[] = "vrx_imu_temperature";
constexpr char ssc_temperature_socket_path[] = "/dev/socket/vrx_imu_temperature";

// Reobserve only the MONOTONIC/QTimer correlation after preemption.
// A failed bracket must never contribute either half of the accepted pair.
template <class Observe>
constexpr int ObserveSscTemperatureClock(Observe observe, uint64_t max_span_ns,
                                         uint64_t& observed, uint64_t& counter) noexcept {
    for (unsigned attempt = 0; attempt < 3; ++attempt) {
        uint64_t before = 0, ticks = 0, after = 0;
        const int status = observe(before, ticks, after);
        if (status) return status;
        if (after < before) return -EAGAIN;
        if (after - before > max_span_ns) continue;
        observed = before + (after - before) / 2;
        counter = ticks;
        return 0;
    }
    return -EAGAIN;
}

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
