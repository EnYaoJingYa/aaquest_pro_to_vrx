#pragma once

#include <optional>

#include <openxr/openxr.h>

#include "vrx_quest_head_region.h"
#include "vrx_qvr_head.h"

namespace vrx {

// Both head poses must describe the same tracked point at the same XrTime.
// The two runtimes may use different tracking origins, but the caller must
// first express the samples in the OpenXR axes and in meters.
struct HeadObservation {
    XrSpaceLocation location{XR_TYPE_SPACE_LOCATION, nullptr, 0, {}};
    XrTime time = 0;
};

struct StageObservation {
    HeadObservation raw_from_head;
    HeadObservation stage_from_head;
    XrExtent2Df bounds{};
    bool bounds_available = false;
};

// The original Quest pose format orders the rotation before the translation.
struct QuestStage {
    XrPosef raw_from_stage{};
    float width = 0;
    float depth = 0;
    bool valid = false;
    bool active_boundary = false;
};

// Use the same time, base space, and session as the frame consuming the poses.
struct ControllerSpaces {
    XrSpace grip = XR_NULL_HANDLE;
    XrSpace aim = XR_NULL_HANDLE;
};

struct ControllerObservation {
    XrSpaceLocation grip{XR_TYPE_SPACE_LOCATION, nullptr, 0, {}};
    XrSpaceLocation aim{XR_TYPE_SPACE_LOCATION, nullptr, 0, {}};
    XrTime time = 0;
};

struct ControllerInputActions {
    XrAction trigger = XR_NULL_HANDLE;
    XrAction squeeze = XR_NULL_HANDLE;
    XrAction thumbstick = XR_NULL_HANDLE;
    XrAction primary_click = XR_NULL_HANDLE;
    XrAction secondary_click = XR_NULL_HANDLE;
};

struct ControllerInputs {
    XrActionStateFloat trigger{XR_TYPE_ACTION_STATE_FLOAT, nullptr, 0, 0, 0, 0};
    XrActionStateFloat squeeze{XR_TYPE_ACTION_STATE_FLOAT, nullptr, 0, 0, 0, 0};
    XrActionStateVector2f thumbstick{XR_TYPE_ACTION_STATE_VECTOR2F, nullptr, {}, 0, 0, 0};
    XrActionStateBoolean primary_click{XR_TYPE_ACTION_STATE_BOOLEAN, nullptr, 0, 0, 0, 0};
    XrActionStateBoolean secondary_click{XR_TYPE_ACTION_STATE_BOOLEAN, nullptr, 0, 0, 0, 0};
};

bool HasTrackedPose(const XrSpaceLocation& location);

// Original sensor fields from xr_device_config.json. This describes the
// Lenovo Euler/offset path used when the file has no imu2DisplayTransform.
struct QvrHeadCalibration {
    XrVector3f sensor_orientation_correct_degrees;
    XrVector3f sensor_head_offset_meters;
    float min_pose_quality;
};

std::optional<XrPosef> CalibrateQvrHead(const QvrHeadSample& sample,
                                       const QvrHeadCalibration& calibration);

// All dynamic fields describe the same accepted QVR capture. Poses use meters
// and OpenXR axes after applying the Lenovo factory calibration.
struct QvrMetaFrame {
    uint64_t capture_qvr_ns = 0;
    int64_t tracker_offset_ns = 0;
    std::optional<QvrHeadCalibration> calibration;
    XrPosef odometry_from_lenovo_world{};
    XrPosef reference_from_odometry{};
    std::array<std::byte, 16> odometry_id{};
    uint32_t tracking_generation = 0;
};

// Single writer for a broker mapping. Call on each hardware update and on
// loss/disconnect; replace the writer when the broker reallocates the region.
class QvrMetaHeadPublisher {
public:
    explicit QvrMetaHeadPublisher(std::byte* mapping) : region_(mapping) {
        region_.InitializeUntracked();
    }
    QvrMetaHeadPublisher(const QvrMetaHeadPublisher&) = delete;
    QvrMetaHeadPublisher& operator=(const QvrMetaHeadPublisher&) = delete;
    // Use the snapshot that was paired with the reference data. Reading the
    // latest slot again here could combine two different captures.
    int Update(const QvrHeadSample& sample, const QvrMetaFrame& frame,
               uint64_t now_monotonic_ns, uint64_t max_age_ns);
    void Invalidate();

private:
    QuestHeadRegion region_;
    XrPosef previous_pose_{};
    XrVector3f previous_angular_interval_velocity_{};
    XrVector3f previous_linear_interval_velocity_{};
    double previous_interval_seconds_ = 0;
    uint64_t last_capture_ns_ = 0;
    uint64_t last_history_ns_ = 0;
    std::array<std::byte, 16> odometry_id_{};
    uint32_t generation_ = 0;
    unsigned motion_samples_ = 0;
    bool tracking_ = false;
};

XrResult ReadHead(PFN_xrLocateSpace locate, XrSpace head, XrSpace base, XrTime time,
                  HeadObservation& output);
QuestStage ConvertStage(const StageObservation& input);
XrResult ReadStage(PFN_xrLocateSpace locate, PFN_xrGetReferenceSpaceBoundsRect bounds,
                   XrSession session, XrSpace head, XrSpace stage, const HeadObservation& raw_from_head,
                   QuestStage& output);
XrResult ReadController(PFN_xrLocateSpace locate, ControllerSpaces spaces, XrSpace base, XrTime time,
                        ControllerObservation& output);
// Call after the owner has synced this action set. Keep the native isActive and
// lastChangeTime for each input, including unsupported or disconnected inputs.
XrResult ReadControllerInputs(PFN_xrGetActionStateFloat get_float, PFN_xrGetActionStateVector2f get_vector,
                              PFN_xrGetActionStateBoolean get_bool, XrSession session, XrPath hand,
                              const ControllerInputActions& actions, ControllerInputs& output);
XrResult ApplyControllerHaptics(PFN_xrApplyHapticFeedback apply, XrSession session, XrAction action,
                                XrPath hand, const XrHapticVibration& vibration);

// Resolve the extension from the Lenovo instance. Preserve the per-domain
// return values and never translate the donor's private mode numbers by ordinal.
XrResult RequestPerformance(PFN_xrPerfSettingsSetPerformanceLevelEXT set, XrSession session,
                            XrPerfSettingsDomainEXT domain, XrPerfSettingsLevelEXT level);

}  // namespace vrx
