#pragma once

#include <algorithm>
#include <cerrno>
#include <cstdint>
#include <ctime>
#include <optional>

namespace vrx {

constexpr uint64_t sensor_clock_bracket_max_ns = 50000;

inline int ReadSensorClockNs(clockid_t clock, uint64_t& value) noexcept {
    timespec now{};
    if (clock_gettime(clock, &now) != 0) return -errno;
    value = static_cast<uint64_t>(now.tv_sec) * 1000000000u + now.tv_nsec;
    return 0;
}

#if defined(__aarch64__)
inline constexpr uint64_t vrx_qtimer_frequency_hz = 19'200'000;

inline int ReadVrxQTimer(uint64_t& counter) noexcept {
    uint64_t frequency;
    __asm__ volatile("isb; mrs %0, cntvct_el0; mrs %1, cntfrq_el0"
                     : "=r"(counter), "=r"(frequency) :: "memory");
    return frequency == vrx_qtimer_frequency_hz ? 0 : -ENOTSUP;
}

inline uint64_t VrxQTimerNanoseconds(uint64_t counter) noexcept {
    return static_cast<uint64_t>(
        static_cast<__uint128_t>(counter) * 1'000'000'000 / vrx_qtimer_frequency_hz);
}
#endif

struct SensorClockOffset {
    uint64_t lower_ns;
    uint64_t upper_ns;

    int ToMonotonic(uint64_t capture_boottime_ns, uint64_t& output) const noexcept {
        const uint64_t offset = lower_ns + (upper_ns - lower_ns) / 2;
        if (capture_boottime_ns <= offset) return -ESTALE;
        output = capture_boottime_ns - offset;
        return 0;
    }
};

inline int GetSensorClockOffset(uint64_t before, uint64_t boot, uint64_t after,
                                SensorClockOffset& output) noexcept {
    if (!before || boot < before || after < before) return -ENODATA;
    if (after - before > sensor_clock_bracket_max_ns) return -EAGAIN;
    output = {.lower_ns = boot > after ? boot - after : 0, .upper_ns = boot - before};
    return 0;
}

// The VRX capture sources already map to CLOCK_MONOTONIC. In the v74
// host-clock mode, tracking and processing describe the same capture instant.
// Arrival remains independently measured and must follow that instant.
inline int MetaTrackingTimeFromHostCapture(uint64_t capture, uint64_t arrival,
                                           uint64_t& tracking) noexcept {
    if (!capture || !arrival) return -ENODATA;
    if (capture > arrival) return -ESTALE;
    tracking = capture;
    return 0;
}

// Align a frame to another sensor while remaining in the same clock domain.
// A positive device-minus-camera offset advances the camera time.
inline int AlignCameraCaptureTime(uint64_t capture, uint64_t arrival, int64_t offset,
                                  uint64_t& aligned) noexcept {
    if (!capture || !arrival) return -ENODATA;
    if (capture > arrival) return -ESTALE;
    if (offset >= 0) {
        const auto advance = static_cast<uint64_t>(offset);
        if (advance > arrival - capture) return -ESTALE;
        aligned = capture + advance;
    } else {
        const auto delay = static_cast<uint64_t>(-(offset + 1)) + 1;
        if (delay >= capture) return -ESTALE;
        aligned = capture - delay;
    }
    return 0;
}

class SensorBootClock {
public:
    // BOOTTIME minus MONOTONIC is constant within an awake epoch and can
    // only increase at suspend. Preserve all compatible observations so a
    // wider read bracket cannot obscure a subsequent clock step.
    int Observe(uint64_t boot, uint64_t after, const SensorClockOffset& offset) noexcept {
        if (epoch_) {
            const auto lower = std::max(epoch_->lower_ns, offset.lower_ns);
            const auto upper = std::min(epoch_->upper_ns, offset.upper_ns);
            if (after <= last_observation_)
                return lower <= upper ? 0 : -ESTALE;
            if (lower <= upper) {
                epoch_ = SensorClockOffset{lower, upper};
                last_observation_ = after;
                return 0;
            }
            if (offset.upper_ns < epoch_->lower_ns) return -ESTALE;
            discard_through_ = boot;
        }
        epoch_ = offset;
        last_observation_ = after;
        return 0;
    }

    int ToMonotonic(uint64_t capture_boottime_ns, uint64_t& output) const noexcept {
        if (!epoch_) return -ENODATA;
        if (capture_boottime_ns <= discard_through_) return -ESTALE;
        return epoch_->ToMonotonic(capture_boottime_ns, output);
    }

    uint64_t DiscardThrough() const noexcept { return discard_through_; }

private:
    std::optional<SensorClockOffset> epoch_;
    uint64_t last_observation_ = 0;
    uint64_t discard_through_ = 0;
};

} // namespace vrx
