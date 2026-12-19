#pragma once
#include "vrx_controller_ring.h"
#include <limits>

namespace vrx {
// v74 SyncBoss::StreamingSession +0x9d124 and ControllerProviderEndpoint
// +0xe8470. Native controller IMU axes are preserved at the HAL boundary.
// This packet is not a pose, and needs no head or grip transform.
struct alignas(8) ControllerImuPacket {
    uint64_t address;
    uint64_t tracking_ns;
    uint64_t processing_ns;
    uint64_t arrival_ns;
    uint64_t reserved;
    float temperature;
    std::array<float, 3> acceleration;
    std::array<float, 3> gyro;
    uint8_t auxiliary_present;
    uint8_t padding[3];
    std::array<float, 6> auxiliary;
};
static_assert(sizeof(ControllerImuPacket) == 96 &&
              offsetof(ControllerImuPacket, temperature) == 0x28 &&
              offsetof(ControllerImuPacket, acceleration) == 0x2c &&
              offsetof(ControllerImuPacket, gyro) == 0x38 &&
              offsetof(ControllerImuPacket, auxiliary_present) == 0x44 &&
              offsetof(ControllerImuPacket, auxiliary) == 0x48);

inline int EncodeControllerImu(const NordicImuSample& sample, uint64_t address,
                              uint64_t arrival, ControllerImuPacket& packet) {
    if (!address || address >= 0xffffffffffffULL || !sample.stamp_ns) return -ENODATA;
    // Nordic packs a radio sequence byte into the 8 low bits. Preserve the
    // remaining timestamp and reject packets outside the current host epoch.
    const uint64_t capture = sample.stamp_ns & ~uint64_t{255};
    if (!capture || capture > arrival || arrival - capture > 100000000ULL) return -ESTALE;
    for (float v : sample.acceleration) if (!std::isfinite(v)) return -EBADMSG;
    for (float v : sample.gyro) if (!std::isfinite(v)) return -EBADMSG;
    // VRX 1154 exports neither controller die temperature nor a third vector.
    // Explicit missing temperature, no auxiliary vector (v74 0x2349c/b8/bc).
    packet = {address, capture, capture, arrival, 0,
              std::numeric_limits<float>::quiet_NaN(),
              sample.acceleration, sample.gyro, 0, {}, {}};
    return 0;
}
} // namespace vrx
