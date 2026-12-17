#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <optional>

namespace vrx {

struct QvrClient;

// Prefix of the 0xc0-byte VRX 1154 QVR tracking ring record. The source
// sample has no Quest model or Stage coordinates attached to it.
struct QvrHeadSample {
    std::array<float, 4> rotation;
    std::array<float, 3> position;
    uint32_t padding;
    uint64_t timestamp;
    std::array<std::byte, 0x44> other_tracking_data;
    uint16_t tracking_state;
    uint16_t warning_flags;
    uint32_t reserved;
    float quality;
};

using ReadQvrHead = int (*)(QvrClient*, QvrHeadSample**);

static_assert(offsetof(QvrHeadSample, timestamp) == 0x20);
static_assert(offsetof(QvrHeadSample, tracking_state) == 0x6c);
static_assert(offsetof(QvrHeadSample, warning_flags) == 0x6e);
static_assert(offsetof(QvrHeadSample, quality) == 0x74);

// Read through the existing QVR client table. Call under the same lifecycle as
// the owner of the Lenovo connection. Nonzero native results propagate unchanged.
int ReadQvrHeadSnapshot(ReadQvrHead read, QvrClient* client, QvrHeadSample& output);

// These are TRACKER clock data. The caller must supply a freshly observed
// offset and explicitly convert CLOCK_MONOTONIC to the selected runtime's XrTime.
std::optional<uint64_t> QvrTimestampToMonotonic(uint64_t timestamp, int64_t offset);
bool HasFiniteQvrPose(const std::array<float, 4>& rotation, const std::array<float, 3>& position);
bool ValidQvrHead6Dof(const QvrHeadSample& sample);

}  // namespace vrx
