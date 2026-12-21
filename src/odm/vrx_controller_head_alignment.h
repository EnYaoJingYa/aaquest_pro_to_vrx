#pragma once

#include "vrx_qvr_head.h"
#include "vrx_controller_qvr_protocol.h"

#include <array>
#include <cerrno>
#include <cmath>
#include <cstdint>

namespace vrx {

// Only timestamps attached to usable positions indicate progress. QVR can
// advance its ring while its DSP fails every frame and returns no position.
struct QvrProgress {
    uint64_t last = 0, since = 0, previous_poll = 0;
    bool reported = false;
    bool Check(uint64_t now, uint64_t requested, uint64_t stamp) {
        if (!requested || now < requested || now - requested > 1'500'000'000ULL) {
            since = last = previous_poll = 0;
            reported = false;
            return false;
        }
        const bool gap = !previous_poll || now < previous_poll ||
                         now - previous_poll > 1'500'000'000ULL;
        previous_poll = now;
        if (!since || gap || (stamp && stamp != last)) {
            reported = false;
            since = now;
            last = stamp;
            return false;
        }
        if (reported || now - since < 6'000'000'000ULL) return false;
        reported = true;
        return true;
    }
};

struct HeadPose3D {
    std::array<float, 4> rotation{0, 0, 0, 1};
    std::array<float, 3> position{};
};

struct HeadCalibration3D {
    std::array<float, 3> orientation_degrees{};
    std::array<float, 3> offset_meters{};
    float minimum_quality = 0;
    std::array<float, 3> sctrl_publish_sensor{};
};

inline bool Finite3(const std::array<float, 3>& value) {
    return std::isfinite(value[0]) && std::isfinite(value[1]) && std::isfinite(value[2]);
}

inline double SquaredNorm4(const std::array<float, 4>& value) {
    double result = 0;
    for (float component : value) result += double(component) * component;
    return result;
}

inline std::array<float, 4> Normalize4(const std::array<float, 4>& value) {
    const float scale = static_cast<float>(1.0 / __builtin_sqrt(SquaredNorm4(value)));
    return {value[0] * scale, value[1] * scale, value[2] * scale, value[3] * scale};
}

inline std::array<float, 4> Multiply4(const std::array<float, 4>& a,
                                      const std::array<float, 4>& b) {
    return {
        a[3] * b[0] + a[0] * b[3] + a[1] * b[2] - a[2] * b[1],
        a[3] * b[1] - a[0] * b[2] + a[1] * b[3] + a[2] * b[0],
        a[3] * b[2] + a[0] * b[1] - a[1] * b[0] + a[2] * b[3],
        a[3] * b[3] - a[0] * b[0] - a[1] * b[1] - a[2] * b[2],
    };
}

inline std::array<float, 4> Inverse4(const std::array<float, 4>& value) {
    return {-value[0], -value[1], -value[2], value[3]};
}

inline std::array<float, 3> Rotate3(const std::array<float, 4>& rotation,
                                    const std::array<float, 3>& vector) {
    const auto result = Multiply4(
        Multiply4(rotation, {vector[0], vector[1], vector[2], 0}), Inverse4(rotation));
    return {result[0], result[1], result[2]};
}

inline bool ValidHeadPose(const HeadPose3D& pose) {
    return Finite3(pose.position) && std::abs(SquaredNorm4(pose.rotation) - 1.0) < 0.02;
}

inline HeadPose3D Compose3(const HeadPose3D& a_from_b, const HeadPose3D& b_from_c) {
    const auto rotation = Normalize4(a_from_b.rotation);
    const auto offset = Rotate3(rotation, b_from_c.position);
    return {
        Normalize4(Multiply4(rotation, Normalize4(b_from_c.rotation))),
        {a_from_b.position[0] + offset[0],
         a_from_b.position[1] + offset[1],
         a_from_b.position[2] + offset[2]},
    };
}

inline std::array<float, 4> AxisRotation4(unsigned axis, float degrees) {
    constexpr double radians_per_half_degree = 0.008726646259971648;
    const double half_angle = double(degrees) * radians_per_half_degree;
    const float sine = static_cast<float>(__builtin_sin(half_angle));
    const float cosine = static_cast<float>(__builtin_cos(half_angle));
    if (axis == 0) return {sine, 0, 0, cosine};
    if (axis == 1) return {0, sine, 0, cosine};
    return {0, 0, sine, cosine};
}

inline int ApplyFactoryHeadTransform(const HeadPose3D& measured,
                                     const HeadCalibration3D& calibration,
                                     HeadPose3D& lenovo_world_from_head) {
    if (!ValidHeadPose(measured) || !Finite3(calibration.orientation_degrees)
            || !Finite3(calibration.offset_meters)) return -ENODATA;
    const auto& angles = calibration.orientation_degrees;
    const auto left = AxisRotation4(2, 90);
    const auto right = Normalize4(Multiply4(
        Multiply4(AxisRotation4(0, angles[0]), AxisRotation4(1, angles[1])),
        AxisRotation4(2, angles[2] - 90)));
    const HeadPose3D offset_right{
        right, Rotate3(right, calibration.offset_meters)};
    const auto result = Compose3({left, {}}, Compose3(measured, offset_right));
    if (!ValidHeadPose(result)) return -EPROTO;
    lenovo_world_from_head = result;
    return 0;
}

inline int PredictHeadPose(const HeadPose3D& previous, uint64_t previous_ns,
                           const HeadPose3D& current, uint64_t current_ns,
                           uint64_t target_ns, HeadPose3D& predicted) {
    predicted = current;
    if (!ValidHeadPose(previous) || !ValidHeadPose(current)
            || !previous_ns || current_ns <= previous_ns
            || target_ns < current_ns || target_ns - current_ns > 100000000ULL)
        return -ESTALE;
    const double interval = double(current_ns - previous_ns) / 1e9;
    const double ahead = double(target_ns - current_ns) / 1e9;
    for (size_t i = 0; i < 3; ++i)
        predicted.position[i] = static_cast<float>(
            current.position[i]
            + double(current.position[i] - previous.position[i]) * ahead / interval);
    auto relative = Normalize4(Multiply4(Inverse4(previous.rotation), current.rotation));
    if (relative[3] < 0) {
        for (float& component : relative) component = -component;
    }
    const double sine = __builtin_hypot(
        __builtin_hypot(relative[0], relative[1]), relative[2]);
    std::array<float, 4> delta{};
    if (sine > 1e-6) {
        const double angle = 2 * __builtin_atan2(sine, relative[3]);
        const double step = angle * ahead / interval;
        const double axis_scale = __builtin_sin(step / 2) / sine;
        delta = {
            static_cast<float>(relative[0] * axis_scale),
            static_cast<float>(relative[1] * axis_scale),
            static_cast<float>(relative[2] * axis_scale),
            static_cast<float>(__builtin_cos(step / 2)),
        };
    } else {
        delta = {0, 0, 0, 1};
    }
    predicted.rotation = Normalize4(Multiply4(current.rotation, delta));
    return ValidHeadPose(predicted) ? 0 : -EPROTO;
}

// Interpolates between two QVR head samples when the controller target lands
// slightly before the newest sample (for example, while the binder call is in
// flight). The caller reports previous_ns as the conservative measurement
// anchor so the response remains inside the client's freshness contract.
inline int InterpolateHeadPose(const HeadPose3D& previous, uint64_t previous_ns,
                               const HeadPose3D& current, uint64_t current_ns,
                               uint64_t target_ns, HeadPose3D& output) {
    output = current;
    if (!ValidHeadPose(previous) || !ValidHeadPose(current)
            || !previous_ns || current_ns <= previous_ns
            || target_ns < previous_ns || target_ns > current_ns)
        return -ESTALE;
    const double t = double(target_ns - previous_ns) /
                     double(current_ns - previous_ns);
    for (size_t i = 0; i < 3; ++i) {
        output.position[i] = static_cast<float>(
            double(previous.position[i]) +
            (double(current.position[i]) - double(previous.position[i])) * t);
    }
    auto relative = Normalize4(Multiply4(Inverse4(previous.rotation), current.rotation));
    if (relative[3] < 0) {
        for (float& component : relative) component = -component;
    }
    const double sine = __builtin_hypot(
        __builtin_hypot(relative[0], relative[1]), relative[2]);
    std::array<float, 4> delta{};
    if (sine > 1e-6) {
        const double angle = 2 * __builtin_atan2(sine, relative[3]);
        const double step = angle * t;
        const double axis_scale = __builtin_sin(step / 2) / sine;
        delta = {
            static_cast<float>(relative[0] * axis_scale),
            static_cast<float>(relative[1] * axis_scale),
            static_cast<float>(relative[2] * axis_scale),
            static_cast<float>(__builtin_cos(step / 2)),
        };
    } else {
        delta = {0, 0, 0, 1};
    }
    output.rotation = Normalize4(Multiply4(previous.rotation, delta));
    return ValidHeadPose(output) ? 0 : -EPROTO;
}

// The two observations describe the tracking sensor. In the factory runtime
// Predict computes the sensor pose first. The camera/head lever arm rotates
// with the predicted orientation, never along a projected straight line.
inline int ResolveFactoryHead(const HeadPose3D& previous, uint64_t previous_ns,
                              const HeadPose3D& current, uint64_t current_ns,
                              uint64_t target_ns, const HeadCalibration3D& calibration,
                              uint64_t& anchor_ns, HeadPose3D& head) {
    if (!current_ns || !target_ns) return -ESTALE;
    const bool pair = previous_ns && current_ns > previous_ns
        && current_ns - previous_ns <= qvr::kMaxPredictionNs;
    HeadPose3D sensor = current;
    anchor_ns = current_ns;
    int result = 0;
    if (target_ns < current_ns) {
        if (!pair || target_ns < previous_ns) return -ESTALE;
        result = InterpolateHeadPose(previous, previous_ns, current, current_ns, target_ns, sensor);
        anchor_ns = previous_ns;
    } else if (target_ns > current_ns) {
        const uint64_t ahead = target_ns - current_ns;
        if (ahead > qvr::kMaxPredictionNs) return -ESTALE;
        if (pair) {
            result = PredictHeadPose(previous, previous_ns, current, current_ns, target_ns, sensor);
        } else if (ahead > qvr::kCurrentToleranceNs) {
            return -ESTALE;
        }
    }
    if (result) return result;
    return ApplyFactoryHeadTransform(sensor, calibration, head);
}

// Both hands query the same producer. A late second request may still
// lie between two genuine samples that preceded the latest Binder call.
class QvrHeadHistory {
    struct Observation {
        HeadPose3D pose;
        uint64_t stamp;
        float quality;
        uint32_t state;
    };
    static constexpr unsigned capacity = 32;
    std::array<Observation, capacity> entries_{};
    unsigned next_ = 0, size_ = 0;

