#pragma once

#include <atomic>

#include "vrx_meta_imu.h"
#include <fmq/EventFlag.h>

namespace vrx {

// The v74 producer uses a separate EventFlag FD supplied in FmqConfig, mapped
// at offset zero. It does NOT use the data queue's optional EventFlag word.
class MetaFmqSignal {
public:
    MetaFmqSignal() = default;
    ~MetaFmqSignal();
    MetaFmqSignal(const MetaFmqSignal&) = delete;
    MetaFmqSignal& operator=(const MetaFmqSignal&) = delete;

    int Initialize(const meta::FmqConfig& config);
    int Wake();
    int RetryPendingWriteWake(const std::atomic<bool>& dead);
    int WakeRead();
    // Bounded wait for the peer's write notification, on this queue's own
    // EventFlag. The owner must keep the mapping alive through the wait.
    int WaitWrite(int64_t timeout_ns);
    void Reset();

private:
    ::android::hardware::hidl_handle backing_;
    ::android::hardware::EventFlag* event_ = nullptr;
    uint32_t write_notification_ = 0;
    uint32_t read_notification_ = 0;
};
} // namespace vrx
