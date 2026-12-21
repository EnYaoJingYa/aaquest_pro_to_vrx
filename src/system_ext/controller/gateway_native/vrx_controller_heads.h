#pragma once

#include "vrx_controller_head_alignment.h"

#include <cstdint>
#include <memory>

namespace vrx {

void StartTrackingMonitor();
bool CompatTrace();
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
    // Head registration uses target_ns. SCTRL's publication translation
    // belongs to the optical observation at measurement_ns.
    int Sample(uint64_t target_ns, uint64_t measurement_ns, HeadPose3D& quest_from_head,
               HeadPose3D& lenovo_world_from_head, std::array<float, 3>& publish_delta);

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};

} // namespace vrx