    const Observation& Back(unsigned depth) const {
        return entries_[(next_ + capacity - 1 - depth) % capacity];
    }

    unsigned Upper(uint64_t target) const {
        unsigned depth = 0;
        while (depth + 1 < size_ && Back(depth + 1).stamp >= target) ++depth;
        return depth;
    }

public:
    void Clear() { size_ = 0; }
    uint64_t Latest() const { return size_ ? Back(0).stamp : 0; }

    int Push(const HeadPose3D& pose, uint64_t stamp, float quality, uint32_t state) {
        if (!stamp || !ValidHeadPose(pose) || !(state & (1u << 2)) ||
                !(quality > 0 && quality <= 1)) {
            Clear();
            return -ENODATA;
        }
        if (size_ && stamp <= Latest()) {
            Clear();
            return -ESTALE;
        }
        if (size_ && stamp - Latest() > qvr::kMaxPredictionNs) Clear();
        entries_[next_] = {pose, stamp, quality, state};
        next_ = (next_ + 1) % capacity;
        if (size_ < capacity) ++size_;
        return 0;
    }

    // SolverThread::publish conjugates the factory translation by the camera
    // frame's VIO pose. In the exported S1154 axes this is a translation
    // rotated by Rz(90) * rawSensorRotation. Never use a future head angle.
    int PublishDelta(uint64_t stamp, const HeadCalibration3D& calibration,
                     std::array<float, 3>& delta) const {
        if (!size_ || !stamp || stamp > Latest()) return -ESTALE;
        const unsigned depth = Upper(stamp);
        const auto& high = Back(depth);
        HeadPose3D pose = high.pose;
        if (stamp < high.stamp) {
            if (depth + 1 >= size_) return -ESTALE;
            const auto& low = Back(depth + 1);
            const int rc = InterpolateHeadPose(low.pose, low.stamp, high.pose,
                                                high.stamp, stamp, pose);
            if (rc) return rc;
        }
        const auto v = Rotate3(Normalize4(pose.rotation), calibration.sctrl_publish_sensor);
        delta = {-v[1], v[0], v[2]};
        return Finite3(delta) ? 0 : -EPROTO;
    }

