#pragma once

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

class SensorBootClock {
public:
    // Update only from a newer bracket. Camera callbacks from different
    // streams may be delivered out of order, especially around suspend.
    void Observe(uint64_t boot, uint64_t after, const SensorClockOffset& offset) noexcept {
        if (after <= last_observation_) return;
        if (previous_ && offset.lower_ns > previous_->upper_ns) discard_through_ = boot;
        previous_ = offset;
        last_observation_ = after;
    }

    uint64_t DiscardThrough() const noexcept { return discard_through_; }

private:
    std::optional<SensorClockOffset> previous_;
    uint64_t last_observation_ = 0;
    uint64_t discard_through_ = 0;
};

} // namespace vrx
