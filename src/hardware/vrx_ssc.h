#pragma once
#include "vrx_imu.h"

#include <array>
#include <functional>
#include <memory>

namespace vrx {
struct ImuDevice {
    std::array<std::array<uint64_t, 2>, 3> ids;
    float motion_hz;
    float temperature_hz;
};

bool discover_imu(ImuDevice& device);

// Destroying a session closes the physical subscriptions and joins callbacks.
struct Session {
    virtual bool live() = 0;
    virtual ~Session() = default;
};
using Publish = std::function<void(const VrxImuPacket&)>;
std::unique_ptr<Session> start_imu(const ImuDevice& device, Publish publish);
}  // namespace vrx
