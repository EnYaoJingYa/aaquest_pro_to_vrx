// Host-only fixtures from simple geometric coordinates. No device data.
#include "vrx_controller_alignment.h"
#include "vrx_qvr_head.h"
#include "vrx_space_bridge.h"

#include <array>
#include <cassert>
#include <cerrno>
#include <cmath>
#include <cstring>
#include <limits>

#ifdef NDEBUG
#error This fixture requires active assertions.
#endif

namespace {

constexpr XrSpaceLocationFlags kTracked = XR_SPACE_LOCATION_ORIENTATION_VALID_BIT |
    XR_SPACE_LOCATION_POSITION_VALID_BIT | XR_SPACE_LOCATION_ORIENTATION_TRACKED_BIT |
    XR_SPACE_LOCATION_POSITION_TRACKED_BIT;
constexpr XrQuaternionf kIdentityRotation{0, 0, 0, 1};
constexpr XrQuaternionf kHalfTurnY{0, 1, 0, 0};
constexpr XrPosef kIdentityPose{kIdentityRotation, {0, 0, 0}};
constexpr XrTime kFrameTime = 200;

bool Near(float actual, float expected) {
    return std::abs(actual - expected) < 1e-5f;
}

void CheckPoint(const XrVector3f& actual, const XrVector3f& expected) {
    assert(Near(actual.x, expected.x));
    assert(Near(actual.y, expected.y));
    assert(Near(actual.z, expected.z));
}

vrx::HeadObservation Head(const XrQuaternionf& rotation, const XrVector3f& point) {
    return {{XR_TYPE_SPACE_LOCATION, nullptr, kTracked, {rotation, point}}, kFrameTime};
}

void CheckStageAndController() {
    auto raw = Head(kHalfTurnY, {4, 5, 6});
    auto stage = Head(kIdentityRotation, {2, 0, -1});
    auto floor = vrx::ConvertStage({raw, stage, {3, 2}, true});
    assert(floor.valid && floor.active_boundary);
    assert(floor.width == 3 && floor.depth == 2);
    // A 180-degree yaw negates the stage X/Z coordinates and preserves Y.
    CheckPoint(floor.raw_from_stage.position, {6, 5, 5});
    assert(Near(std::abs(floor.raw_from_stage.orientation.y), 1));

    const auto unavailable = vrx::ConvertStage({raw, stage, {3, 2}, false});
    assert(unavailable.valid && !unavailable.active_boundary);
    assert(unavailable.width == 0 && unavailable.depth == 0);
    const auto invalid_bounds = vrx::ConvertStage(
        {raw, stage, {3, std::numeric_limits<float>::quiet_NaN()}, true});
    assert(invalid_bounds.valid && !invalid_bounds.active_boundary);
    auto stale_head = stage;
    --stale_head.time;
    assert(!vrx::ConvertStage({raw, stale_head}).valid);
    auto untracked = raw;
    untracked.location.locationFlags &= ~XR_SPACE_LOCATION_POSITION_TRACKED_BIT;
    assert(!vrx::ConvertStage({untracked, stage}).valid);

    vrx::ControllerFrame frame{};
    frame.quest_head = raw;
    frame.lenovo_head = stage;
    frame.lenovo_controller = {
        Head(kIdentityRotation, {1, 2, 3}).location,
        Head(kIdentityRotation, {-1, 2, 4}).location,
        kFrameTime,
    };
    frame.last_measurement = kFrameTime - 2;
    frame.maximum_age = 2;
    frame.quality = 0.75f;
    frame.head_generation = 7;
    frame.controller_generation = 7;
    frame.hand = 0;
    frame.plugin_type = 2;
    frame.connected = true;

    const auto aligned = vrx::AlignControllerToQuest(frame);
    assert(aligned && aligned->time == kFrameTime);
    assert(vrx::HasTrackedPose(aligned->grip) && vrx::HasTrackedPose(aligned->aim));
    CheckPoint(aligned->grip.pose.position, {5, 7, 2});
    CheckPoint(aligned->aim.pose.position, {7, 7, 1});
    const auto rejects = [&frame](auto update) {
        auto changed = frame;
        update(changed);
        assert(!vrx::AlignControllerToQuest(changed));
    };
    rejects([](auto& input) { input.connected = false; });
    rejects([](auto& input) { input.hand = 1; });
    rejects([](auto& input) { ++input.controller_generation; });
    rejects([](auto& input) { --input.last_measurement; });
    rejects([](auto& input) { ++input.lenovo_controller.time; });
    rejects([](auto& input) { input.lenovo_controller.aim.locationFlags = 0; });
    rejects([](auto& input) { input.quality = std::numeric_limits<float>::quiet_NaN(); });
}

vrx::QvrHeadSample HeadSample() {
    vrx::QvrHeadSample sample{};
    sample.rotation = {0, 0, 0, 1};
    sample.position = {1, 2, 3};
    sample.timestamp = 1;
    sample.tracking_state = 1u << 2;
    sample.quality = 0.75f;
    return sample;
}

void CheckHeadMathAndClock() {
    auto sample = HeadSample();
    const vrx::QvrHeadCalibration generic{{0, 0, 0}, {1, 0, 0}, 0.5f};
    const auto pose = vrx::CalibrateQvrHead(sample, generic);
    assert(pose);
    // The fixed Z-axis basis change maps (x, y, z) to (-y, x, z).
    // With neutral correction angles the two rotations cancel for the
    // orientation and the unit input offset contributes +1 to output X.
    CheckPoint(pose->position, {-1, 1, 3});
    assert(Near(std::abs(pose->orientation.w), 1));
    sample.quality = 0.25f;
    assert(!vrx::CalibrateQvrHead(sample, generic));
    sample.quality = 0.75f;
    sample.position[0] = std::numeric_limits<float>::infinity();
    assert(!vrx::CalibrateQvrHead(sample, generic));

    assert(vrx::QvrTimestampToMonotonic(20, 7) == 13);
    assert(vrx::QvrTimestampToMonotonic(20, -7) == 27);
    assert(!vrx::QvrTimestampToMonotonic(20, 21));
    assert(!vrx::QvrTimestampToMonotonic(std::numeric_limits<uint64_t>::max(), -1));
}

template <typename T>
T LoadField(const std::byte* region, size_t offset) {
    T value{};
    std::memcpy(&value, region + offset, sizeof(value));
    return value;
}

void CheckPublicationLifecycle() {
    constexpr size_t kGuard = 4;
    constexpr std::byte kSentinel{0xee};
    alignas(uint32_t) std::array<std::byte, vrx::QuestHeadRegion::size + 2 * kGuard> storage;
    storage.fill(kSentinel);
    auto* region = storage.data() + kGuard;
    vrx::QvrMetaHeadPublisher writer(region);
    constexpr size_t kLatestVersion = sizeof(uint32_t);
    constexpr size_t kLatestSamples = 2 * sizeof(uint32_t);
    constexpr size_t kSampleBytes = sizeof(vrx::QuestHeadRegion::Sample);
    constexpr size_t kTrackedField = 0;
    constexpr size_t kPositionField = 0x20;
    constexpr size_t kCaptureTimeField = 0x60;
    const auto latest = [&]() {
        return region + kLatestSamples +
            (LoadField<uint32_t>(region, kLatestVersion) & 1u) * kSampleBytes;
    };
    assert(LoadField<int64_t>(latest(), kCaptureTimeField) == -1);

    auto sample = HeadSample();
    vrx::QvrMetaFrame frame{};
    frame.tracker_offset_ns = 40;
    frame.calibration = vrx::QvrHeadCalibration{{}, {}, 0.5f};
    frame.odometry_from_lenovo_world = kIdentityPose;
    frame.reference_from_odometry = kIdentityPose;
    frame.odometry_id.fill(std::byte{1});  // Synthetic epoch marker, not a device identifier.
    frame.tracking_generation = 1;
    constexpr uint64_t kStep = 5'000'000;
    constexpr uint64_t kMaxAge = 2 * kStep;
    const auto publish = [&](uint64_t capture, uint64_t now) {
        sample.timestamp = capture + frame.tracker_offset_ns;
        frame.capture_qvr_ns = sample.timestamp;
        return writer.Update(sample, frame, now, kMaxAge);
    };

    assert(publish(kStep, kStep) == -EAGAIN);
    assert(publish(2 * kStep, 2 * kStep) == -EAGAIN);
    assert(publish(3 * kStep, 3 * kStep) == 0);
    assert(latest()[kTrackedField] == std::byte{1});
    assert(LoadField<int64_t>(latest(), kCaptureTimeField) == 3 * kStep);
    CheckPoint(LoadField<XrVector3f>(latest(), kPositionField), {-2, 1, 3});

    assert(publish(3 * kStep, 3 * kStep) == -EAGAIN);  // No duplicate sample.
    assert(publish(3 * kStep, 6 * kStep) == -ENODATA);  // Stale.
    assert(latest()[kTrackedField] == std::byte{0});
    assert(LoadField<int64_t>(latest(), kCaptureTimeField) == -1);

    ++frame.tracking_generation;
    assert(publish(kStep, kStep) == -EAGAIN);  // Fresh epoch may restart its clock.
    assert(publish(2 * kStep, 2 * kStep) == -EAGAIN);
    assert(publish(3 * kStep, 3 * kStep) == 0);
    frame.calibration.reset();
    assert(publish(4 * kStep, 4 * kStep) == -ENODATA);
    assert(latest()[kTrackedField] == std::byte{0});
    for (size_t i = 0; i < kGuard; ++i) {
        assert(storage[i] == kSentinel);
        assert(storage[storage.size() - 1 - i] == kSentinel);
    }
}

}  // namespace

int main() {
    CheckStageAndController();
    CheckHeadMathAndClock();
    CheckPublicationLifecycle();
}
