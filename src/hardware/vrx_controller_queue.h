#pragma once
#include "vrx_observation.h"
#include "vrx_queue_signal.h"
#include <fmq/MessageQueue.h>
#include <memory>

namespace vrx {
enum class Delivery {
    delivered, bad_sample, out_of_order, queue_full, notification_pending, unchanged
};

template<class Record>
using Queue = android::hardware::MessageQueue<Record, android::hardware::kSynchronizedReadWrite>;
template<class Record>
using Descriptor = android::hardware::MQDescriptor<Record, android::hardware::kSynchronizedReadWrite>;

// Never reset a subscriber's existing read/write counters on attach.
template<class Record>
bool valid_descriptor(const Descriptor<Record>& descriptor) {
    return descriptor.isHandleValid() && descriptor.getQuantum() == sizeof(Record) &&
           descriptor.getFlags() == android::hardware::kSynchronizedReadWrite;
}
}  // namespace vrx
