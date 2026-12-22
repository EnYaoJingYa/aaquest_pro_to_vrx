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
    const unsigned channel = stream.cursor.channel;
    const auto& previous = last[channel];
    const uint64_t tick = frame.observation.receiver_ns;
    if (frame.generation < previous.generation ||
        (frame.generation == previous.generation && tick <= previous.tick))
        return Delivery::out_of_order;
    auto& slot = pending[channel];
    if (frame.generation < slot.stamp.generation ||
        (frame.generation == slot.stamp.generation && tick < slot.stamp.tick))
        return Delivery::out_of_order;
    if (frame.generation != slot.stamp.generation || tick != slot.stamp.tick) {
        __builtin_memcpy(data.metadata, metadata.bytes, sizeof(data.metadata));
        slot = {{frame.generation, tick}, data};
    }
    // If only one slot became free, a constantly publishing hand must
    // not starve the final release on the opposite side.
    if (first != channel && pending[first].stamp.generation) commit(first);
    return commit(channel);
}

Delivery ButtonWriter::commit(unsigned channel) {
    auto& slot = pending[channel];
    if (!queue.write(&slot.data)) return Delivery::queue_full;
    // Commit precedes notification. A failed wake must never enqueue the same
    // edge twice. Only retry the notification in that case.
    last[channel] = slot.stamp;
    slot.stamp = {};
    first = channel ^ 1;
    return signal.published() ? Delivery::delivered : Delivery::notification_pending;
}

bool ButtonWriter::flush() {
    const unsigned start = first;
    for (unsigned i = 0; i < 2; ++i) {
        const unsigned channel = start ^ i;
        if (pending[channel].stamp.generation && commit(channel) == Delivery::queue_full) break;
    }
    return notify() && !pending[0].stamp.generation && !pending[1].stamp.generation;
}
}  // namespace vrx