    int Resolve(uint64_t target, uint64_t now, const HeadCalibration3D& calibration,
                qvr::SampleResponse& output, unsigned& depth, uint64_t measurement = 0) const {
        depth = 0;
        output.publish_delta = {};
        output.measurement_ns = 0;
        if (!size_) return -ENODATA;
        if (measurement && (measurement > target || target - measurement > qvr::kMaxObservationAgeNs ||
                (now > measurement && now - measurement > qvr::kMaxPredictionNs))) return -ESTALE;
        if (!target || !now || (now > target && now - target > qvr::kMaxPredictionNs))
            return -ESTALE;
        // Find the first real observation at or after the target. Only a
        // target newer than the entire history may use forward prediction.
        depth = Upper(target);
        const auto& high = Back(depth);
        const bool pair = depth + 1 < size_;
        const auto& low = pair ? Back(depth + 1) : high;
        if (target < low.stamp) return -ESTALE;
        uint64_t anchor = 0;
        HeadPose3D head{};
        const int rc = ResolveFactoryHead(low.pose, pair ? low.stamp : 0,
            high.pose, high.stamp, target, calibration, anchor, head);
        if (rc) return rc;
        if (now > anchor && now - anchor > qvr::kMaxPredictionNs) return -ESTALE;
        if (measurement) {
            const int bias_rc = PublishDelta(measurement, calibration, output.publish_delta);
            if (bias_rc) return bias_rc;
            output.measurement_ns = static_cast<int64_t>(measurement);
        }
        output.captured_ns = static_cast<int64_t>(anchor);
        output.position = head.position;
        output.rotation = head.rotation;
        output.quality = target < high.stamp && low.quality < high.quality
            ? low.quality : high.quality;
        output.tracking_state = high.state;
        return 0;
    }
};

} // namespace vrx
