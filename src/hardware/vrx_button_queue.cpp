#include "vrx_button_queue.h"

namespace vrx {
std::unique_ptr<ButtonWriter> ButtonWriter::attach(const ButtonDescriptor& descriptor,
                                                   const FmqConfig& config) {
    if (!QueueSignal::valid(config) || !valid_descriptor(descriptor)) return nullptr;
    std::unique_ptr<ButtonWriter> writer(new ButtonWriter(descriptor));
    if (!writer->queue.isValid() || !writer->queue.getQuantumCount() ||
        !writer->signal.attach(config)) return nullptr;
    return writer;
}

Delivery ButtonWriter::send(const VrxHandStream& stream, const VrxHandFrame& frame,
                            const VrxReceiver& receiver, const ButtonMetadata& metadata) {
    VrxButtonData data{};
    if (vrx_button_fields(&stream, &frame, &receiver, &data) != kOk) return Delivery::bad_sample;
    auto& previous = last[stream.cursor.channel];
    const uint64_t tick = frame.observation.receiver_ns;
    if (frame.generation < previous.generation ||
        (frame.generation == previous.generation && tick <= previous.tick))
        return Delivery::out_of_order;
    __builtin_memcpy(data.metadata, metadata.bytes, sizeof(data.metadata));
    if (!queue.write(&data)) return Delivery::queue_full;
    // Commit precedes notification. A failed wake must never enqueue the same
    // edge twice. Only retry the notification in that case.
    previous = {frame.generation, tick};
    return signal.published() ? Delivery::delivered : Delivery::notification_pending;
}
}  // namespace vrx
