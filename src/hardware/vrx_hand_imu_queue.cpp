#include "vrx_hand_imu_queue.h"

namespace vrx {
std::unique_ptr<HandImuWriter> HandImuWriter::attach(const HandImuDescriptor& descriptor,
                                                    const FmqConfig& config) {
    if (!QueueSignal::valid(config) || !valid_descriptor(descriptor)) return nullptr;
    std::unique_ptr<HandImuWriter> writer(new HandImuWriter(descriptor));
    if (!writer->queue.isValid() || !writer->queue.getQuantumCount() ||
        !writer->signal.attach(config)) return nullptr;
    return writer;
}

Delivery HandImuWriter::send(const VrxHandStream& stream, const VrxHandFrame& frame,
                             const VrxReceiver& receiver, uint64_t generation, uint64_t receiver_ns,
                             const HandImuData& record) {
    if (generation != frame.generation || receiver_ns != frame.observation.receiver_ns ||
        record.controller_id != frame.controller_id ||
        vrx_validate_frame(&stream, &frame, &receiver) != kOk) return Delivery::bad_sample;
    const auto channel = stream.cursor.channel;

    // No pressure, battery or optical validity gate on an inertial sample.
    if (record.capture <= 0 || record.capture_in_processing_clock <= 0 ||
        uint64_t(record.capture_in_processing_clock) > receiver_ns ||
        !__builtin_isfinite(record.temperature) || record.magnetic_valid > 1) return Delivery::bad_sample;
    for (unsigned i = 0; i < 3; ++i) {
        if (!__builtin_isfinite(record.acceleration[i]) || !__builtin_isfinite(record.angular_rate[i]) ||
            (record.magnetic_valid && !__builtin_isfinite(record.magnetic[i]))) return Delivery::bad_sample;
    }

    auto& previous = last[channel];
    if (generation < previous.generation ||
        (generation == previous.generation && (receiver_ns <= previous.tick ||
         record.capture <= previous.capture || record.capture_in_processing_clock <= previous.processing)))
        return Delivery::out_of_order;
    if (!queue.write(&record)) return Delivery::queue_full;
    previous = {generation, receiver_ns, record.capture, record.capture_in_processing_clock};
    return signal.published() ? Delivery::delivered : Delivery::notification_pending;
}
}  // namespace vrx
