#include "vrx_meta_imu_packet.h"
#include "vrx_sensor_time.h"

#include <cerrno>
#include <cmath>
#include <cstddef>
#include <cstring>
#include <limits>

namespace vrx {
namespace {
// The producer copies 16 constant bytes into offsets 24..39. These are wire
// metadata, not fabricated sensor readings. Preserve the original bit pattern.
struct WireImuPacket {
    uint64_t capture_tracking_ns;
    uint64_t capture_processing_ns;
    uint64_t arrival_processing_ns;
    uint64_t metadata0;
    uint64_t metadata1;
    float temperature;
    std::array<float, 3> acceleration_m_s2;
    std::array<float, 3> angular_velocity_rad_s;
    uint32_t padding;
};
static_assert(sizeof(MetaImuPacketValues) == 56);
static_assert(sizeof(WireImuPacket) == 72);
static_assert(offsetof(WireImuPacket, temperature) == 40);
static_assert(offsetof(WireImuPacket, acceleration_m_s2) == 44);
static_assert(offsetof(WireImuPacket, angular_velocity_rad_s) == 56);
static_assert(offsetof(WireImuPacket, padding) == 68);
} // namespace

int VrxEncodeMetaImuPacket(const MetaImuPacketValues* input, MetaImuPacket* output) noexcept {
    if (!input || !output) return -EINVAL;
    if (input->capture_tracking_ns == 0 || input->capture_processing_ns == 0 ||
            input->arrival_processing_ns == 0 ||
            !std::isfinite(input->temperature)) return -ENODATA;
    if (input->arrival_processing_ns < input->capture_processing_ns) return -ESTALE;
    for (size_t axis = 0; axis < 3; ++axis) {
        if (!std::isfinite(input->acceleration_m_s2[axis]) ||
                !std::isfinite(input->angular_velocity_rad_s[axis]))
            return -ENODATA;
    }
    const WireImuPacket record{input->capture_tracking_ns, input->capture_processing_ns,
        input->arrival_processing_ns,
        0, std::numeric_limits<uint64_t>::max(), input->temperature,
        input->acceleration_m_s2, input->angular_velocity_rad_s, 0};
    std::memcpy(output->data(), &record, sizeof(record));
    return 0;
}

int VrxEncodeMetaHostImuPacket(const MetaHostImuMeasurement* input, MetaImuPacket* output) noexcept {
    if (!input || !output) return -EINVAL;
    uint64_t tracking_ns = 0;
    const int mapped = MetaTrackingTimeFromHostCapture(input->capture_monotonic_ns,
        input->arrival_monotonic_ns, tracking_ns);
    if (mapped) return mapped;
    const MetaImuPacketValues record{tracking_ns, input->capture_monotonic_ns,
        input->arrival_monotonic_ns, input->temperature,
        input->acceleration_m_s2, input->angular_velocity_rad_s};
    return VrxEncodeMetaImuPacket(&record, output);
}
} // namespace vrx
