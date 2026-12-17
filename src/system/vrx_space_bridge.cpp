#include "vrx_space_bridge.h"
#include "vrx_controller_alignment.h"

#include <algorithm>
#include <cerrno>
#include <cmath>
#include <cstring>
#include <limits>

namespace vrx {
namespace {

constexpr XrSpaceLocationFlags tracked = XR_SPACE_LOCATION_ORIENTATION_VALID_BIT |
    XR_SPACE_LOCATION_POSITION_VALID_BIT | XR_SPACE_LOCATION_ORIENTATION_TRACKED_BIT |
    XR_SPACE_LOCATION_POSITION_TRACKED_BIT;

bool Finite(const XrVector3f& value) {
    return std::isfinite(value.x) && std::isfinite(value.y) && std::isfinite(value.z);
}

double SquaredNorm(const XrQuaternionf& value) {
    return static_cast<double>(value.x) * value.x + static_cast<double>(value.y) * value.y +
        static_cast<double>(value.z) * value.z + static_cast<double>(value.w) * value.w;
}

XrQuaternionf Normalize(const XrQuaternionf& value) {
    const auto scale = static_cast<float>(1.0 / std::sqrt(SquaredNorm(value)));
    return {value.x * scale, value.y * scale, value.z * scale, value.w * scale};
}

XrQuaternionf Multiply(const XrQuaternionf& a, const XrQuaternionf& b) {
    return {
        a.w * b.x + a.x * b.w + a.y * b.z - a.z * b.y,
        a.w * b.y - a.x * b.z + a.y * b.w + a.z * b.x,
        a.w * b.z + a.x * b.y - a.y * b.x + a.z * b.w,
        a.w * b.w - a.x * b.x - a.y * b.y - a.z * b.z,
    };
}

XrQuaternionf Inverse(const XrQuaternionf& unit) {
    return {-unit.x, -unit.y, -unit.z, unit.w};
}

XrVector3f Rotate(const XrQuaternionf& unit, const XrVector3f& vector) {
    const auto result = Multiply(Multiply(unit, {vector.x, vector.y, vector.z, 0}), Inverse(unit));
    return {result.x, result.y, result.z};
}

bool ValidPose(const XrPosef& pose) {
    return Finite(pose.position) && std::abs(SquaredNorm(pose.orientation) - 1.0) < 0.02;
}

XrPosef Compose(const XrPosef& a_from_b, const XrPosef& b_from_c) {
    const auto a_rotation = Normalize(a_from_b.orientation);
    const auto offset = Rotate(a_rotation, b_from_c.position);
    return {
        Normalize(Multiply(a_rotation, Normalize(b_from_c.orientation))),
        {a_from_b.position.x + offset.x, a_from_b.position.y + offset.y, a_from_b.position.z + offset.z},
    };
}

XrQuaternionf AxisRotation(const XrVector3f& axis, float degrees) {
    constexpr double radians_per_half_degree = 0.008726646259971648;
    const double half_angle = degrees * radians_per_half_degree;
    const auto sine = static_cast<float>(std::sin(half_angle));
    return {axis.x * sine, axis.y * sine, axis.z * sine, static_cast<float>(std::cos(half_angle))};
}

XrVector3f DifferencePerSecond(const XrVector3f& newer, const XrVector3f& older, double seconds) {
    return {static_cast<float>((newer.x - older.x) / seconds),
            static_cast<float>((newer.y - older.y) / seconds),
            static_cast<float>((newer.z - older.z) / seconds)};
}

XrVector3f VelocityAtIntervalEnd(const XrVector3f& average,
                                 const XrVector3f& acceleration, double seconds) {
    const auto half_interval = seconds / 2;
    return {static_cast<float>(average.x + acceleration.x * half_interval),
            static_cast<float>(average.y + acceleration.y * half_interval),
            static_cast<float>(average.z + acceleration.z * half_interval)};
}

XrVector3f AngularVelocity(XrQuaternionf previous_from_current, double seconds) {
    // q and -q encode the same orientation. Select the shorter rotation
    // before extracting its rotation vector from the sample interval.
    if (previous_from_current.w < 0) {
        previous_from_current = {-previous_from_current.x, -previous_from_current.y,
                                 -previous_from_current.z, -previous_from_current.w};
    }
    const auto& q = previous_from_current;
    const auto sine = std::hypot(q.x, q.y, q.z);
    const double scale = sine > 1e-6f ? 2 * std::atan2(sine, q.w) / (sine * seconds) : 2 / seconds;
    return {static_cast<float>(q.x * scale), static_cast<float>(q.y * scale),
            static_cast<float>(q.z * scale)};
}

template <typename Value>
void WriteField(QuestHeadRegion::Sample& packet, size_t offset, const Value& value) {
    std::memcpy(packet.data() + offset, &value, sizeof(value));
}

}  // namespace

bool HasTrackedPose(const XrSpaceLocation& location) {
    return (location.locationFlags & tracked) == tracked && ValidPose(location.pose);
}

static std::optional<ControllerObservation> TransformHand(const QuestStage& transform,
                                                           const ControllerObservation& source) {
    if (!transform.valid || !HasTrackedPose(source.grip) || !HasTrackedPose(source.aim)) return {};
    ControllerObservation result;
    result.time = source.time;
    result.grip.pose = Compose(transform.raw_from_stage, source.grip.pose);
    result.aim.pose = Compose(transform.raw_from_stage, source.aim.pose);
    if (!ValidPose(result.grip.pose) || !ValidPose(result.aim.pose)) return {};
    result.grip.locationFlags = result.aim.locationFlags = tracked;
    return result;
}

std::optional<ControllerObservation> AlignControllerToQuest(const ControllerFrame& frame) {
    const auto& source = frame.lenovo_controller;
    if (!frame.connected || frame.hand > 1 || frame.plugin_type != 2 - frame.hand ||
            !frame.head_generation || frame.head_generation != frame.controller_generation ||
            !std::isfinite(frame.quality) || frame.quality <= 0 ||
            source.time != frame.quest_head.time || frame.last_measurement <= 0 ||
            frame.maximum_age <= 0 || source.time < frame.last_measurement ||
            source.time - frame.last_measurement > frame.maximum_age) return {};
    return TransformHand(ConvertStage({frame.quest_head, frame.lenovo_head}), source);
}

std::optional<XrPosef> CalibrateQvrHead(const QvrHeadSample& sample,
                                       const QvrHeadCalibration& calibration) {
    const auto& angles = calibration.sensor_orientation_correct_degrees;
    if (!ValidQvrHead6Dof(sample) || !Finite(angles) || !Finite(calibration.sensor_head_offset_meters) ||
            !std::isfinite(calibration.min_pose_quality) || calibration.min_pose_quality < 0 ||
            calibration.min_pose_quality > 1 || sample.quality < calibration.min_pose_quality) {
        return std::nullopt;
    }

    // VRX libmonado-service.so: ComputePoseTransformations at 0xb1e78
    // and Predict at 0xb3174. Apply left * measured * right. The right
    // translation is the factory offset rotated by that same right rotation.
    const XrQuaternionf left = AxisRotation({0, 0, 1}, 90);
    const XrQuaternionf right = Normalize(Multiply(
        Multiply(AxisRotation({1, 0, 0}, angles.x), AxisRotation({0, 1, 0}, angles.y)),
        AxisRotation({0, 0, 1}, angles.z - 90)));
    const auto& q = sample.rotation;
    const auto& p = sample.position;
    const XrPosef measured{{q[0], q[1], q[2], q[3]}, {p[0], p[1], p[2]}};
    const auto calibrated = Compose({left, {}},
        Compose(measured, {right, Rotate(right, calibration.sensor_head_offset_meters)}));
    return ValidPose(calibrated) ? std::optional<XrPosef>(calibrated) : std::nullopt;
}

int QvrMetaHeadPublisher::Update(const QvrHeadSample& sample, const QvrMetaFrame& frame,
                                 uint64_t now_monotonic_ns, uint64_t max_age_ns) {
    const auto captured = QvrTimestampToMonotonic(sample.timestamp, frame.tracker_offset_ns);
    if (!captured || *captured == 0 || max_age_ns == 0 ||
            *captured > static_cast<uint64_t>(std::numeric_limits<int64_t>::max()) ||
            *captured > now_monotonic_ns || now_monotonic_ns - *captured > max_age_ns ||
            sample.timestamp != frame.capture_qvr_ns || !frame.calibration ||
            !ValidPose(frame.odometry_from_lenovo_world) || !ValidPose(frame.reference_from_odometry) ||
            std::all_of(frame.odometry_id.begin(), frame.odometry_id.end(),
                        [](std::byte byte) { return byte == std::byte{0}; })) {
        Invalidate();
        return -ENODATA;
    }
    const auto lenovo_world_from_head = CalibrateQvrHead(sample, *frame.calibration);
    if (!lenovo_world_from_head) {
        Invalidate();
        return -ENODATA;
    }
    const bool new_epoch = generation_ != frame.tracking_generation || odometry_id_ != frame.odometry_id;
    if (new_epoch) {
        Invalidate();
        last_capture_ns_ = 0;
    }
    if (*captured <= last_capture_ns_) {
        if (*captured == last_capture_ns_ && motion_samples_ && generation_ == frame.tracking_generation &&
                odometry_id_ == frame.odometry_id) {
            return -EAGAIN;
        }
        Invalidate();
        return -ERANGE;
    }

    const auto odometry_from_head = Compose(frame.odometry_from_lenovo_world, *lenovo_world_from_head);
    const auto reference_from_head = Compose(frame.reference_from_odometry, odometry_from_head);
    if (!ValidPose(reference_from_head)) {
        Invalidate();
        return -ERANGE;
    }

    if (*captured - last_capture_ns_ > max_age_ns) {
        Invalidate();
    }
    const auto interval = static_cast<double>(*captured - last_capture_ns_) / 1e9;
    XrQuaternionf previous_from_current{};
    XrVector3f linear_interval_velocity{};
    XrVector3f angular_interval_velocity{};
    XrVector3f linear_acceleration{};
    XrVector3f angular_acceleration{};
    if (motion_samples_ >= 1) {
        previous_from_current =
            Normalize(Multiply(Inverse(previous_pose_.orientation), reference_from_head.orientation));
        linear_interval_velocity = DifferencePerSecond(reference_from_head.position, previous_pose_.position, interval);
        angular_interval_velocity = AngularVelocity(previous_from_current, interval);
    }
    if (motion_samples_ >= 2) {
        // Consecutive velocity estimates represent the interval midpoints.
        const auto midpoint_interval = (interval + previous_interval_seconds_) / 2;
        linear_acceleration = DifferencePerSecond(
            linear_interval_velocity, previous_linear_interval_velocity_, midpoint_interval);
        const auto current_from_previous = Inverse(previous_from_current);
        angular_acceleration = DifferencePerSecond(
            angular_interval_velocity, Rotate(current_from_previous, previous_angular_interval_velocity_),
            midpoint_interval);
    }
    // v74's predictor integrates from the pose timestamp at packet +0x60.
    // Move interval-average rates to that same endpoint before publication.
    const auto linear_velocity = VelocityAtIntervalEnd(linear_interval_velocity, linear_acceleration, interval);
    const auto angular_velocity = VelocityAtIntervalEnd(angular_interval_velocity, angular_acceleration, interval);
    if (!Finite(linear_velocity) || !Finite(angular_velocity) || !Finite(linear_acceleration) ||
            !Finite(angular_acceleration)) {
        Invalidate();
        return -ERANGE;
    }
    previous_pose_ = reference_from_head;
    previous_linear_interval_velocity_ = linear_interval_velocity;
    previous_angular_interval_velocity_ = angular_interval_velocity;
    previous_interval_seconds_ = interval;
    last_capture_ns_ = *captured;
    generation_ = frame.tracking_generation;
    odometry_id_ = frame.odometry_id;
    if (motion_samples_ < 2) {
        ++motion_samples_;
        return -EAGAIN;
    }

    // v74 transformRigidBodyTrackingData(v5) and the original producer use
    // these offsets for measured 6DoF. The producer initially writes capture
    // time to both timestamps; the original predictor updates prediction time.
    static_assert(sizeof(XrQuaternionf) == 16 && sizeof(XrVector3f) == 12);
    QuestHeadRegion::Sample packet{};
    const auto capture_time = static_cast<int64_t>(*captured);
    WriteField(packet, 0x00, uint8_t{1});
    WriteField(packet, 0x04, uint32_t{0x8f});
    WriteField(packet, 0x08, frame.tracking_generation);
    WriteField(packet, 0x10, reference_from_head.orientation);
    WriteField(packet, 0x20, reference_from_head.position);
    WriteField(packet, 0x2c, angular_velocity);
    WriteField(packet, 0x38, linear_velocity);
    WriteField(packet, 0x44, angular_acceleration);
    WriteField(packet, 0x50, linear_acceleration);
    WriteField(packet, 0x60, capture_time);
    WriteField(packet, 0x68, capture_time);
    WriteField(packet, 0x70, frame.odometry_id);
    WriteField(packet, 0x80, Normalize(frame.reference_from_odometry.orientation));
    WriteField(packet, 0x90, frame.reference_from_odometry.position);

    // Preserve the v74 producer's history cadence. The separate operating
    // mode in the region must be supplied by the runtime lifecycle owner.
    constexpr uint64_t history_interval_ns = 8'000'000;
    if (!tracking_ || *captured - last_history_ns_ > history_interval_ns) {
        region_.PublishHistory(packet);
        last_history_ns_ = *captured;
    }
    region_.PublishLatest(packet);
    tracking_ = true;
    return 0;
}

void QvrMetaHeadPublisher::Invalidate() {
    motion_samples_ = 0;
    if (!tracking_) {
        return;
    }
    QuestHeadRegion::Sample packet{};
    WriteField(packet, 0x60, int64_t{-1});
    WriteField(packet, 0x68, int64_t{-1});
    region_.PublishLatest(packet);
    region_.PublishHistory(packet);
    tracking_ = false;
}

XrResult ReadHead(PFN_xrLocateSpace locate, XrSpace head, XrSpace base, XrTime time,
                  HeadObservation& output) {
    output = {};
    if (!locate || !head || !base) {
        return XR_ERROR_VALIDATION_FAILURE;
    }
    if (time <= 0) {
        return XR_ERROR_TIME_INVALID;
    }
    HeadObservation observation;
    const auto result = locate(head, base, time, &observation.location);
    if (result == XR_SUCCESS) {
        observation.time = time;
        output = observation;
    }
    return result;
}

QuestStage ConvertStage(const StageObservation& input) {
    if (input.raw_from_head.time <= 0 || input.raw_from_head.time != input.stage_from_head.time ||
            !HasTrackedPose(input.raw_from_head.location) || !HasTrackedPose(input.stage_from_head.location)) {
        return {};
    }
    const auto& raw = input.raw_from_head.location.pose;
    const auto& stage = input.stage_from_head.location.pose;
    const auto rotation = Normalize(Multiply(Normalize(raw.orientation), Inverse(Normalize(stage.orientation))));
    const auto offset = Rotate(rotation, stage.position);
    const XrVector3f position{raw.position.x - offset.x, raw.position.y - offset.y, raw.position.z - offset.z};
    if (!Finite(position)) {
        return {};
    }
    const bool boundary = input.bounds_available && std::isfinite(input.bounds.width) &&
        std::isfinite(input.bounds.height) && input.bounds.width > 0 && input.bounds.height > 0;
    return {{rotation, position}, boundary ? input.bounds.width : 0.f,
            boundary ? input.bounds.height : 0.f, true, boundary};
}

XrResult ReadStage(PFN_xrLocateSpace locate, PFN_xrGetReferenceSpaceBoundsRect bounds,
                   XrSession session, XrSpace head, XrSpace stage, const HeadObservation& raw_from_head,
                   QuestStage& output) {
    output = {};
    if (!locate || !bounds || !session || !head || !stage) {
        return XR_ERROR_VALIDATION_FAILURE;
    }
    StageObservation input;
    input.raw_from_head = raw_from_head;
    const auto result = ReadHead(locate, head, stage, raw_from_head.time, input.stage_from_head);
    if (result != XR_SUCCESS) {
        return result;
    }
    const auto bound_result = bounds(session, XR_REFERENCE_SPACE_TYPE_STAGE, &input.bounds);
    if (XR_FAILED(bound_result)) {
        return bound_result;
    }
    input.bounds_available = bound_result == XR_SUCCESS;
    output = ConvertStage(input);
    return XR_SUCCESS;
}

XrResult ReadController(PFN_xrLocateSpace locate, ControllerSpaces spaces, XrSpace base, XrTime time,
                        ControllerObservation& output) {
    output = {};
    if (!locate || !spaces.grip || !spaces.aim || !base) {
        return XR_ERROR_VALIDATION_FAILURE;
    }
    if (time <= 0) {
        return XR_ERROR_TIME_INVALID;
    }
    ControllerObservation current;
    auto result = locate(spaces.grip, base, time, &current.grip);
    if (result != XR_SUCCESS) {
        return result;
    }
    result = locate(spaces.aim, base, time, &current.aim);
    if (result != XR_SUCCESS) {
        return result;
    }
    current.time = time;
    output = current;
    return XR_SUCCESS;
}

XrResult ReadSpacesFrame(PFN_xrLocateSpace locate, PFN_xrGetReferenceSpaceBoundsRect bounds,
                         XrSession session, XrSpace view, XrSpace local, XrSpace stage,
                         const HeadObservation& quest, const std::array<ControllerSpaces, 2>& hands,
                         SpacesFrame& output) {
    output = {};
    if (!session || !locate || !view || !local || (stage && !bounds))
        return XR_ERROR_VALIDATION_FAILURE;
    if (quest.time <= 0) return XR_ERROR_TIME_INVALID;
    if (!HasTrackedPose(quest.location)) return XR_SUCCESS;
    SpacesFrame next;
    // Loss of STAGE must not take down hands in LOCAL, or vice versa.
    if (stage) {
        const auto status = ReadStage(locate, bounds, session, view, stage, quest, next.floor);
        if (status != XR_SUCCESS && status != XR_ERROR_REFERENCE_SPACE_UNSUPPORTED)
            return status;
    }
    HeadObservation head;
    auto status = ReadHead(locate, view, local, quest.time, head);
    if (status != XR_SUCCESS) return status;
    const auto transform = ConvertStage({quest, head});
    if (transform.valid) {
        for (size_t i = 0; i < hands.size(); ++i) {
            if (!hands[i].grip || !hands[i].aim) continue;
            ControllerObservation sample;
            status = ReadController(locate, hands[i], local, quest.time, sample);
            if (status != XR_SUCCESS) return status;
            // OpenXR exposes tracked flags, not the Nordic raw quality field.
            next.hands[i] = TransformHand(transform, sample);
        }
    }
    output = next;
    return XR_SUCCESS;
}

XrResult ApplyControllerHaptics(PFN_xrApplyHapticFeedback apply, XrSession session, XrAction action,
                                XrPath hand, const XrHapticVibration& vibration) {
    if (!apply || !session || !action || hand == XR_NULL_PATH || vibration.type != XR_TYPE_HAPTIC_VIBRATION ||
            !std::isfinite(vibration.frequency) || vibration.frequency < 0 || !std::isfinite(vibration.amplitude) ||
            vibration.amplitude < 0 || vibration.amplitude > 1 ||
            (vibration.duration <= 0 && vibration.duration != XR_MIN_HAPTIC_DURATION)) {
        return XR_ERROR_VALIDATION_FAILURE;
    }
    const XrHapticActionInfo info{XR_TYPE_HAPTIC_ACTION_INFO, nullptr, action, hand};
    return apply(session, &info, reinterpret_cast<const XrHapticBaseHeader*>(&vibration));
}

XrResult ReadControllerInputs(PFN_xrGetActionStateFloat get_float, PFN_xrGetActionStateVector2f get_vector,
                              PFN_xrGetActionStateBoolean get_bool, XrSession session, XrPath hand,
                              const ControllerInputActions& actions, ControllerInputs& output) {
    output = {};
    if (!session || hand == XR_NULL_PATH || !get_float || !get_vector || !get_bool) {
        return XR_ERROR_VALIDATION_FAILURE;
    }
    ControllerInputs current;
    const auto read = [session, hand](auto function, XrAction action, auto& state) {
        if (!action) {
            return XR_SUCCESS;
        }
        const XrActionStateGetInfo info{XR_TYPE_ACTION_STATE_GET_INFO, nullptr, action, hand};
        return function(session, &info, &state);
    };
    auto result = read(get_float, actions.trigger, current.trigger);
    if (result != XR_SUCCESS) return result;
    result = read(get_float, actions.squeeze, current.squeeze);
    if (result != XR_SUCCESS) return result;
    result = read(get_vector, actions.thumbstick, current.thumbstick);
    if (result != XR_SUCCESS) return result;
    result = read(get_bool, actions.primary_click, current.primary_click);
    if (result != XR_SUCCESS) return result;
    result = read(get_bool, actions.secondary_click, current.secondary_click);
    if (result != XR_SUCCESS) return result;
    output = current;
    return XR_SUCCESS;
}

XrResult RequestPerformance(PFN_xrPerfSettingsSetPerformanceLevelEXT set, XrSession session,
                            XrPerfSettingsDomainEXT domain, XrPerfSettingsLevelEXT level) {
    if (!set) {
        return XR_ERROR_FUNCTION_UNSUPPORTED;
    }
    if (!session || (domain != XR_PERF_SETTINGS_DOMAIN_CPU_EXT && domain != XR_PERF_SETTINGS_DOMAIN_GPU_EXT)) {
        return XR_ERROR_VALIDATION_FAILURE;
    }
    switch (level) {
        case XR_PERF_SETTINGS_LEVEL_POWER_SAVINGS_EXT:
        case XR_PERF_SETTINGS_LEVEL_SUSTAINED_LOW_EXT:
        case XR_PERF_SETTINGS_LEVEL_SUSTAINED_HIGH_EXT:
        case XR_PERF_SETTINGS_LEVEL_BOOST_EXT:
            return set(session, domain, level);
        default:
            return XR_ERROR_VALIDATION_FAILURE;
    }
}

}  // namespace vrx
