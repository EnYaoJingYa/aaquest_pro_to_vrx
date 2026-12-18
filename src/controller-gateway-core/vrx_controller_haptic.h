#pragma once

#include <algorithm>
#include <cerrno>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <limits>

namespace vrx {

struct ControllerHapticPulse {
    int64_t duration_ns = 0;
    float amplitude = 0;
    bool active = false;
    bool flag = false;
};

inline int DecodeQuestBufferedHaptic(double seconds, const uint8_t* samples,
                                     size_t count, bool flag,
                                     ControllerHapticPulse& output) {
    output = {};
    if (!samples || !count || count > 255 || !std::isfinite(seconds)
            || seconds <= 0 || seconds > 3600) return -EINVAL;
    double energy = 0;
    for (size_t i = 0; i < count; ++i) energy += double(samples[i]) * samples[i];
    const double rms = __builtin_sqrt(energy / count) / 255.0;
    const double requested = seconds * 1e9;
    if (!std::isfinite(rms)
            || requested > static_cast<double>(std::numeric_limits<int64_t>::max()))
        return -ERANGE;
    output.duration_ns = std::max<int64_t>(100000000LL, static_cast<int64_t>(requested));
    output.amplitude = static_cast<float>(rms);
    output.active = rms > 0;
    output.flag = flag;
    return 0;
}

} // namespace vrx
