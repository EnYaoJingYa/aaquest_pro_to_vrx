#pragma once
#include <cstdint>

namespace vrx {
// Both processes use CLOCK_MONOTONIC milliseconds. Neither the service
// dump clock nor an old heartbeat can establish a current producer fault.
constexpr uint64_t IotFaultEpoch(uint64_t since, uint64_t pulse, uint64_t now) {
    return since && since <= pulse && pulse <= now && now - pulse <= 2500 ? since : 0;
}

// Owned by the pose loop. Never reuse a measurement captured before the
// current spatial reference was observed, even with a new prediction time.
struct ControllerReference {
    uint64_t epoch = 0, resume_ns = 0;
    bool Update(uint64_t current, uint64_t now_ns) {
        if (epoch == current) return false;
        epoch = current;
        resume_ns = now_ns;
        return true;
    }
    bool Blocked() const { return epoch & 1; }
    bool Allows(uint64_t current, int64_t measurement_ns) const {
        return !Blocked() && epoch == current && measurement_ns > 0 &&
            static_cast<uint64_t>(measurement_ns) > resume_ns;
    }
};

// All stamps come from the same TrackingService dump. Do not compare these
// with predicted poses, host time, or QVR's boot clock.
struct TrackingSample {
    uint64_t generation = 0, mount = 0;
    double dump = 0, head = 0;
    int64_t frames = -1, imu = -1;
    bool running = false, valid = false, rotation_only = false;
    uint64_t iot_fault = 0;
};
struct TrackingProgress {
    TrackingSample previous{};
    double since = 0, delivering = 0;
    unsigned consecutive = 0, stalled_inputs = 0;
    bool frozen = false, reported = false;

    // Returns true on a newly confirmed fault. No service control.
    bool Observe(TrackingSample s) {
        const auto stalled = stalled_inputs;
        stalled_inputs = 0;
        const auto p = previous;
        previous = {};
        if (!s.generation || !s.mount || !s.running || (!s.valid && !s.rotation_only) ||
            !(s.head > 0 && s.dump > 0 && s.dump < 1e10 && s.head < 1e10)) {
            consecutive = 0;
            return false;
        }
        // TrackingService can keep publishing fresh rotations after losing
        // both position bits. Do not register hands against its old origin.
        if (s.rotation_only) frozen = true;
        previous = s;
        if (p.rotation_only != s.rotation_only || p.generation != s.generation || p.mount != s.mount ||
            !(s.dump > p.dump && s.dump - p.dump <= 6) || s.head < p.head ||
            s.frames < p.frames || s.imu < p.imu) {
            reported = false;
            since = delivering = s.dump;
            consecutive = 0;
            return false;
        }
        if (s.rotation_only) {
            // A missing/zero frame counter alone says nothing about startup.
            // Require corroboration from the same exhausted IOT producer
            // across the entire observation window. Once a frame was seen,
            // the consumer's own unchanged positive counter is sufficient.
            const bool failed_start = s.frames <= 0 && s.iot_fault &&
                s.iot_fault == p.iot_fault;
            if ((!failed_start && p.frames <= 0) || s.frames != p.frames || p.imu < 0 ||
                s.imu <= p.imu || s.head <= p.head || s.head > s.dump + 0.1 ||
                s.dump - s.head > 0.5) {
                consecutive = 0;
                delivering = s.dump;
                return false;
            }
            if (++consecutive < 5 || s.dump - delivering < 10 ||
                reported) return false;
            reported = true;
            return true;
        }
        if (s.head > p.head) {
            // A new service may initially expose a cached valid position.
            // Wait for a current sample before registering either hand.
            if (s.head <= s.dump + 0.1 && s.dump - s.head <= 0.5) frozen = false;
            reported = false;
            since = delivering = s.dump;
            consecutive = 0;
            return false;
        }
        if (s.dump - since >= 3) frozen = true;
        // A dead input path can leave the *last* head marked valid 6DOF.
        // Confirm both counters had real history, then stopped together
        // while dump time continued. Never act on an isolated slow sensor.
        if (p.frames > 0 && p.imu > 0 && s.frames == p.frames && s.imu == p.imu) {
            consecutive = 0;
            if (!stalled) delivering = p.dump;
            stalled_inputs = stalled + 1;
            if (stalled_inputs < 5 || s.dump - delivering < 10 ||
                s.dump - s.head < 10 || reported) return false;
            reported = true;
            return true;
        }
        if (stalled) {
            consecutive = 0;
            delivering = p.dump;
        }
        if (p.frames < 0 || p.imu < 0 || s.frames <= p.frames || s.imu <= p.imu) {
            consecutive = 0;
            delivering = s.dump;
            return false;
        }
        if (++consecutive < 3 || s.dump - delivering < 6 || !frozen ||
            reported) return false;
        reported = true;
        return true;
    }
};
}  // namespace vrx
