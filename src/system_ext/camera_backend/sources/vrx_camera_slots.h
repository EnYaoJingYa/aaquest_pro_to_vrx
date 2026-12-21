#pragma once

#include <array>
#include <cstdint>
#include <string_view>

namespace vrx {
// Logical phases of the v74 handTracking mode. Lenovo controls physical exposure.
inline constexpr std::array<const char*, 8> kVrxWorldPurposes{
    "iot", "hand", "object", "iobt", "mr_monochrome", "active_slots",
    "constellation", "ambient_controller"};
inline constexpr std::array<uint8_t, 4> kVrxFrameTags{1, 0, 1, 0};

constexpr uint8_t VrxSlotMask(std::string_view purpose) {
    if (purpose == "constellation") return 0x0a;
    if (purpose == "object" || purpose == "ambient_controller") return 0x05;
    if (purpose == "iot" || purpose == "hand" || purpose == "iobt" ||
            purpose == "mr_monochrome") return 0x05;
    if (purpose == "active_slots") return 0x0f;
    return 0;
}

// Lenovo 1154 trinity.txt uses auto,300000:100. The fixed pulse is
// quantized by the OV7251 to 16 lines and ISO 98 on this rig. Do not
// threshold all short exposures: auto exposure can also be very short.
constexpr bool VrxFixedPulse(uint64_t ns, int32_t iso) {
    return ns == 309344 && iso == 98;
}

// v74 libmrengine 0x4cdd70 compares the final processing timestamps.
// Only automatic-exposure pairs can enter the monochrome renderer.
constexpr bool VrxMrPairAllowed(uint64_t left, uint64_t right, uint32_t left_ns,
                                int32_t left_iso, uint32_t right_ns, int32_t right_iso) {
    return left && right && left_ns && right_ns && left_iso > 0 && right_iso > 0 &&
           !VrxFixedPulse(left_ns, left_iso) && !VrxFixedPulse(right_ns, right_iso) &&
           (left > right ? left - right : right - left) <= 20000;
}

// Anchor all clients to the same tracking counter even after gaps.
constexpr int VrxSlotForFrame(uint8_t mask, int64_t tracking_frame) {
    if (tracking_frame < 0) return -1;
    const int slot = static_cast<int>(tracking_frame % 4);
    return (mask & (1u << slot)) ? slot : -1;
}

constexpr int VrxExposureSlot(uint8_t mask, int64_t counter, bool fixed_pulse) {
    if (counter < 0) return -1;
    // QVR may start in either phase. Advance the logical phase by one
    // when fixed frames are even. Never renumber or retime native frames.
    const int phase = static_cast<int>(counter % 4);
    return VrxSlotForFrame(mask, phase + ((phase & 1) != int(fixed_pulse)));
}
} // namespace vrx
