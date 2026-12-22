#pragma once
#include "vrx_controller_queue.h"

namespace vrx {
// v74 prepareStream element, distinct from the SDK's converted 96 bytes.
// A caller must provide a calibrated observation and its real clock fields.
// The unclassified bytes are preserved from the producer, never inferred here.
struct HandImuData {
    uint64_t controller_id;
    int64_t capture;
    int64_t capture_in_processing_clock;
    uint8_t metadata[16];
    float temperature;
    float acceleration[3];
    float angular_rate[3];
    uint8_t magnetic_valid;
    uint8_t alignment[3];
    float magnetic[3];
    uint8_t tail[12];
};
static_assert(sizeof(HandImuData) == 96 && offsetof(HandImuData, temperature) == 40);
static_assert(offsetof(HandImuData, acceleration) == 44 && offsetof(HandImuData, angular_rate) == 56);
static_assert(offsetof(HandImuData, magnetic_valid) == 68 && offsetof(HandImuData, magnetic) == 72);

using HandImuQueue = Queue<HandImuData>;
using HandImuDescriptor = Descriptor<HandImuData>;

// One writer per subscription, shared by both hands. The caller serializes
// use and keeps the source generation and receiver tick with the payload.
class HandImuWriter final {
public:
    static std::unique_ptr<HandImuWriter> attach(const HandImuDescriptor& descriptor,
                                                 const FmqConfig& config);
    Delivery send(const VrxHandStream& stream, const VrxHandFrame& frame, const VrxReceiver& receiver,
                  uint64_t generation, uint64_t receiver_ns, const HandImuData& record);
    bool notify() { return signal.retry(); }

private:
    explicit HandImuWriter(const HandImuDescriptor& descriptor) : queue(descriptor, false) {}
    struct Last {
        uint64_t generation, tick;
        int64_t capture, processing;
    };
    HandImuQueue queue;
    QueueSignal signal;
    Last last[2]{};
};
}  // namespace vrx
