#pragma once
#include "vrx_controller_queue.h"

namespace vrx {
using ButtonQueue = Queue<VrxButtonData>;
using ButtonDescriptor = Descriptor<VrxButtonData>;

struct ButtonMetadata {
    uint8_t bytes[32];
};

// One synchronized queue per subscriber. Serialize attach, send and detach
// on the controller owner thread. No address, timing or connection inference.
class ButtonWriter final {
public:
    static std::unique_ptr<ButtonWriter> attach(const ButtonDescriptor& descriptor,
                                                 const FmqConfig& config);
    ButtonWriter(const ButtonWriter&) = delete;
    ButtonWriter& operator=(const ButtonWriter&) = delete;

    Delivery send(const VrxHandStream& stream, const VrxHandFrame& frame,
                  const VrxReceiver& receiver, const ButtonMetadata& metadata);
    // A full FMQ can lose the last physical release with no later packet.
    // Keep only the newest unsent snapshot per hand and subscription.
    bool flush();
    void discard(unsigned channel) {
        if (channel < 2) pending[channel].stamp = {};
    }
    bool notify() { return signal.retry(); }

private:
    explicit ButtonWriter(const ButtonDescriptor& descriptor) : queue(descriptor, false) {}
    struct Last {
        uint64_t generation, tick;
    };
    struct Pending {
        Last stamp;
        VrxButtonData data;
    };
    Pending pending[2]{};
    unsigned first = 0;
    Delivery commit(unsigned channel);
    ButtonQueue queue;
    QueueSignal signal;
    Last last[2]{};
};
}  // namespace vrx
