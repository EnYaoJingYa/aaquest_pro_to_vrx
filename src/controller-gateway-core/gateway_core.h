#pragma once
#include <array>
#include <cstddef>
#include <cstdint>

#include "vrx_controller_head_alignment.h"
#include "vrx_controller_haptic.h"
#include "vrx_controller_gateway_buttons.h"

// Offline ABI for a bounded build. This is not the shipped V365 gateway ABI.
#ifdef _WIN32
#define VRX_GATEWAY_CORE_EXPORT
#else
#define VRX_GATEWAY_CORE_EXPORT __attribute__((visibility("default")))
#endif
extern "C" {
VRX_GATEWAY_CORE_EXPORT int gateway_core_align(const vrx::HeadPose3D& quest, const vrx::HeadPose3D& lenovo,
    const vrx::HeadPose3D& body, vrx::HeadPose3D& output, std::array<float,4>& rotation);
VRX_GATEWAY_CORE_EXPORT int gateway_core_predict(const vrx::HeadPose3D& prior, uint64_t prior_ns,
    const vrx::HeadPose3D& current, uint64_t current_ns, uint64_t target_ns, vrx::HeadPose3D& output);
VRX_GATEWAY_CORE_EXPORT int gateway_core_battery(int transport, int32_t level, uint8_t& output);
VRX_GATEWAY_CORE_EXPORT int gateway_core_profile_hand(const std::array<uint64_t,2>& connected,
    bool refreshing, uint64_t address, bool cms, uint8_t policy);
VRX_GATEWAY_CORE_EXPORT int gateway_core_haptic_decode(double seconds, const uint8_t* samples, size_t count,
    bool flag, vrx::ControllerHapticPulse& output);
VRX_GATEWAY_CORE_EXPORT int gateway_core_apply(const std::array<uint8_t,184>& bytes, vrx::GatewayButtonState& output);
VRX_GATEWAY_CORE_EXPORT int gateway_core_clock(uint64_t stamp, int64_t offset, uint64_t& output);
}
