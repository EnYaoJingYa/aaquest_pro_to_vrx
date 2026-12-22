#pragma once

#include "vrx_queue_signal.h"

#include <fmq/EventFlag.h>

namespace vrx {

// FmqConfig carries a separate ashmem event-flag fd for the v74 camera
// transport. It is distinct from EventFlag's in-queue counter word.
class CameraWakeSignal {
public:
    CameraWakeSignal() = default;
    ~CameraWakeSignal();
    CameraWakeSignal(const CameraWakeSignal&) = delete;
    CameraWakeSignal& operator=(const CameraWakeSignal&) = delete;

    bool Attach(const vendor::oculus::hardware::sensors::V1_0::FmqConfig& config);
    int Wake();
    void Reset();

private:
    android::hardware::hidl_handle backing_;
    android::hardware::EventFlag* event_ = nullptr;
    uint32_t write_mask_ = 0;
};

// Creates the service-owned recycle notification returned by prepareStream.
int MakeCameraRecycleSignal(
    vendor::oculus::hardware::sensors::V1_0::FmqConfig& output);
}  // namespace vrx
