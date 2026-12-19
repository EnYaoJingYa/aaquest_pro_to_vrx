#pragma once

#include "vrx_meta_camera_calibration.h"
#include "vrx_meta_color_bridge.h"
#include "vrx_meta_camera_provider.h"
#include "vrx_qxr_color.h"

#include <array>
#include <optional>
#include <vector>

namespace vrx {
// On v74 Syncboss, 1–8 identify concrete transforms. The value 0
// does not describe a physical Y8 orientation.
constexpr bool IsV74PhysicalCameraOrientation(uint32_t orientation) {
    return orientation >= 1 && orientation <= 8;
}

// Physical bindings are explicit: their identity, calibration, frame codec and
// control units must come from the current device, never a donor default.
struct VrxMetaCameraSystem {
    // Explicit legacy calibration key for general platforms. VRX 1154 iot
    // publishes the original per-lens ERS keys of the shared factory document.
    uint32_t calibration_id;
    std::string name;
    MetaCameraCalibrationProfile factory_calibration;
    std::string online_calibration;
    std::vector<std::string> purposes;
    std::vector<meta::FrameType> frame_types;
    MetaCameraEndpointConfig endpoint;
    // V74 orientations for the unrotated Y8 planes in native pair/lens order.
    // Required for the native configuration reader when no explicit reader is supplied.
    std::optional<std::array<uint32_t, 4>> native_y8_orientations;
};

struct VrxMetaColorSystem {
    MetaColorBinding binding{};
    QvrCameraConnection connection;
    std::array<VrxColorNoise, 2> noise{};
    uint64_t tolerance_ns = 0;
    uint32_t buffer_count = 0;
    uint32_t orientation = 0;
};

struct VrxMetaCameraPlatform {
    QvrCameraConnection connection;
    std::vector<VrxMetaCameraSystem> systems;
    std::optional<VrxMetaColorSystem> color;
    // These original getters have no error field. Missing physical facts must
    // reject initialization rather than be exposed as a guessed zero/false.
    std::optional<meta::UtilityFrequency> utility_frequency;
    std::optional<bool> raw_image_mode;
    std::optional<meta::ChannelSettings> channels;
    std::string camera_mux_catalog;
};

// Connects the original Lenovo client, checks every requested native stream,
// builds original calibration handles and actual stream endpoints, then owns
// them behind ICameraProvider. On failure output is unchanged.
int CreateVrxMetaCameraProvider(VrxMetaCameraPlatform platform,
                              ::android::sp<meta::ICameraProvider>& output);

// Service-host entry: register only a successfully initialized real backend.
// The host configures/joins its HIDL thread pool and keeps output alive. No
// default profile, replacement firmware, or synthetic provider is installed.
int RegisterVrxMetaCameraProvider(VrxMetaCameraPlatform platform,
                                ::android::sp<meta::ICameraProvider>& output);
} // namespace vrx
