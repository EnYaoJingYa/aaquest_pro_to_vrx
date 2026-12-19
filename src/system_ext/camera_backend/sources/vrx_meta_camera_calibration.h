#pragma once

#include "vrx_qvr_camera.h"

#include <hidl/HidlSupport.h>
#include <string>
#include <string_view>

namespace vrx {
struct VrxCameraOptics {
    std::string_view name;  // Borrows the native calibration batch.
    uint32_t width;
    uint32_t height;
    double focal_x;
    double focal_y;
    double center_x;
    double center_y;
    std::array<double, 4> fisheye;
    // The factory SDK transforms the Lenovo tracking body into the camera
    // frame. The translation and xyzw quaternion here preserve that direction.
    std::array<double, 4> camera_from_body_xyzw;
    std::array<double, 3> camera_from_body_translation;
};

int DecodeVrxCameraOptics(const QvrCameraCalibrationBatch& batch, size_t sensor,
                          VrxCameraOptics& output) noexcept;

struct MetaCameraCalibrationBinding {
    std::string native_sensor;
    std::string meta_label;
    std::string serial_number;
    // Must be measured in the direction required by TimeOffsetSec_Device_Camera.
    std::optional<double> device_minus_camera_time_s;
    // Factory optics and lens-to-reference-camera rig from VRX persist.
    // The runtime compares them with independently acquired SDK records.
    std::optional<QvrCameraCalibration> native_factory = std::nullopt;
};

struct MetaCameraCalibrationProfile {
    std::string device_serial;
    std::string device_class;
    std::string build_version;
    std::string algorithm_name;
    std::string algorithm_version;
    // Modification time of the original calibration file, not a frame clock.
    std::string source_timestamp_utc;
    int64_t source_unix_time = 0;
    struct FactoryReference {
        std::array<double, 4> body_from_tracking_a_xyzw;
        std::array<double, 3> tracking_a_origin_in_body_m;
    };
    std::optional<FactoryReference> native_reference = std::nullopt;
    // T_Device_Body maps the Lenovo tracking body into the target device frame.
    std::array<double, 4> device_from_body_xyzw{};
    std::array<double, 3> device_from_body_translation_m{};
    // For native, unrotated pixels. The reviewed VRX 1154 iot platform binds
    // this from the original projection functions; other platforms must
    // establish their source model before selecting KannalaBrandtK3.
    bool projection_verified = false;
    std::vector<MetaCameraCalibrationBinding> cameras;
    bool native_central_pupil_origin = false;
    std::array<double, 4> pixel_mm{};  // Bound in tracking ERS order.
    struct ColorLens {
        double pixel_mm;
        uint64_t readout_ns;
        double shot_noise;
        double read_noise;
    };
    std::optional<std::array<ColorLens, 2>> color = std::nullopt;
};

int CheckFactoryOptics(const VrxCameraOptics& optics, const QvrCameraCalibration& lens,
                       const MetaCameraCalibrationProfile::FactoryReference& reference) noexcept;

// Replace the supplied Quest-device-from-Lenovo-head pose with
// Quest-device-from-Lenovo-body, using the original VRX head transform.
int BindCameraDeviceToFactoryHead(MetaCameraCalibrationProfile& profile,
                                  const std::array<double, 3>& orientation_degrees,
                                  const std::array<double, 3>& head_offset_m);

// Convert the live factory optics into one original v74 camera-calibration
// document. Match lens names in the same order as the published stream. The
// caller supplies reviewed target identity, device pose and timing bindings.
int EncodeMetaCameraCalibration(std::span<const QvrCameraCalibrationBatch> batches,
                                const MetaCameraCalibrationProfile& profile, std::string& output);

// ICameraProvider::getCalibrationData returns a native handle with two ashmem
// FDs, in factory/online order. Inputs must already use the verified Meta
// calibration schema and VRX physical calibration; this function only packages
// the two texts. It does not interpret XML or invent online calibration.
// An empty online text means no online result, not a synthetic calibration.
// Output is unchanged on error. The returned HIDL handle owns both FDs.
int MakeMetaCameraCalibrationHandle(std::string_view factory, std::string_view online,
                                   ::android::hardware::hidl_handle& output);
} // namespace vrx
