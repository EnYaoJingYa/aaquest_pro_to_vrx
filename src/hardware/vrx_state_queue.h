#pragma once
#include "vrx_controller_catalog.h"

namespace vrx {
using StateQueue = Queue<VrxPairedControllerInfo>;
using StateDescriptor = Descriptor<VrxPairedControllerInfo>;

// One instance per subscriber. Only the serialized receiver owner calls these
// methods. Each disconnected event names the identity that was actually online.
class StateWriter final {
public:
    static std::unique_ptr<StateWriter> attach(const StateDescriptor& descriptor,
                                               const FmqConfig& config);
    Delivery sample(const VrxHandStream& stream, const VrxHandFrame& frame,
                    const VrxReceiver& receiver, uint32_t mask);
    Delivery disconnect(uint32_t channel, uint64_t generation);
    // Called by the owner even on idle ticks. No incoming radio sample is
    // required to complete a disconnect or retry an interrupted notification.
    bool flush();

private:
    explicit StateWriter(const StateDescriptor& descriptor) : queue(descriptor, false) {}
    Delivery publish(uint32_t channel, Delivery change);
    StateQueue queue;
    QueueSignal signal;
    ControllerLink observed[2]{};
    ControllerLink sent[2]{};
    bool pending[2]{};
    unsigned first = 0;
};
}  // namespace vrx
