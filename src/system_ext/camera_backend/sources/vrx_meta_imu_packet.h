#pragma once

#include <array>
#include <cstdint>

namespace vrx {

// Wire fields read by the original v74 transformImuData, in original order.
// v74 Sensor<Imu>::eventHandler writes tracking time, the same capture time
// mapped to processing time, then the host time observed on packet arrival.
// The hardware codec supplies device-frame acceleration in m/s² and angular
// velocity in rad/s, in the order used by the original ImuAcquisition.
struct MetaImuPacketValues {
    uint64_t capture_tracking_ns;
    uint64_t capture_processing_ns;
    uint64_t arrival_processing_ns;
    float temperature;
    std::array<float, 3> acceleration_m_s2;
    std::array<float, 3> angular_velocity_rad_s;
};

struct MetaHostImuMeasurement {
    uint64_t capture_monotonic_ns;
    uint64_t arrival_monotonic_ns;
    float temperature;
    std::array<float, 3> acceleration_m_s2;
    std::array<float, 3> angular_velocity_rad_s;
};

using MetaImuPacket = std::array<uint8_t, 72>;

// Output stays unchanged on failure. This is a serializer, not a complete
// AndroidImuSample codec: the caller must resolve all input field semantics.
extern "C" int VrxEncodeMetaImuPacket(const MetaImuPacketValues* input,
                                     MetaImuPacket* output) noexcept;
extern "C" int VrxEncodeMetaHostImuPacket(const MetaHostImuMeasurement* input,
                                         MetaImuPacket* output) noexcept;
} // namespace vrx
