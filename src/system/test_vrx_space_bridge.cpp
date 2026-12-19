#include "vrx_space_bridge.h"
#include "vrx_controller_alignment.h"
#include "vrx_qvr_head.h"
#include "vrx_quest_head_region.h"

#include <cassert>
#include <cerrno>
#include <cmath>
#include <limits>

int main() {
    constexpr XrSpaceLocationFlags tracked = XR_SPACE_LOCATION_ORIENTATION_VALID_BIT |
        XR_SPACE_LOCATION_POSITION_VALID_BIT | XR_SPACE_LOCATION_ORIENTATION_TRACKED_BIT |
        XR_SPACE_LOCATION_POSITION_TRACKED_BIT;
    // 90 degrees around Y means the stage +X direction is raw -Z.
    const float half = std::sqrt(0.5f);
    vrx::StageObservation input;
    input.raw_from_head = {{XR_TYPE_SPACE_LOCATION, nullptr, tracked,
        {{0, half, 0, half}, {8, 5, 5}}}, 180};
    input.stage_from_head = {{XR_TYPE_SPACE_LOCATION, nullptr, tracked,
        {{0, 0, 0, 1}, {2, 3, 0}}}, 180};
    input.bounds = {4, 3};
    input.bounds_available = true;
    const auto stage = vrx::ConvertStage(input);
    assert(stage.valid && stage.active_boundary && stage.width == 4 && stage.depth == 3);
    assert(std::abs(stage.raw_from_stage.position.x - 8) < 0.001f);
    assert(std::abs(stage.raw_from_stage.position.y - 2) < 0.001f);
    assert(std::abs(stage.raw_from_stage.position.z - 7) < 0.001f);
    assert(std::abs(stage.raw_from_stage.orientation.y - half) < 0.001f);

    {
        vrx::ControllerFrame frame{input.raw_from_head, input.stage_from_head,
            {input.stage_from_head.location, input.stage_from_head.location, 180},
            175, 5, 0.9f, 1, 1, 0, 2, true};
        frame.lenovo_controller.grip.pose.position.x += 1;
        frame.lenovo_controller.aim.pose.position.z -= 1;
        const auto result = vrx::AlignControllerToQuest(frame);
        assert(result && result->time == 180);
        assert(std::abs(result->grip.pose.position.z - 4) < 0.001f);
        assert(std::abs(result->aim.pose.position.x - 7) < 0.001f);
        assert(std::abs(result->aim.pose.orientation.y - half) < 0.001f);
        frame.hand = 1;
        assert(!vrx::AlignControllerToQuest(frame));
        frame.plugin_type = 1;
        assert(vrx::AlignControllerToQuest(frame));
        auto reject = [&](auto change) {
            auto copy = frame;
            change(copy);
            assert(!vrx::AlignControllerToQuest(copy));
        };
        reject([](auto& f) { f.connected = false; });
        reject([](auto& f) { f.quality = 0; });
        reject([](auto& f) { f.quality = std::numeric_limits<float>::quiet_NaN(); });
        reject([](auto& f) { f.last_measurement = 174; });
        reject([](auto& f) { f.last_measurement = 181; });
        reject([](auto& f) { f.head_generation++; });
        reject([](auto& f) { f.lenovo_head.time++; });
        reject([](auto& f) { f.lenovo_controller.time++; });
        reject([](auto& f) { f.lenovo_controller.aim.locationFlags = 0; });
        reject([](auto& f) { f.quest_head.location.locationFlags = 0; });
        reject([](auto& f) { f.lenovo_controller.grip.pose.orientation = {}; });
    }

    input.bounds.width = std::numeric_limits<float>::quiet_NaN();
    const auto no_boundary = vrx::ConvertStage(input);
    assert(no_boundary.valid && !no_boundary.active_boundary && no_boundary.width == 0 && no_boundary.depth == 0);
    ++input.stage_from_head.time;
    assert(!vrx::ConvertStage(input).valid);
    --input.stage_from_head.time;
    input.stage_from_head.location.locationFlags &= ~XR_SPACE_LOCATION_POSITION_TRACKED_BIT;
    assert(!vrx::ConvertStage(input).valid);

    const auto session = reinterpret_cast<XrSession>(1);
    const auto grip = reinterpret_cast<XrSpace>(2);
    const auto aim = reinterpret_cast<XrSpace>(3);
    const auto base = reinterpret_cast<XrSpace>(4);
    const auto locate = +[](XrSpace space, XrSpace requested_base, XrTime time, XrSpaceLocation* out) {
        assert(requested_base == reinterpret_cast<XrSpace>(4) && time == 180);
        out->pose.position.x = space == reinterpret_cast<XrSpace>(2) ? 2.0f : 3.0f;
        return XR_SUCCESS;
    };
    vrx::ControllerObservation controller;
    assert(vrx::ReadController(locate, {grip, aim}, base, 180, controller) == XR_SUCCESS);
    assert(controller.grip.pose.position.x == 2 && controller.aim.pose.position.x == 3);
    assert(!vrx::HasTrackedPose(controller.grip));
    assert(vrx::ReadController(locate, {grip, aim}, base, 0, controller) == XR_ERROR_TIME_INVALID);
    assert(controller.time == 0 && controller.grip.locationFlags == 0);

    const auto perf = +[](XrSession s, XrPerfSettingsDomainEXT domain, XrPerfSettingsLevelEXT level) {
        assert(s == reinterpret_cast<XrSession>(1));
        assert(domain == XR_PERF_SETTINGS_DOMAIN_GPU_EXT && level == XR_PERF_SETTINGS_LEVEL_SUSTAINED_LOW_EXT);
        return XR_ERROR_SESSION_NOT_RUNNING;
    };
    assert(vrx::RequestPerformance(perf, session, XR_PERF_SETTINGS_DOMAIN_GPU_EXT,
                                   XR_PERF_SETTINGS_LEVEL_SUSTAINED_LOW_EXT) == XR_ERROR_SESSION_NOT_RUNNING);
    assert(vrx::RequestPerformance(nullptr, session, XR_PERF_SETTINGS_DOMAIN_GPU_EXT,
                                   XR_PERF_SETTINGS_LEVEL_SUSTAINED_LOW_EXT) == XR_ERROR_FUNCTION_UNSUPPORTED);

    static vrx::QvrHeadSample sample{};
    sample.rotation = {0, 0, 0, 1};
    sample.timestamp = 1200;
    sample.tracking_state = 4;
    sample.quality = 0.9f;
    const auto read = +[](vrx::QvrClient*, vrx::QvrHeadSample** data) {
        *data = &sample;
        return 0;
    };
    auto* qvr = reinterpret_cast<vrx::QvrClient*>(1);
    vrx::QvrHeadSample snapshot;
    assert(vrx::ReadQvrHeadSnapshot(read, qvr, snapshot) == 0);
    assert(vrx::ValidQvrHead6Dof(snapshot) && snapshot.position[0] == 0);
    sample.tracking_state = 0;
    assert(vrx::ReadQvrHeadSnapshot(read, qvr, snapshot) == 0 && !vrx::ValidQvrHead6Dof(snapshot));
    assert(vrx::ReadQvrHeadSnapshot(read, nullptr, snapshot) == -EINVAL && snapshot.timestamp == 0);
    assert(vrx::QvrTimestampToMonotonic(1200, 200) == 1000);
    assert(vrx::QvrTimestampToMonotonic(1200, -200) == 1400);
    assert(!vrx::QvrTimestampToMonotonic(10, 20));
    assert(!vrx::QvrTimestampToMonotonic(UINT64_MAX, -2));

    alignas(uint32_t) std::array<std::byte, vrx::QuestHeadRegion::size> mapping;
    vrx::QuestHeadRegion region(mapping.data());
    const auto read_u32 = [&](size_t offset) {
        uint32_t value;
        std::memcpy(&value, mapping.data() + offset, sizeof(value));
        return value;
    };
    region.InitializeUntracked();
    assert(read_u32(0) == 0 && read_u32(4) == 0);
    assert(read_u32(0x68) == UINT32_MAX && read_u32(0x148 + 4 + 0x60) == UINT32_MAX);
    assert(read_u32(0x15a0) == 1 && read_u32(0x15a4) == 1 && read_u32(0x15ac) == 0);

    vrx::QuestHeadRegion::Sample packet;
    packet.fill(std::byte{0x42});
    region.PublishLatest(packet);
    assert(read_u32(0) == 1 && read_u32(4) == 1);
    assert(read_u32(0x8) == 0 && read_u32(0xa8) == 0x42424242);
    assert(read_u32(0x144) == 0);
    packet.fill(std::byte{0x63});
    region.PublishLatest(packet);
    assert(read_u32(0) == 2 && read_u32(4) == 2);
    assert(read_u32(0x8) == 0x63636363 && read_u32(0xa8) == 0x42424242);

    for (unsigned i = 1; i <= 33; ++i) {
        packet.fill(static_cast<std::byte>(i));
        region.PublishHistory(packet);
    }
    assert(read_u32(0x148) == 66);
    assert(read_u32(0x14c) == 0x20202020 && read_u32(0x1ec) == 0x21212121);
    assert(read_u32(0x288) == 0x21212121 && read_u32(0x154c) == 0);
    region.PublishTrackingState(3);
    assert(read_u32(0x15a0) == 2 && read_u32(0x15a4) == 2 && read_u32(0x15a8) == 3);

    vrx::QvrMetaHeadPublisher publisher(mapping.data());
    sample.tracking_state = 4;
    // Values obtained from VRX persist and evaluated by the original
    // ComputePoseTransformations ARM64 routine for an identity QVR sample.
    const vrx::QvrHeadCalibration factory{
        {0.16471373f, 0.66121107f, -0.60463429f},
        {0.066192277f, 0.013267667f, 0.035291297f},
        0.7f,
    };
    const auto calibrated = vrx::CalibrateQvrHead(sample, factory);
    assert(calibrated && std::abs(calibrated->position.x - 0.06642936f) < 1e-6f);
    assert(std::abs(calibrated->position.y - 0.01297485f) < 1e-6f);
    assert(std::abs(calibrated->position.z - 0.03495308f) < 1e-6f);
    const auto& rotation = calibrated->orientation;
    assert(std::abs(2 * (rotation.z * rotation.x - rotation.w * rotation.y) + 0.00275285f) < 1e-6f);
    assert(std::abs(2 * (rotation.z * rotation.y + rotation.w * rotation.x) + 0.01156970f) < 1e-6f);
    sample.quality = 0.69f;
    assert(!vrx::CalibrateQvrHead(sample, factory));
    sample.quality = 0.9f;

    const XrPosef identity{{0, 0, 0, 1}, {0, 0, 0}};
    vrx::QvrMetaFrame frame;
    frame.tracker_offset_ns = 200;
    frame.calibration = vrx::QvrHeadCalibration{{}, {1, 0, 0}, 0.7f};
    frame.odometry_from_lenovo_world = identity;
    frame.reference_from_odometry = {{0, 0, 1, 0}, {1, 2, 3}};
    frame.odometry_id[0] = std::byte{0x33};
    constexpr uint64_t max_age = 30'000'000;
    const auto publish = [&](uint64_t capture, float qvr_x) {
        sample.timestamp = capture + frame.tracker_offset_ns;
        sample.position = {qvr_x, 0, 0};
        frame.capture_qvr_ns = sample.timestamp;
        assert(vrx::ReadQvrHeadSnapshot(read, qvr, snapshot) == 0);
        return publisher.Update(snapshot, frame, capture, max_age);
    };
    assert(publish(10'000'000, 0.03f) == -EAGAIN);
    assert(publish(20'000'000, 0.02f) == -EAGAIN);
    sample.rotation = {0, 0, 0, -1};  // Equivalent quaternion sign.
    assert(publish(30'000'000, 0) == 0);
    const auto latest = [&]() { return 0x8 + (read_u32(4) & 1) * 0xa0; };
    const auto read_float = [&](size_t offset) {
        float value;
        std::memcpy(&value, mapping.data() + offset, sizeof(value));
        return value;
    };
    assert(mapping[latest()] == std::byte{1} && read_u32(latest() + 4) == 0x8f);
    assert(read_u32(latest() + 0x60) == 30'000'000 && read_u32(latest() + 0x68) == 30'000'000);
    assert(std::abs(read_float(latest() + 0x20)) < 1e-5f);
    assert(std::abs(read_float(latest() + 0x24) - 2) < 1e-5f);
    assert(read_float(latest() + 0x90) == 1 && read_float(latest() + 0x94) == 2);
    assert(std::abs(read_float(latest() + 0x3c) - 2.5f) < 1e-4f);
    assert(std::abs(read_float(latest() + 0x54) - 100) < 0.01f);
    assert(std::abs(read_float(latest() + 0x34)) < 1e-6f);
    assert(mapping[latest() + 0x70] == std::byte{0x33});
    assert(publisher.Update(snapshot, frame, 30'000'000, max_age) == -EAGAIN);
    assert(read_u32(4) == 1);
    assert(publisher.Update(snapshot, frame, 60'000'001, max_age) == -ENODATA);
    assert(mapping[latest()] == std::byte{0} && read_u32(latest() + 0x60) == UINT32_MAX);
    assert(publish(70'000'000, 0) == -EAGAIN);
    assert(publish(80'000'000, 0) == -EAGAIN);
    assert(publish(90'000'000, 0) == 0);
    ++frame.tracking_generation;
    assert(publish(100'000'000, 3) == -EAGAIN);
    assert(mapping[latest()] == std::byte{0});
    assert(publish(110'000'000, 3) == -EAGAIN);
    assert(publish(120'000'000, 3) == 0);
    assert(std::abs(read_float(latest() + 0x3c)) < 1e-6f);
    sample.tracking_state = 0;
    assert(publish(130'000'000, 3) == -ENODATA);
    assert(mapping[latest()] == std::byte{0});
    // A restarted tracker may establish a different time origin. A sample
    // from it must clear old derivatives instead of being rejected forever.
    sample.tracking_state = 4;
    ++frame.tracking_generation;
    frame.odometry_id[0] = std::byte{0x34};
    assert(publish(10'000'000, -2) == -EAGAIN);
    assert(publish(20'000'000, -2) == -EAGAIN);
    assert(publish(30'000'000, -2) == 0);
    assert(mapping[latest() + 0x70] == std::byte{0x34});
    assert(std::abs(read_float(latest() + 0x3c)) < 1e-6f);

    // A non-uniform stream with constant angular acceleration. The factory
    // test transform conjugates native X into Meta's head-local Y.
    ++frame.tracking_generation;
    frame.odometry_id[0] = std::byte{0x35};
    frame.reference_from_odometry = identity;
    constexpr float yaw_acceleration = 24.0f;
    const auto yaw_sample = [&](uint64_t offset_ns) {
        const auto t = static_cast<double>(offset_ns) / 1e9;
        const auto half_angle = yaw_acceleration * t * t / 4;
        sample.rotation = {static_cast<float>(std::sin(half_angle)), 0, 0,
                           static_cast<float>(std::cos(half_angle))};
        return publish(50'000'000 + offset_ns, 0);
    };
    assert(yaw_sample(0) == -EAGAIN);
    assert(yaw_sample(8'000'000) == -EAGAIN);
    assert(yaw_sample(21'000'000) == 0);
    assert(std::abs(read_float(latest() + 0x30) - 0.504f) < 1e-4f);
    assert(std::abs(read_float(latest() + 0x48) - yaw_acceleration) < 0.01f);
    assert(yaw_sample(27'000'000) == 0);
    assert(std::abs(read_float(latest() + 0x30) - 0.648f) < 1e-4f);
    assert(std::abs(read_float(latest() + 0x48) - yaw_acceleration) < 0.01f);
}
