#pragma once
#include "vrx_controller_queue.h"
#include "vrx_discovery.h"
#include "vrx_pair_client.h"
#include <functional>
#include <hidl/HidlSupport.h>
#include <mutex>

namespace vrx {
// Shared transition rules for the paired list and each state FMQ. A reader
// can be out of date relative to the catalog if its own queue is full.
struct ControllerLink {
    VrxPairedControllerInfo info{};
    uint64_t generation = 0;
    uint64_t tick = 0;

    Delivery sample(const VrxHandStream& stream, const VrxHandFrame& frame,
                    const VrxReceiver& receiver, uint32_t connected_mask);
    Delivery disconnect(uint64_t session);
};

// 'epoch' changes on replacement or unbind, not on every identity query.
// Keep the request number separately for calibration freshness.
struct ControllerBinding {
    uint64_t address{};
    uint64_t epoch{};
    unsigned channel{};
    VrxReceiver receiver{};
};

// Publish only after one complete board discovery. Updates come from the
// receiver owner; v74 callers may read concurrently, even during a refresh.
class ControllerCatalog final {
public:
    using List = android::hardware::hidl_vec<VrxPairedControllerInfo>;
    using Callback = std::function<void(const List&)>;
    static std::unique_ptr<ControllerCatalog> open(const VrxDiscovery& owner);
    void hold(unsigned mask);
    int reconcile(const VrxDiscovery& owner, unsigned confirmed = 0);
    pairing::RadioState radioState(unsigned channel);
    Delivery sample(const VrxHandStream& stream, const VrxHandFrame& frame,
                    const VrxReceiver& receiver, uint32_t connected_mask);
    Delivery disconnect(uint32_t channel, uint64_t session);
    bool resolve(uint64_t address, ControllerBinding& target);
    void getPairedControllers(const Callback& reply);

private:
    ControllerCatalog() = default;
    std::mutex mutex;
    ControllerLink hands[2]{};
    uint64_t requests[2]{};
    uint64_t epochs[2]{};
    VrxReceiver snapshot{};
    uint64_t latest_request = 0;
    bool completed = false;
    unsigned held = 0;
};
}  // namespace vrx
