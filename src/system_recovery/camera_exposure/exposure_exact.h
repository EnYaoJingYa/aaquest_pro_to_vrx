#pragma once
#include <algorithm>
#include <array>
#include <cerrno>
#include <cmath>
#include <cstdint>
#include <limits>
#include <span>
namespace vrx {
struct MetaExposureGainPair { double duration; double gain; };
struct MetaExposureGainRequest {
    uint32_t count;
    std::array<MetaExposureGainPair, 10> cameras;
};
struct QvrNativeExposureGain { uint64_t exposure; int32_t gain; };
namespace {
constexpr double kVrx1154UnityGainIso = 100.0;
int EncodeVrx1154IotExposure(const MetaExposureGainRequest& request,
                             std::span<QvrNativeExposureGain> output) {
    std::array<QvrNativeExposureGain, 2> native{};
    if (output.size() != native.size() || request.count != native.size() * 2) return -EINVAL;
    for (size_t i = 0; i < native.size(); ++i) {
        for (size_t eye = 0; eye < 2; ++eye) {
            const auto& requested = request.cameras[2 * i + eye];
            const double exposure_ns = std::round(requested.duration * 1e9);
            const double sensitivity_iso = std::round(requested.gain * kVrx1154UnityGainIso);
            if (!std::isfinite(exposure_ns) || exposure_ns < 1 ||
                    exposure_ns > std::numeric_limits<uint32_t>::max() ||
                    !std::isfinite(sensitivity_iso) || sensitivity_iso < 1 ||
                    sensitivity_iso > std::numeric_limits<int32_t>::max()) return -ERANGE;
            const QvrNativeExposureGain setting{static_cast<uint64_t>(exposure_ns),
                                                static_cast<int32_t>(sensitivity_iso)};
            // This SDK entry accepts one control for the native stereo
            // device. Reject requests that would need per-lens controls.
            if (eye && (setting.exposure != native[i].exposure ||
                        setting.gain != native[i].gain)) return -ENOTSUP;
            native[i] = setting;
        }
    }
    std::copy(native.begin(), native.end(), output.begin());
    return 0;
}

}
}
