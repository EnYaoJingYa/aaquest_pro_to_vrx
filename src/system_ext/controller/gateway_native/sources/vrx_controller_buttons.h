#pragma once
#include "vrx_controller_imu.h"

namespace vrx {
// v74 service 9d18c -> e855c -> 102708. The five native 64-bit masks
// become 32-bit on the HIDL wire. Analog values start at byte 60.
struct ControllerButtons {
    uint32_t clicks, touches, proximity, touches_alt, proximity_alt;
    float x, y, squeeze, trigger;
    bool operator==(const ControllerButtons&) const = default;
};
struct ControllerButtonPacket {
    uint64_t address, tracking_ns, processing_ns, arrival_ns, reserved;
    ControllerButtons controls;
    uint32_t padding;
};
static_assert(sizeof(ControllerButtonPacket) == 80 &&
              offsetof(ControllerButtonPacket, controls) == 40 &&
              offsetof(ControllerButtons, x) == 20);

// S1154 relaxed triggers can alternate between raw 10 and 9.
// Filter only the lowest trigger quantization step, never grip or touch.
constexpr float VrxTriggerPressure(float level) {
    return level <= 0.10001f ? 0.f : level;
}

inline int EncodeButtons(const NordicImuSample& sample, unsigned hand,
                         const ControllerImuPacket& imu, ControllerButtonPacket& packet) {
    if (hand > 1 || sample.buttons > 15 || sample.touches > 15 ||
        !(sample.stick_x >= 0 && sample.stick_x <= 15) ||
        !(sample.stick_y >= 0 && sample.stick_y <= 15) ||
        !(sample.squeeze >= 0 && sample.squeeze <= 15) ||
        !(sample.trigger >= 0 && sample.trigger <= 15)) return -EBADMSG;
    // 1154 libcontroller_helper 29cc and ShadowCreatorDevice.javaUpdateEvent_Oculus.
    // Bit 1 means X on the left but B on the right. Bit 2 means Y or A.
    const uint32_t b = sample.buttons, t = sample.touches;
    const auto action0 = hand ? 4u : 2u;
    const auto action1 = hand ? 2u : 4u;
    const uint32_t clicks = (b & 1u) | ((b & action0) ? 4u : 0u) |
                            ((b & action1) ? 8u : 0u) | ((b & 8u) ? 32u : 0u);
    const uint32_t touch = ((t & 1u) ? (hand ? 4u : 8u) : 0u) |
                           ((t & 8u) ? (hand ? 8u : 4u) : 0u) |
                           ((t & 2u) ? 32u : 0u) | ((t & 4u) ? 16u : 0u);
    const auto axis = [](float raw) {
        const float value = (raw / 15.f - .5f) * 2.f;
        return std::fabs(value) < .1f ? 0.f : value;
    };
    // Same polarity as the plugin, clamped at the v74 endpoints.
    const auto pressure = [](float raw) { return raw >= 10.f ? 0.f : (10.f - raw) / 10.f; };
    packet = {imu.address, imu.tracking_ns, imu.processing_ns, imu.arrival_ns, 0,
              {clicks, touch, 0, touch, 0, axis(sample.stick_x), axis(sample.stick_y),
               pressure(sample.squeeze), VrxTriggerPressure(pressure(sample.trigger))}, 0};
    return 0;
}
} // namespace vrx
