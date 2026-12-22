#pragma once
#include <cstdint>

namespace vrx {
// S1154's Nordic vibration command carries a hand selector, duration in
// 100 ms units, and two four-bit intensity fields. The official S1154
// controller test programs establish the 100 ms full-strength words
// 0x8200ff0d (left) and 0x8200ff0e (right).
class ControllerHaptics final {
public:
    static constexpr uint32_t kQuantumMs = 100;
    static constexpr uint32_t kMaximumMs = 3100;
    static constexpr uint32_t kSimplePulseMs = kQuantumMs;

    // Positive durations are rounded up to the hardware's 100 ms quantum.
    // Zero duration or zero intensity produces a hand-specific stop word.
    // Channels are the S1154 receiver channels: 0 left, 1 right.
    static bool encode(unsigned channel, uint32_t duration_ms, uint8_t intensity,
                       uint32_t& command);
};
}  // namespace vrx
