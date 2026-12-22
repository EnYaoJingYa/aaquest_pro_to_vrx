#include "vrx_state_queue.h"

namespace vrx {
std::unique_ptr<StateWriter> StateWriter::attach(const StateDescriptor& descriptor,
                                                const FmqConfig& config) {
    if (!QueueSignal::valid(config) || !valid_descriptor(descriptor)) return nullptr;
    std::unique_ptr<StateWriter> writer(new StateWriter(descriptor));
    if (!writer->queue.isValid() || !writer->queue.getQuantumCount() ||
        !writer->signal.attach(config)) return nullptr;
    return writer;
}

Delivery StateWriter::sample(const VrxHandStream& stream, const VrxHandFrame& frame,
                             const VrxReceiver& receiver, uint32_t mask) {
    const auto channel = stream.cursor.channel;
    if (channel > 1) return Delivery::bad_sample;
    return publish(channel, observed[channel].sample(stream, frame, receiver, mask));
}

Delivery StateWriter::disconnect(uint32_t channel, uint64_t generation) {
    if (channel > 1) return Delivery::bad_sample;
    return publish(channel, observed[channel].disconnect(generation));
}

Delivery StateWriter::publish(uint32_t channel, Delivery change) {
    if (change != Delivery::delivered && change != Delivery::unchanged) return change;
    if (change == Delivery::delivered) pending[channel] = true;
    if (!pending[channel]) return Delivery::unchanged;

    const auto& target = observed[channel];
    auto& previous = sent[channel];
    // A slow subscriber may have missed entire sessions. Only retire the
    // identity it saw, and do that before reporting any later session.
    if (previous.info.connected &&
        (!target.info.connected || previous.generation != target.generation)) {
        auto retired = previous;
        retired.disconnect(previous.generation);
        if (!queue.write(&retired.info)) return Delivery::queue_full;
        previous = retired;
        pending[channel] = target.info.connected;
        return signal.published() ? Delivery::delivered : Delivery::notification_pending;
    }
    // Coalesce unsent battery updates and sessions that came and went
    // without ever being announced to this reader.
    if (target.info.connected == previous.info.connected &&
        target.info.battery_percent == previous.info.battery_percent) {
        pending[channel] = false;
        return Delivery::unchanged;
    }
    if (!queue.write(&target.info)) return Delivery::queue_full;
    previous = target;
    pending[channel] = false;
    return signal.published() ? Delivery::delivered : Delivery::notification_pending;
}

bool StateWriter::flush() {
    if (pending[0] || pending[1]) {
        publish(first, Delivery::unchanged);
        publish(first ^ 1, Delivery::unchanged);
        first ^= 1;
    }
    return signal.retry() && !pending[0] && !pending[1];
}
}  // namespace vrx
