#include "vrx_controller_catalog.h"

namespace vrx {
namespace {
bool same(const VrxPairedControllerInfo& a, const VrxPairedControllerInfo& b) {
    return a.controller_id == b.controller_id &&
           !__builtin_memcmp(a.serial, b.serial, sizeof(a.serial));
}
}  // namespace

Delivery ControllerLink::sample(const VrxHandStream& stream, const VrxHandFrame& frame,
                                const VrxReceiver& receiver, uint32_t mask) {
    if (stream.cursor.channel > 1 || !frame.generation) return Delivery::bad_sample;
    const auto now = frame.observation.receiver_ns;
    if (frame.generation < generation ||
        (frame.generation == generation && (!info.connected || now <= tick)) ||
        (info.connected && frame.generation != generation)) return Delivery::out_of_order;
    VrxPairedControllerInfo data;
    if (vrx_paired_live(&receiver, &stream, &frame, mask, &data) != kOk) return Delivery::bad_sample;
    if (info.connected && !same(info, data)) return Delivery::bad_sample;
    tick = now;
    if (info.connected && info.battery_percent == data.battery_percent) return Delivery::unchanged;
    info = data;
    generation = frame.generation;
    return Delivery::delivered;
}

Delivery ControllerLink::disconnect(uint64_t session) {
    if (!session) return Delivery::bad_sample;
    if (session < generation || (info.connected && session != generation)) return Delivery::out_of_order;
    generation = session;
    if (!info.connected) return Delivery::unchanged;
    info.connected = 0;
    info.battery_percent = 0;
    return Delivery::delivered;
}

std::unique_ptr<ControllerCatalog> ControllerCatalog::open(const VrxDiscovery& owner) {
    std::unique_ptr<ControllerCatalog> result(new ControllerCatalog());
    if (result->reconcile(owner) != kOk) return nullptr;
    return result;
}

void ControllerCatalog::hold(unsigned mask) {
    std::lock_guard guard(mutex);
    held |= mask;
    for (unsigned c = 0; c < 2; ++c)
        if (held & (1u << c)) requests[c] = 0;
}

pairing::RadioState ControllerCatalog::radioState(unsigned c) {
    using pairing::Link;
    std::lock_guard guard(mutex);
    if (c > 1 || !requests[c]) return {};
    const auto& info = hands[c].info;
    if (!info.controller_id) return {Link::unbound};
    if (!info.connected) return {Link::offline, info.controller_id};
    return {Link::online, info.controller_id, int32_t(info.battery_percent)};
}

int ControllerCatalog::reconcile(const VrxDiscovery& owner, unsigned confirmed) {
    VrxInventory list;
    const int status = vrx_inventory(&owner, &list);
    if (status != kOk && status != kUnconfirmedBinding) return status;
    std::lock_guard lock(mutex);
    const bool finished = owner.receiver.active == kNoQuery;
    if (owner.receiver.request < latest_request ||
        (owner.receiver.request == latest_request && completed && !finished)) return kStaleInput;
    unsigned retiring = 0;
    unsigned index = 0;
    VrxPairedControllerInfo next[2]{};
    for (unsigned c = 0; c < 2; ++c) {
        if (!(list.resolved_mask & (1u << c))) continue;
        const auto& hand = owner.receiver.hands[c];
        if (hand.request < requests[c]) return kStaleInput;
        if (hand.last_confirmed == kBound) next[c] = list.records[index++];
        // The old identity must receive its disconnect before replacement.
        if (hands[c].info.connected && !same(next[c], hands[c].info)) retiring |= 1u << c;
    }
    // A provisional address must not appear in the paired list while the
    // radio window is open, or become usable through a streaming client.
    if (finished && status == kOk && !retiring && !owner.awaiting_late) held &= ~confirmed;
    snapshot = owner.receiver;
    latest_request = owner.receiver.request;
    completed = finished;
    for (unsigned c = 0; c < 2; ++c) {
        // Never infer an unbind from a timeout. Preserve the last confirmed
        // identity for queries while refusing new samples until reconfirmed.
        const bool known = (list.resolved_mask & ~retiring & ~held) & (1u << c);
        requests[c] = known ? owner.receiver.hands[c].request : 0;
        if (known && !same(hands[c].info, next[c])) {
            epochs[c] = requests[c];
            hands[c].info = next[c];
        }
    }
    return retiring ? kBusy : status;
}

Delivery ControllerCatalog::sample(const VrxHandStream& stream, const VrxHandFrame& frame,
                                   const VrxReceiver& receiver, uint32_t mask) {
    const auto c = stream.cursor.channel;
    std::lock_guard lock(mutex);
    if (c > 1 || !requests[c] || requests[c] != receiver.hands[c].request ||
        !hands[c].info.controller_id || hands[c].info.controller_id != frame.controller_id ||
        __builtin_memcmp(hands[c].info.serial, receiver.serial[c], sizeof(receiver.serial[c])))
        return Delivery::bad_sample;
    return hands[c].sample(stream, frame, receiver, mask);
}

Delivery ControllerCatalog::disconnect(uint32_t channel, uint64_t session) {
    std::lock_guard lock(mutex);
    if (channel > 1) return Delivery::bad_sample;
    return hands[channel].disconnect(session);
}

bool ControllerCatalog::resolve(uint64_t address, ControllerBinding& target) {
    std::lock_guard hold(mutex);
    target = {};
    if (!address) return false;
    for (unsigned c = 0; c < 2; ++c) {
        if (hands[c].info.controller_id != address || !requests[c] || !epochs[c]) continue;
        target = {address, epochs[c], c, snapshot};
        return true;
    }
    return false;
}

void ControllerCatalog::getPairedControllers(const Callback& reply) {
    VrxPairedControllerInfo snapshot[2];
    size_t count = 0;
    {
        std::lock_guard lock(mutex);
        for (const auto& hand : hands)
            if (hand.info.controller_id) snapshot[count++] = hand.info;
    }
    // HIDL serializes the vector synchronously. Never call into the transport
    // with the receiver lock held or let it alias mutable binding state.
    List list;
    list.setToExternal(snapshot, count);
    reply(list);
}
}  // namespace vrx
