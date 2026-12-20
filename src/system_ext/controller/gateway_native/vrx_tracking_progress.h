#pragma once
#include <cstdint>

namespace vrx {
// All stamps come from the same TrackingService dump. Do not compare these
// with predicted poses, host time, or QVR's boot clock.
struct TrackingSample {
    uint64_t generation = 0, mount = 0;
    double dump = 0, head = 0;
    int64_t frames = -1, imu = -1;
    bool running = false, valid = false;
};
struct TrackingProgress {
    TrackingSample previous{};
    double since = 0, delivering = 0;
    unsigned consecutive = 0;
    bool frozen = false, attempted = false;

    bool Observe(TrackingSample s, bool budget) {
        const auto p = previous;
        previous = {};
        if (!s.generation || !s.mount || !s.running || !s.valid ||
            !(s.head > 0 && s.dump > 0 && s.dump < 1e10 && s.head < 1e10)) {
            consecutive = 0;
            return false;
        }
        previous = s;
        if (p.generation != s.generation || p.mount != s.mount ||
            !(s.dump > p.dump && s.dump - p.dump <= 6) || s.head < p.head ||
            s.frames < p.frames || s.imu < p.imu) {
            since = delivering = s.dump;
            consecutive = 0;
            return false;
        }
        if (s.head > p.head) {
            frozen = false;
            since = delivering = s.dump;
            consecutive = 0;
            return false;
        }
        if (s.dump - since >= 3) frozen = true;
        if (p.frames < 0 || p.imu < 0 || s.frames <= p.frames || s.imu <= p.imu) {
            consecutive = 0;
            delivering = s.dump;
            return false;
        }
        if (++consecutive < 3 || s.dump - delivering < 6 || !frozen ||
            !budget || attempted) return false;
        attempted = true;
        return true;
    }
};
}  // namespace vrx
