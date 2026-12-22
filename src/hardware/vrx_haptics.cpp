#include "vrx_haptics.h"

namespace vrx {
bool ControllerHaptics::encode(unsigned channel, uint32_t duration_ms, uint8_t intensity,
                               uint32_t& command) {
    if (channel > 1 || duration_ms > kMaximumMs) return false;
    // S1154 reserves low bits 1 and 2 for the left and right controllers.
    const uint32_t selector = channel ? 2u : 1u;
    constexpr uint32_t kVibrate = 0x82000004u;
    const uint32_t base = kVibrate | selector;
    if (!duration_ms || !intensity) {
        command = base;
        return true;
    }
    const uint32_t quanta = (duration_ms + kQuantumMs - 1) / kQuantumMs;
    if (!quanta || quanta > 31) return false;
    uint32_t level = (uint32_t(intensity) * 15u + 127u) / 255u;
    if (!level) level = 1;
    command = base | (quanta << 3) | (level << 8) | (level << 12);
    return true;
}
}  // namespace vrx
