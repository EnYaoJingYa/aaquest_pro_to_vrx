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

// S1154 HandShankServiceHelper nativePerformHapticFeedback (0x14500).
// The OEM plugin selects 200 Hz when the caller gives no frequency. Its JNI
// truncates both floats BEFORE multiplication. Keep the original radio word.
inline int EncodeNordicPulse(unsigned hand, int64_t ns, float hz, float amplitude, uint32_t& word) {
    if (hand > 1 || ns <= 0 || !std::isfinite(hz) || hz < 0 || hz > 255 ||
        !(amplitude > 0 && amplitude <= 1)) return -EINVAL;
    const auto frequency = static_cast<uint32_t>(hz > 0 ? hz : 200.f);
    auto ticks = std::min<uint32_t>(32, static_cast<uint32_t>(
            static_cast<float>(std::min<int64_t>(ns, 3200000000LL) * 1e-9) * 10.f));
    if (!ticks) return -ERANGE;
    word = 0x82000004u | hand | (ticks << 3) | (frequency * 0xf00u)
           | (static_cast<uint32_t>(amplitude) * 0xf000u);
    return 0;
}

} // namespace vrx
