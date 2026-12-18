#pragma once
#include "exposure_exact.h"
#include <cstddef>
#include <cstring>
namespace vendor::oculus::hardware::sensors::V1_0 {
struct alignas(8) ExposureGainSettings { std::array<std::byte, 168> bytes; };
}
namespace vrx {
namespace meta=vendor::oculus::hardware::sensors::V1_0;
struct NativeCameraLimits {
    uint64_t min_exposure_ns;
    uint64_t max_exposure_ns;
    uint32_t min_iso;
    uint32_t max_iso;
    // Android HAL rotation in degrees: 0, 90, 180, or 270.
    uint32_t sensor_orientation;
    double pixel_mm = 0;  // Static HAL active sensor size / native pixel array.
    bool offers_noise_profile = false;
    uint32_t max_analog_iso = 0;
    // Camera2's manual sensitivity range stops at the analog ceiling, while
    // QXR auto-exposure can also use the post-raw digital boost. Preserve the
    // native static metadata instead of treating that manual ceiling as the
    // range of measured QXR frames.
    uint32_t max_post_raw_sensitivity_boost = 100;
    uint64_t max_total_iso = 0;
    bool boottime = false;
    bool full_rgb_yuv420 = false;
};
int DecodeMetaExposureGain(const meta::ExposureGainSettings& input, uint32_t expected_sensors,
                          MetaExposureGainRequest& output) noexcept {
    MetaExposureGainRequest decoded{};
    static_assert(sizeof(MetaExposureGainPair) == 16);
    if (!expected_sensors || expected_sensors > decoded.cameras.size()) return -EINVAL;
    std::memcpy(&decoded.count, input.bytes.data(), sizeof(decoded.count));
    if (decoded.count != expected_sensors) return -EINVAL;
    for (uint32_t i = 0; i < decoded.count; ++i) {
        auto& value = decoded.cameras[i];
        std::memcpy(&value, input.bytes.data() + 8 + i * 16, sizeof(value));
        if (!std::isfinite(value.duration) || !std::isfinite(value.gain) ||
                value.duration < 0 || value.gain < 0) return -ERANGE;
    }
    output = decoded;
    return 0;
}

inline int ComposeExposure(const meta::ExposureGainSettings& wire,const std::array<NativeCameraLimits,2>& pairs,std::span<QvrNativeExposureGain> output) { MetaExposureGainRequest decoded{}; int status=DecodeMetaExposureGain(wire,4,decoded); if(status) return status; auto apply = [pairs](const MetaExposureGainRequest& request,
                                                 std::span<QvrNativeExposureGain> output) {
            std::array<QvrNativeExposureGain, 2> native{};
            if (output.size() != native.size()) return -EINVAL;
            const int result = EncodeVrx1154IotExposure(request, native);
            if (result) return result;
            for (size_t i = 0; i < pairs.size(); ++i) {
                const auto& limits = pairs[i];
                const auto& setting = native[i];
                const auto iso = static_cast<uint32_t>(setting.gain);
                if (setting.exposure < limits.min_exposure_ns || setting.exposure > limits.max_exposure_ns ||
                        iso < limits.min_iso || iso > limits.max_iso) return -ERANGE;
            }
            std::copy(native.begin(), native.end(), output.begin());
            return 0;
        }; return apply(decoded,output); }
}
