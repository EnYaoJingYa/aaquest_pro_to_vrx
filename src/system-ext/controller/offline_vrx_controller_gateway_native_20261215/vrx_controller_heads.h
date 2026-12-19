#pragma once

#include "vrx_controller_head_alignment.h"

#include <cstdint>
#include <memory>

namespace vrx {

class ControllerHeadReader {
public:
    ControllerHeadReader();
    ~ControllerHeadReader();

    ControllerHeadReader(const ControllerHeadReader&) = delete;
    ControllerHeadReader& operator=(const ControllerHeadReader&) = delete;

    int Start();
    void Stop();

    // Returns both head poses at the same CLOCK_MONOTONIC target.
    int Sample(uint64_t target_ns, HeadPose3D& quest_from_head,
               HeadPose3D& lenovo_world_from_head);

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};

} // namespace vrx
