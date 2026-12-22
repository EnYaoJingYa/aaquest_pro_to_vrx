#pragma once

#include <atomic>
#include <fmq/EventFlag.h>
#include <hidl/HidlSupport.h>

namespace vendor::oculus::hardware::sensors::V1_0 {
struct FmqConfig {
    ::android::hardware::hidl_handle event_handle;
    uint32_t read_notification;
    uint32_t write_notification;
};
static_assert(sizeof(FmqConfig) == 24 && offsetof(FmqConfig, read_notification) == 16);
static_assert(offsetof(FmqConfig, write_notification) == 20);
}  // namespace vendor::oculus::hardware::sensors::V1_0

namespace vrx {
using vendor::oculus::hardware::sensors::V1_0::FmqConfig;

// Each queue has one serialized writer. New records may be published while
// the reader keeps its event bit set. The reader alone clears that bit.
class QueueSignal final {
public:
    QueueSignal() = default;
    ~QueueSignal();
    QueueSignal(const QueueSignal&) = delete;
    QueueSignal& operator=(const QueueSignal&) = delete;
    static bool valid(const FmqConfig& config);
    bool attach(const FmqConfig& config);
    bool published();
    bool retry();

private:
    android::hardware::EventFlag* flag = nullptr;
    std::atomic<uint32_t>* word = nullptr;
    uint32_t mask = 0;
    bool pending = false;
};
}  // namespace vrx
