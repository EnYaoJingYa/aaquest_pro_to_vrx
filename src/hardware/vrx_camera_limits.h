#pragma once

#include <cstdint>

namespace vrx {

// Read-only Camera2 characteristics for the four OV7251 lenses in ERS order:
// trackingA, trackingB, ctrl-trackingA, ctrl-trackingB.
struct CameraHardwareLimits {
    uint64_t min_exposure_ns = 0;
    uint64_t max_exposure_ns = 0;
    uint32_t min_iso = 0;
    uint32_t max_iso = 0;
    double pixel_mm = 0.0;
    bool boottime = false;
};

int ReadTrackingCameraHardwareLimits(CameraHardwareLimits (&output)[4]);
}  // namespace vrx
