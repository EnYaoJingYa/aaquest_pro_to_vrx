// Android compile-only wrapper of the historical codec, with no device calls.
#include "vrx_controller_pose_input.h"
extern "C" int vrx_pose_decode_leaf(const std::array<uint8_t,184>& data, vrx::ControllerGatewayPose& output) {
    return vrx::DecodeControllerGatewayPose(data, output);
}
extern "C" int vrx_body_encode_leaf(uint64_t address, int64_t stamp, const vrx::ControllerGatewayPose& pose, vrx::ControllerPoseInput& output) {
    return vrx::EncodeControllerBodyPose(address, stamp, pose.body, pose.linear_velocity, pose.angular_velocity,
        pose.linear_acceleration, pose.angular_acceleration, pose.quality, output);
}
