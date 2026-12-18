// Synthetic direct callback / in-memory tests of the production space bridge.
// No headset, XR runtime, hardware calibration, or real boundary state.
#include "vrx_space_bridge.h"

#include <array>
#include <cassert>
#include <cerrno>
#include <cmath>
#include <cstring>
#include <limits>

#ifdef NDEBUG
#error Assertions must stay enabled in this fixture.
#endif

namespace {

constexpr XrSpaceLocationFlags kTracked = XR_SPACE_LOCATION_ORIENTATION_VALID_BIT |
    XR_SPACE_LOCATION_POSITION_VALID_BIT | XR_SPACE_LOCATION_ORIENTATION_TRACKED_BIT |
    XR_SPACE_LOCATION_POSITION_TRACKED_BIT;
constexpr XrQuaternionf kUnit{0, 0, 0, 1};
constexpr float kSin45 = 0.70710678118f;
constexpr XrQuaternionf kYaw90{0, kSin45, 0, kSin45};
constexpr XrPosef kIdentity{kUnit, {0, 0, 0}};
constexpr XrTime kTime = 900;

int head_handle;
int stage_handle;
int session_handle;

struct Driver {
    XrResult locate_result = XR_SUCCESS;
    XrResult bounds_result = XR_SUCCESS;
    XrSpaceLocationFlags flags = kTracked;
    XrPosef stage_from_head{kUnit, {1, 2, 3}};
    XrExtent2Df dimensions{4, 6};
    int locate_calls = 0;
    int bounds_calls = 0;
};

Driver driver;

XrSpace HeadSpace() { return reinterpret_cast<XrSpace>(&head_handle); }
XrSpace StageSpace() { return reinterpret_cast<XrSpace>(&stage_handle); }
XrSession Session() { return reinterpret_cast<XrSession>(&session_handle); }

XRAPI_ATTR XrResult XRAPI_CALL Locate(XrSpace head, XrSpace base, XrTime time,
                                     XrSpaceLocation* location) {
    assert(head == HeadSpace() && base == StageSpace() && time == kTime);
    assert(location && location->type == XR_TYPE_SPACE_LOCATION);
    ++driver.locate_calls;
    location->locationFlags = driver.flags;
    location->pose = driver.stage_from_head;
    return driver.locate_result;
}

XRAPI_ATTR XrResult XRAPI_CALL Bounds(XrSession session, XrReferenceSpaceType space,
                                     XrExtent2Df* dimensions) {
    assert(session == Session() && space == XR_REFERENCE_SPACE_TYPE_STAGE && dimensions);
    ++driver.bounds_calls;
    *dimensions = driver.dimensions;  // A non-success result must not trust these numbers.
    return driver.bounds_result;
}

void Near(float actual, float expected) { assert(std::abs(actual - expected) < 1e-5f); }

void Point(const XrVector3f& actual, const XrVector3f& expected) {
    Near(actual.x, expected.x);
    Near(actual.y, expected.y);
    Near(actual.z, expected.z);
}

void Rotation(const XrQuaternionf& actual, const XrQuaternionf& expected) {
    const float dot = actual.x * expected.x + actual.y * expected.y +
        actual.z * expected.z + actual.w * expected.w;
    Near(std::abs(dot), 1);  // Quaternions q and -q represent the same rotation.
}

vrx::HeadObservation Raw() {
    return {{XR_TYPE_SPACE_LOCATION, nullptr, kTracked, {kUnit, {7, 2, 5}}}, kTime};
}

XrResult ReadStage(vrx::QuestStage& value) {
    return vrx::ReadStage(Locate, Bounds, Session(), HeadSpace(), StageSpace(), Raw(), value);
}

void CheckBoundsAndRawStageTransform() {
    driver = {};
    vrx::QuestStage stage{};
    assert(ReadStage(stage) == XR_SUCCESS);
    assert(driver.locate_calls == 1 && driver.bounds_calls == 1);
    assert(stage.valid && stage.active_boundary);
    Point(stage.raw_from_stage.position, {6, 0, 2});
    Rotation(stage.raw_from_stage.orientation, kUnit);
    Near(stage.width, 4);
    Near(stage.depth, 6);

    driver.bounds_result = XR_SPACE_BOUNDS_UNAVAILABLE;
    assert(ReadStage(stage) == XR_SUCCESS);
    assert(stage.valid && !stage.active_boundary);
    Point(stage.raw_from_stage.position, {6, 0, 2});
    Near(stage.width, 0);
    Near(stage.depth, 0);

    driver.bounds_result = XR_SUCCESS;
    driver.dimensions.height = std::numeric_limits<float>::quiet_NaN();
    assert(ReadStage(stage) == XR_SUCCESS);
    assert(stage.valid && !stage.active_boundary);
    Near(stage.width, 0);
    Near(stage.depth, 0);

    // Simulate a new stage origin by changes to the runtime callback, not by
    // sending a recenter command or changing any physical safety state.
    driver.dimensions = {4, 6};
    driver.stage_from_head.orientation = kYaw90;
    assert(ReadStage(stage) == XR_SUCCESS);
    assert(stage.valid && stage.active_boundary);
    Point(stage.raw_from_stage.position, {10, 0, 4});
    Rotation(stage.raw_from_stage.orientation, {0, -kSin45, 0, kSin45});

    driver.bounds_result = XR_ERROR_RUNTIME_FAILURE;
    assert(ReadStage(stage) == XR_ERROR_RUNTIME_FAILURE);
    assert(!stage.valid && !stage.active_boundary && stage.width == 0 && stage.depth == 0);
    const int prior_bounds_calls = driver.bounds_calls;
    driver.locate_result = XR_ERROR_HANDLE_INVALID;
    assert(ReadStage(stage) == XR_ERROR_HANDLE_INVALID);
    assert(driver.bounds_calls == prior_bounds_calls && !stage.valid && !stage.active_boundary);

    driver = {};
    driver.flags &= ~XR_SPACE_LOCATION_POSITION_TRACKED_BIT;
    assert(ReadStage(stage) == XR_SUCCESS);
    assert(!stage.valid && !stage.active_boundary);
}

template <typename Value>
Value Field(const std::byte* data, size_t offset) {
    Value value{};
    std::memcpy(&value, data + offset, sizeof(value));
    return value;
}

void CheckReferenceEpochChange() {
    // Inspect only values emitted by the production writer into owned memory.
    alignas(uint32_t) std::array<std::byte, vrx::QuestHeadRegion::size> data{};
    vrx::QvrMetaHeadPublisher publisher(data.data());
    const auto packet = [&]() {
        return data.data() + 8 + (Field<uint32_t>(data.data(), 4) & 1) *
            sizeof(vrx::QuestHeadRegion::Sample);
    };
    const auto tracked = [&]() { return Field<uint8_t>(packet(), 0) != 0; };

    vrx::QvrMetaFrame frame{};
    frame.calibration = vrx::QvrHeadCalibration{{}, {}, 0.5f};
    frame.odometry_from_lenovo_world = {kUnit, {1, 0, 0}};
    frame.reference_from_odometry = kIdentity;
    frame.tracking_generation = 8;
    frame.odometry_id.fill(std::byte{1});
    frame.tracker_offset_ns = 17;
    vrx::QvrHeadSample sample{};
    sample.rotation = {0, 0, 0, 1};
    sample.position = {1, 2, 3};
    sample.tracking_state = 1u << 2;
    sample.quality = 0.9f;
    constexpr uint64_t kStep = 5'000'000;
    const auto push = [&](uint64_t capture) {
        sample.timestamp = capture + frame.tracker_offset_ns;
        frame.capture_qvr_ns = sample.timestamp;
        return publisher.Update(sample, frame, capture, 2 * kStep);
    };

    assert(push(kStep) == -EAGAIN && !tracked());
    assert(push(2 * kStep) == -EAGAIN && !tracked());
    assert(push(3 * kStep) == 0 && tracked());
    Point(Field<XrVector3f>(packet(), 0x20), {-1, 1, 3});
    Rotation(Field<XrQuaternionf>(packet(), 0x10), kUnit);
    assert(Field<int64_t>(packet(), 0x60) == 3 * kStep);

    frame.tracking_generation = 9;
    frame.reference_from_odometry = {kYaw90, {10, 0, 0}};
    assert(push(4 * kStep) == -EAGAIN && !tracked());
    assert(Field<int64_t>(packet(), 0x60) == -1);
    assert(push(5 * kStep) == -EAGAIN && !tracked());
    assert(push(6 * kStep) == 0 && tracked());
    assert(Field<uint32_t>(packet(), 8) == 9);
    Point(Field<XrVector3f>(packet(), 0x20), {13, 1, 1});
    Rotation(Field<XrQuaternionf>(packet(), 0x10), kYaw90);
    Point(Field<XrVector3f>(packet(), 0x38), {0, 0, 0});  // No recenter velocity spike.
    Point(Field<XrVector3f>(packet(), 0x50), {0, 0, 0});
    assert(Field<int64_t>(packet(), 0x60) == 6 * kStep);

    frame.odometry_id.fill(std::byte{2});  // Independent epoch change.
    assert(push(7 * kStep) == -EAGAIN && !tracked());
    assert(push(8 * kStep) == -EAGAIN && !tracked());
    assert(push(9 * kStep) == 0 && tracked());
    const auto id = Field<decltype(frame.odometry_id)>(packet(), 0x70);
    assert(id == frame.odometry_id);

    ++sample.timestamp;  // Frame no longer describes this exact capture.
    assert(publisher.Update(sample, frame, 10 * kStep, 2 * kStep) == -ENODATA);
    assert(!tracked() && Field<int64_t>(packet(), 0x60) == -1);
}

}  // namespace

int main() {
    CheckBoundsAndRawStageTransform();
    CheckReferenceEpochChange();
}
