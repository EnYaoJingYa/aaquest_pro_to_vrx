#pragma once

#include "vrx_qvr_head.h"
#include "dependencies/vrx_sensor_time.h"

#include <array>
#include <cerrno>
#include <cmath>
#include <cstdint>

namespace vrx {

// Owned by the pose thread. A restart may complete between two samples.
struct TrackingSession {
    uint64_t generation = 0;
    bool Changed(uint64_t current) {
        if (current == generation) return false;
        const bool discard = generation != 0;
        generation = current;
        return discard;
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

inline int CalibrateQvrHeadPose(const QvrHeadSample& sample,
                                const HeadCalibration3D& calibration,
                                HeadPose3D& lenovo_world_from_head) {
    lenovo_world_from_head = {};
    if (!ValidQvrHead6Dof(sample) || !Finite3(calibration.orientation_degrees)
            || !Finite3(calibration.offset_meters)
            || !std::isfinite(calibration.minimum_quality)
            || calibration.minimum_quality < 0 || calibration.minimum_quality > 1
            || sample.quality < calibration.minimum_quality) return -ENODATA;
    const auto& angles = calibration.orientation_degrees;
    const auto left = AxisRotation4(2, 90);
    const auto right = Normalize4(Multiply4(
        Multiply4(AxisRotation4(0, angles[0]), AxisRotation4(1, angles[1])),
        AxisRotation4(2, angles[2] - 90)));
    const HeadPose3D measured{sample.rotation, sample.position};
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
            || target_ns < current_ns || target_ns - current_ns > 50000000ULL)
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

// controller is lenovo_world_from_controller. The returned pose is
// quest_reference_from_controller using simultaneous head observations.
inline int AlignControllerBodyToQuest(const HeadPose3D& quest_from_head,
                                      const HeadPose3D& lenovo_world_from_head,
                                      const HeadPose3D& lenovo_world_from_body,
                                      HeadPose3D& quest_from_body,
                                      std::array<float, 4>& quest_from_lenovo_rotation) {
    if (!ValidHeadPose(quest_from_head) || !ValidHeadPose(lenovo_world_from_head)
            || !ValidHeadPose(lenovo_world_from_body)) return -ENODATA;
    quest_from_lenovo_rotation = Normalize4(Multiply4(
        Normalize4(quest_from_head.rotation), Inverse4(Normalize4(lenovo_world_from_head.rotation))));
    // Transform one head-relative displacement. Absolute room translations
    // cancel before rotation, including after a Lenovo origin change.
    std::array<float, 3> relative{};
    for (size_t i = 0; i < 3; ++i)
        relative[i] = lenovo_world_from_body.position[i] - lenovo_world_from_head.position[i];
    const auto delta = Rotate3(quest_from_lenovo_rotation, relative);
    quest_from_body.rotation = Normalize4(Multiply4(
        quest_from_lenovo_rotation, Normalize4(lenovo_world_from_body.rotation)));
    for (size_t i = 0; i < 3; ++i)
        quest_from_body.position[i] = quest_from_head.position[i] + delta[i];
    return ValidHeadPose(quest_from_body) ? 0 : -EPROTO;
}

// Preserve the plugin's calibrated body-to-point transform. Using the
// aligned body's origin avoids introducing a second floor or head reference.
inline HeadPose3D RegisteredPoint(const HeadPose3D& body, const HeadPose3D& point,
                                  const HeadPose3D& aligned, const std::array<float,4>& rotation) {
    const auto offset = Rotate3(rotation, {point.position[0] - body.position[0],
                                          point.position[1] - body.position[1],
                                          point.position[2] - body.position[2]});
    return {Normalize4(Multiply4(rotation, point.rotation)),
            {aligned.position[0]+offset[0], aligned.position[1]+offset[1],
             aligned.position[2]+offset[2]}};
}

// Predict the Quest head from the new QVR head using the preceding
// registration. Common head motion cancels, including a fast head turn.
// A discontinuity invalidates the pair, never add a correction to the hand.
struct RegistrationContinuity {
    HeadPose3D previous{};
    uint64_t stamp = 0;
    bool Jumped(const HeadPose3D& quest, const HeadPose3D& qvr,
                const std::array<float,4>& rotation, uint64_t target) {
        if (!target || (stamp && target <= stamp)) return false;
        const auto predicted = Compose3(previous, qvr);
        const auto offset = Rotate3(rotation, qvr.position);
        float distance2 = 0, dot = 0;
        for (int i = 0; i < 3; ++i) {
            const float d = predicted.position[i] - quest.position[i];
            distance2 += d*d;
            previous.position[i] = quest.position[i] - offset[i];
        }
        for (int i = 0; i < 4; ++i) dot += predicted.rotation[i] * quest.rotation[i];
        // Only compare recent, time-aligned pairs. A gap already expires acquisition.
        const bool reset = stamp && target - stamp < 250'000'000ULL &&
            (distance2 > 0.12f * 0.12f || std::abs(dot) < 0.991445f); // 15 degrees
        previous.rotation = rotation;
        stamp = target;
        return reset;
    }
};

inline bool ControllerTargetFresh(uint64_t target, uint64_t now) {
    return target && now && (target > now ? target - now <= 5'000'000ULL
                                         : now - target <= 80'000'000ULL);
}

// Guard the S1154 optical origin at startup and re-localization. A new
// prediction of the same capture is not independent optical confirmation.
// Never blend or move either accepted pose, including very fast swings.
struct ControllerAcquisition {
    HeadPose3D previous{};
    uint64_t epoch = 0, target = 0, capture = 0, begin = 0;
    unsigned observations = 0;
    float speed = 0, spin = 0;
    bool ready = false;

    enum Result { Accept, Confirm, Discontinuity, Stale };

    Result Observe(uint64_t session, uint64_t predicted, uint64_t measured,
                   const HeadPose3D& body, const std::array<float, 3>& velocity,
                   const std::array<float, 3>& gyro) {
        if (!session || !measured || measured > predicted || !ValidHeadPose(body) ||
                !Finite3(velocity) || !Finite3(gyro)) return Stale;
        const bool same = session == epoch;
        if (same && predicted <= target) return Stale;
        // CorrelatePoseClock recomputes BOOTTIME - MONOTONIC on each
        // call. Its bounded midpoint jitter does not create a new capture
        // or invalidate a newer prediction of that same physical sample.
        if (same && measured < capture) {
            if (capture - measured > sensor_clock_bracket_max_ns) return Stale;
            measured = capture;
        } else if (same && measured - capture <= sensor_clock_bracket_max_ns) {
            measured = capture;
        }
        float magnitude = 0;
        for (float v : velocity) magnitude += v * v;
        magnitude = __builtin_sqrtf(magnitude);
        float angular_speed = 0;
        for (float v : gyro) angular_speed += v * v;
        angular_speed = __builtin_sqrtf(angular_speed);
        const bool restart = !same || predicted - target >= 250'000'000ULL;
        bool jump = false;
        if (!restart) {
            const float dt = float(predicted - target) * 1e-9f;
            float distance2 = 0;
            for (unsigned i = 0; i < 3; ++i) {
                const float d = body.position[i] - previous.position[i];
                distance2 += d * d;
            }
            // Generous residual allowance (12 cm plus 2 m/s) above the
            // faster reported endpoint. A 49 cm step in 17 ms at rest fails.
            const float limit = 0.12f + (2.f + (speed > magnitude ? speed : magnitude)) * dt;
            jump = distance2 > limit * limit;
            // A re-localization can change attitude alone. Compare the shortest
            // rotation against the measured spin. Sign-flipped q is the same
            // rotation. The two S1154 recordings peak at 10.4 degrees residual.
            const float angle = .35f + (2.f + (spin > angular_speed ? spin : angular_speed)) * dt;
            if (!jump && angle < 3.14159265f) {
                const auto p = Normalize4(previous.rotation);
                const auto q = Normalize4(body.rotation);
                float dot = 0;
                for (unsigned i = 0; i < 4; ++i) dot += p[i]*q[i];
                jump = __builtin_fabsf(dot) < __builtin_cosf(.5f * angle);
            }
        }
        // S1154 can return several plausible poses at its provisional
        // origin, including Updated repeats, before optical relocation.
        // Require a contiguous run spanning ~3 camera periods only on
        // acquisition. A newly predicted pose is not a new measurement.
        if (restart || jump || (!ready && measured - capture > 80'000'000ULL)) {
            ready = false;
            begin = measured;
            observations = 1;
        } else if (!ready && measured > capture) {
            ++observations;
            ready = observations >= 4 && measured - begin >= 90'000'000ULL;
        }
        previous = body;
        epoch = session;
        capture = measured;
        target = predicted;
        speed = magnitude;
        spin = angular_speed;
        return jump ? Discontinuity : ready ? Accept : Confirm;
    }
};

// S1154 already predicts to target, while Quest v74 stamps each received
// field with CLOCK_MONOTONIC (TrackingDataInjection, 0x3ed8). Only advance
// through the measured transport delay. Keep this first-order prediction
// within one 90 Hz interval, even if service discovery or a retry stalls.
inline bool ControllerAtDelivery(HeadPose3D& pose, const std::array<float, 3>& linear,
                                 const std::array<float, 3>& angular,
                                 uint64_t target, uint64_t receipt) {
    if (!ControllerTargetFresh(target, receipt) || !ValidHeadPose(pose)
            || !Finite3(linear) || !Finite3(angular)) return false;
    if (receipt <= target) return true;
    constexpr uint64_t frame = 1'000'000'000ULL / 90;
    const auto elapsed = receipt - target;
    const float dt = float(elapsed < frame ? elapsed : frame) * 1e-9f;
    float speed2 = 0;
    for (unsigned i = 0; i < 3; ++i) {
        pose.position[i] += dt * linear[i];
        speed2 += angular[i] * angular[i];
    }
    if (speed2 > 0) {
        const float rate = __builtin_sqrtf(speed2);
        const float half = .5f * rate * dt;
        const float scale = __builtin_sinf(half) / rate;
        // Angular velocity is already in Quest space. Apply on the left.
        const std::array<float, 4> step{angular[0] * scale, angular[1] * scale,
                                        angular[2] * scale, __builtin_cosf(half)};
        pose.rotation = Normalize4(Multiply4(step, pose.rotation));
    }
    return ValidHeadPose(pose);
}

inline bool CanPublishControllerPose(uint64_t target, uint64_t now, uint64_t sequence,
                                     uint64_t current, bool valid) {
    return valid && sequence == current && ControllerTargetFresh(target, now);
}

// The target is the OEM prediction time, not a receipt timestamp. A delayed
// Binder callback must not turn a queued sample into a new spatial anchor.
inline int RegisterControllerSample(const HeadPose3D& quest_head, const HeadPose3D& vrx_head,
                                    const HeadPose3D& body, uint64_t target, uint64_t now,
                                    HeadPose3D& output, std::array<float, 4>& world_rotation) {
    if (!ControllerTargetFresh(target, now)) return -ESTALE;
    // Keep the full calibrated camera transform. Only the Quest map owns
    // the floor plane, which cannot be copied as a Y height into QVR.
    return AlignControllerBodyToQuest(quest_head, vrx_head, body, output, world_rotation);
}

// S1154 reports gyro axes in the moving controller frame. In contrast,
// its linear velocity is already in the Lenovo tracking frame. Transform
// omega with the complete registered orientation, including the wrist.
inline std::array<float, 3> ControllerAngularVelocityInQuest(
        const HeadPose3D& quest_from_body, const std::array<float, 3>& body_omega) {
    return Rotate3(Normalize4(quest_from_body.rotation), body_omega);
}

inline float HeadRelativeSideY(const HeadPose3D& head, const HeadPose3D& hand) {
    const auto rotation = Multiply4(Inverse4(Normalize4(head.rotation)), Normalize4(hand.rotation));
    return Rotate3(rotation, {1, 0, 0})[1];
}

} // namespace vrx
