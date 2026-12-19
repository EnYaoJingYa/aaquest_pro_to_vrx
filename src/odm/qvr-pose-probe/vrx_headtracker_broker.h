#pragma once

#include <chrono>
#include <memory>

#include "vrx_space_bridge.h"

namespace vrx {

// The service keeps this single writer alive across capture sessions.
// TrackingLost invalidates the current pose without releasing the region.
class QuestHeadBroker {
public:
    QuestHeadBroker();
    ~QuestHeadBroker();
    QuestHeadBroker(const QuestHeadBroker&) = delete;
    QuestHeadBroker& operator=(const QuestHeadBroker&) = delete;

    int Register();
    bool WaitForAllocation(std::chrono::milliseconds timeout);
    bool Ping();
    int Publish(const QvrHeadSample& sample, const QvrMetaFrame& frame,
                uint64_t now_monotonic_ns, uint64_t max_age_ns);
    void TrackingLost();

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};

}  // namespace vrx
