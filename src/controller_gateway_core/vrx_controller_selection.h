#pragma once
#include <array>
#include <cstdint>

namespace vrx {
constexpr int AddressHand(const std::array<uint64_t, 2>& connected, bool refreshing,
                          uint64_t address) {
    if (refreshing || !address || address >= 0xffffffffffffULL ||
            connected[0] == connected[1]) return -1;
    return connected[0] == address ? 0 : connected[1] == address ? 1 : -1;
}

constexpr int ProfileHand(const std::array<uint64_t, 2>& connected, bool refreshing,
                          uint64_t address, bool cms, uint8_t policy) {
    if (!cms || policy != 0) return -1;
    return AddressHand(connected, refreshing, address);
}

// A request selects a physical controller by its v74 address. No radio writes.
class ControllerSelection {
    std::array<uint64_t, 2> enabled_{};
    bool disposed_ = false;
public:
    constexpr bool Set(uint64_t address, bool enable) {
        if (!address || disposed_) return false;
        for (auto& slot : enabled_) {
            if (slot != address) continue;
            if (!enable) slot = 0;
            return true;
        }
        if (!enable) return true;
        for (auto& slot : enabled_) {
            if (slot) continue;
            slot = address;
            return true;
        }
        return false;
    }
    constexpr bool Accepts(uint64_t address) const {
        return address && !disposed_ && (enabled_[0] == address || enabled_[1] == address);
    }
    // Calibration queries precede enable. This read must not select a stream.
    constexpr bool CanQuery(uint64_t address) const {
        return !disposed_ && address != 0 && (address >> 48) == 0;
    }
    constexpr void Dispose() { enabled_ = {}; disposed_ = true; }
};
} // namespace vrx
