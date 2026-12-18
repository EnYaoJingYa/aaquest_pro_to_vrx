#pragma once

#include <cstdint>

namespace vrx {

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

// Read static metadata from VRX's legacy camera provider. This does not open
// a capture session or alter the vendor device state.
int ReadVrxTrackingCameraLimits(NativeCameraLimits (&output)[4]);
int ReadVrxColorCameraLimits(NativeCameraLimits (&output)[2]);

} // namespace vrx
