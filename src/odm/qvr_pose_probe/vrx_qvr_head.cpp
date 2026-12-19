#include "vrx_qvr_head.h"

#include <cerrno>
#include <cmath>
#include <cstring>
#include <limits>

namespace vrx {

int ReadQvrHeadSnapshot(ReadQvrHead read, QvrClient* client, QvrHeadSample& output) {
    output = {};
    if (!read || !client) {
        return -EINVAL;
    }
    QvrHeadSample* shared = nullptr;
    const int result = read(client, &shared);
    if (result != 0) {
        return result;
    }
    if (!shared) {
        return -ENODATA;
    }
    // The vendor call chooses a published ring slot. Detect a slot that the
    // writer started to reuse while this client was copying the prefix.
    const uint64_t before = __atomic_load_n(&shared->timestamp, __ATOMIC_ACQUIRE);
    QvrHeadSample snapshot;
    std::memcpy(&snapshot, shared, sizeof(snapshot));
    __atomic_thread_fence(__ATOMIC_ACQ_REL);
    const uint64_t after = __atomic_load_n(&shared->timestamp, __ATOMIC_ACQUIRE);
    if (before != after || snapshot.timestamp != before) {
        return -EAGAIN;
    }
    output = snapshot;
    return 0;
}

std::optional<uint64_t> QvrTimestampToMonotonic(uint64_t timestamp, int64_t offset) {
    if (offset >= 0) {
        const auto nonnegative = static_cast<uint64_t>(offset);
        return timestamp >= nonnegative ? std::optional<uint64_t>(timestamp - nonnegative) : std::nullopt;
    }
    const auto magnitude = static_cast<uint64_t>(-(offset + 1)) + 1;
    if (timestamp > std::numeric_limits<uint64_t>::max() - magnitude) {
        return std::nullopt;
    }
    return timestamp + magnitude;
}

bool HasFiniteQvrPose(const std::array<float, 4>& rotation, const std::array<float, 3>& position) {
    double squared_norm = 0;
    for (float component : rotation) {
        squared_norm += static_cast<double>(component) * component;
    }
    return std::abs(squared_norm - 1.0) < 0.02 &&
        std::isfinite(position[0]) && std::isfinite(position[1]) && std::isfinite(position[2]);
}

bool ValidQvrHead6Dof(const QvrHeadSample& sample) {
    constexpr uint16_t position_tracked = 1u << 2;
    return sample.timestamp != 0 && (sample.tracking_state & position_tracked) != 0 &&
        std::isfinite(sample.quality) && sample.quality > 0 && HasFiniteQvrPose(sample.rotation, sample.position);
}

}  // namespace vrx
