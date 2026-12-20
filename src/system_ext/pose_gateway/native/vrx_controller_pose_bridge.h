#pragma once
#include "vrx_controller_alignment.h"
#include "vrx_sensor_time.h"
#include <cerrno>
#include <cmath>
#include <cstring>

namespace vrx {
// OEM 1154 pose ring. Unlike the IMU ring, the right hand is first.
// Preserve status as a float; a nonzero number is NOT proof of tracking.
struct PoseEvidence {
    int64_t capture_ns;
    float status;
    float quality;
    int32_t cursor;
    unsigned hand;
};
constexpr int controller_pose_bytes = 27208;
inline int ReadPoseEvidence(const void* memory, size_t bytes, unsigned hand, PoseEvidence& out) {
    out = {};
    if (!memory || bytes != controller_pose_bytes || hand > 1 ||
        reinterpret_cast<uintptr_t>(memory) % alignof(int32_t)) return -EINVAL;
    const unsigned ring = 1 - hand;
    const auto* index = static_cast<const int32_t*>(memory) + ring;
    const int cursor = __atomic_load_n(index, __ATOMIC_ACQUIRE);
    if (cursor == -1) return -ENOTCONN;
    if (cursor < 0 || cursor >= 100) return -EPROTO;
    struct Entry { double seconds; float payload[32]; } entry;
    static_assert(sizeof(Entry) == 136);
    const auto* p = static_cast<const uint8_t*>(memory) + 8 + (100 * ring + cursor) * sizeof(Entry);
    std::memcpy(&entry, p, sizeof(entry));
    __atomic_thread_fence(__ATOMIC_ACQUIRE);
    if (cursor != __atomic_load_n(index, __ATOMIC_ACQUIRE)) return -EAGAIN;
    if (!(entry.seconds > 0 && entry.seconds < 9e9) || !std::isfinite(entry.payload[23]) ||
        !std::isfinite(entry.payload[24])) return -EBADMSG;
    const auto ns = static_cast<int64_t>(entry.seconds * 1e9);
    if (ns <= 0 || entry.payload[24] <= 0) return -ENODATA;
    out = {ns, entry.payload[23], entry.payload[24], cursor, hand};
    return 0;
}

// Lenovo 1154 feedPose passes the ring seconds unchanged to SCTRL.
// getPoseWithPrediction converts the caller's MONOTONIC target to BOOTTIME.
// Its prediction lead/lag is not part of the observation timestamp.
// Require one physical observation and compatible clock brackets on both
// sides of prediction. A suspend can change BOOTTIME - MONOTONIC.
inline int64_t CorrelatePoseClock(const int64_t (&a)[7], const int64_t (&b)[7],
                                  int64_t max_age_ns) {
    // Each snapshot: capture, status bits, quality bits, index, low, high, now.
    for (unsigned i = 0; i < 4; ++i) if (a[i] != b[i]) return -EAGAIN;
    if (a[0] <= 0 || max_age_ns <= 0 || a[6] <= 0 || b[6] < a[6]) return -ESTALE;
    for (const auto* snapshot : {a, b}) {
        if (snapshot[4] < 0 || snapshot[5] < snapshot[4] ||
            snapshot[5] - snapshot[4] > static_cast<int64_t>(sensor_clock_bracket_max_ns))
            return -ESTALE;
    }
    const auto low = std::max(a[4], b[4]);
    const auto high = std::min(a[5], b[5]);
    if (low > high || a[0] <= high) return -ESTALE;
    // Even the earliest possible measurement must still be fresh. Even the
    // latest must precede the first read, not merely the prediction target.
    if (a[0] - low > a[6] || b[6] - (a[0] - high) > max_age_ns) return -ESTALE;
    return a[0] - (low + (high - low) / 2);
}

// Bounded window used by the gateway's diagnostic probe. The native VRX
// predictor consumes the newest ring sample during the call; a normal ring
// advance between the before/after evidence reads must not turn a valid
// pose into -EAGAIN. Keep the first capture as the conservative measurement
// timestamp, require monotonic bounded advance, and still reject suspend,
// stale data, future captures and torn same-capture writes.
inline int64_t CorrelatePoseClockWindow(const int64_t (&a)[7], const int64_t (&b)[7],
                                        int64_t max_age_ns, int64_t max_advance_ns) {
    if (a[0] <= 0 || b[0] <= 0 || max_age_ns <= 0 || max_advance_ns < 0 ||
        a[6] <= 0 || b[6] < a[6]) return -ESTALE;
    if (b[0] < a[0] || b[0] - a[0] > max_advance_ns) return -ESTALE;
    // A new timestamp must belong to the next physical slot, including
    // 99 -> 0. Never associate a torn or skipped ring write with prediction.
    if (a[3] < 0 || a[3] >= 100 || b[3] < 0 || b[3] >= 100) return -EPROTO;
    if (b[0] != a[0] && b[3] != (a[3] + 1) % 100) return -EAGAIN;
    if (b[0] == a[0] &&
        (a[1] != b[1] || a[2] != b[2] || a[3] != b[3])) return -EAGAIN;
    for (const auto* snapshot : {a, b}) {
        if (snapshot[4] < 0 || snapshot[5] < snapshot[4] ||
            snapshot[5] - snapshot[4] > static_cast<int64_t>(sensor_clock_bracket_max_ns))
            return -ESTALE;
    }
    const auto low = std::max(a[4], b[4]);
    const auto high = std::min(a[5], b[5]);
    if (low > high || a[0] <= high) return -ESTALE;
    if (a[0] - low > a[6] || b[0] - low > b[6]) return -ESTALE;
    if (b[6] - (a[0] - high) > max_age_ns ||
        b[6] - (b[0] - high) > max_age_ns) return -ESTALE;
    return a[0] - (low + (high - low) / 2);
}

// Frame pose order is Quest head, Lenovo head, plugin grip, plugin aim.
// Each pose is xyzw + position in metres; source/caller owns clock conversion,
// verified tracking flags and the common calibrated head reference point.
inline int ResolveControllerPose(const float (&poses)[28], const int64_t (&meta)[13],
                                float prediction_quality, float (&out)[14]) {
    for (float& f : out) f = 0;
    const auto& [hand, type, head_epoch, hand_epoch, quest_ns, lenovo_ns, target_ns,
                 measurement_ns, max_age_ns, quest_flags, lenovo_flags, hand_flags, connected] = meta;
    if (hand < 0 || hand > 1 || type != 2 - hand ||
        head_epoch <= 0 || head_epoch > UINT32_MAX || hand_epoch != head_epoch ||
        quest_ns <= 0 || quest_ns != lenovo_ns || quest_ns != target_ns ||
        measurement_ns <= 0 || measurement_ns > quest_ns || max_age_ns <= 0 || quest_ns - measurement_ns > max_age_ns ||
        quest_flags <= 0 || lenovo_flags <= 0 || hand_flags <= 0 || connected != 1) return -ESTALE;
    if (!(prediction_quality > 0 && prediction_quality <= 1)) return -ENODATA;

    auto location = [&](int start, int64_t flags) {
        return XrSpaceLocation{XR_TYPE_SPACE_LOCATION, nullptr, static_cast<XrSpaceLocationFlags>(flags),
            {{poses[start], poses[start+1], poses[start+2], poses[start+3]},
             {poses[start+4], poses[start+5], poses[start+6]}}};
    };
    const auto resolved = AlignControllerToQuest({
        {location(0, quest_flags), quest_ns}, {location(7, lenovo_flags), lenovo_ns},
        {location(14, hand_flags), location(21, hand_flags), target_ns},
        measurement_ns, max_age_ns, prediction_quality, static_cast<uint32_t>(head_epoch),
        static_cast<uint32_t>(hand_epoch), static_cast<unsigned>(hand),
        static_cast<unsigned>(type), connected == 1});
    if (!resolved) return -ENODATA;
    auto emit = [&](int start, const XrPosef& pose) {
        out[start] = pose.orientation.x;
        out[start+1] = pose.orientation.y;
        out[start+2] = pose.orientation.z;
        out[start+3] = pose.orientation.w;
        out[start+4] = pose.position.x;
        out[start+5] = pose.position.y;
        out[start+6] = pose.position.z;
    };
    emit(0, resolved->grip.pose);
    emit(7, resolved->aim.pose);
    return 0;
}
} // namespace vrx
