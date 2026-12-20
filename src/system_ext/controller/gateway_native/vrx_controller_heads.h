#pragma once

#include "vrx_controller_head_alignment.h"

#include <cstdint>
#include <memory>

namespace vrx {

void StartTrackingMonitor();
uint64_t TrackingEpoch();
bool TrackingFrozen();

class ControllerHeadReader {
public:
    ControllerHeadReader();
    ~ControllerHeadReader();

    ControllerHeadReader(const ControllerHeadReader&) = delete;
    ControllerHeadReader& operator=(const ControllerHeadReader&) = delete;

    int Start();
    void Stop();
    void ProbeMountedQvr(uint64_t now);

    // Positive sentinel, distinct from transport errors (negative errno).
    static constexpr int SessionReset = 1;
    static constexpr int Frozen = 2;
    // Returns both head poses at the same CLOCK_MONOTONIC target.
    int Sample(uint64_t target_ns, HeadPose3D& quest_from_head,
               HeadPose3D& lenovo_world_from_head);

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};

} // namespace vrx
