#pragma once
#include <cerrno>
#include <cstdint>

namespace vrx {
// Only for a validated INordic #19 slot. In VRX 1154 a successful HIDL
// reply carries -1 while the slot cursor is negative. A transport -1 is
// EPERM, never that sentinel. Do not overwrite a caller's output on error.
constexpr int DecodeNordicBatteryReply(int transport, int32_t level, uint8_t& percent) {
    if (transport != 0) return transport;
    if (level == -1) return -ENODATA;
    if (level < 0) return level;
    if (level > 10) return -ERANGE;
    percent = static_cast<uint8_t>(level * 10);
    return 0;
}
}  // namespace vrx
