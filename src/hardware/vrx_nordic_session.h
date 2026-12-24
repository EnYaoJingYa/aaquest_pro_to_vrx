#pragma once
#include "vrx_controller_clients.h"
#include "vrx_identity_port.h"
#include "vrx_management.h"
#include "vrx_pair_client.h"
#include "vrx_shadow_nordic.h"
#include <atomic>
#include <mutex>

namespace vrx {
namespace pairing {
class Channel;
// Called once after the preflight identity and empty slot checks. No
// receiver I/O takes place while the action's cancellation lock is held.
struct CommandGate {
    virtual bool commit(bool removal) = 0;
protected:
    ~CommandGate() = default;
};
}
// Private to the control thread. Never accept addresses, function pointers
// or memory mappings from the Quest-facing Binder interface.
struct NordicApi {
    void (*memory)(int*, int*);
    int (*start)();
    int (*stop)();
    int (*vibrate)(int);
    static NordicApi load();
};

struct StreamSample {
    uint64_t generation;
    uint64_t receiver_ns;
    const ButtonMetadata* metadata;
    const HandImuData* inertial;
};

// The receiver owner can retry a full subscriber before advancing its
// cursor. One subscriber's backpressure never stops delivery to the rest.
struct Dispatch {
    unsigned subscribers = 0;
    unsigned input = 0, imu = 0;
    unsigned full = 0, pending = 0, invalid = 0, duplicate = 0;
};

class NordicSession final {
public:
    enum class Result { ok, busy, no_inventory, unbound, driver_error, binding_mismatch };
    static std::unique_ptr<NordicSession> create(NordicApi api, IdentityPort::Open* port_status = nullptr);
    ~NordicSession();
    NordicSession(const NordicSession&) = delete;
    NordicSession& operator=(const NordicSession&) = delete;

    IdentityPort::Result discover(uint32_t mask, uint32_t first, uint64_t now, uint64_t timeout);
    IdentityPort::Result poll(uint64_t now);
    bool adoptInventory(const ShadowInventory& inventory);
    ControllerCatalog* catalog() const { return port->catalog(); }
    const VrxReceiver& receiver() const { return port->receiver(); }
    ControllerClients clients;
    ManagementWindow management;

    // Sole receiver owner, monotonic nanoseconds. Only the explicit Settings
    // action may supply a nonzero identity to forget. A wake never calls it.
    using PairResult = pairing::Result;
    using QuestSlot = pairing::Slot;
    using PairRequest = pairing::Request;
    static bool accepts(const PairRequest& request);
    PairResult beginPair(const PairRequest& request, uint64_t token, uint64_t now, uint64_t query_ns);
    PairResult forget(QuestSlot slot, uint64_t controller_id, uint64_t token,
                      uint64_t now, uint64_t query_ns);
    PairResult pollPair(uint64_t token, uint64_t now, bool cancel = false);
    bool pairing() const { return pair.step != PairStep::idle; }

    // Start the one physical receiver. The return mask is NOT evidence of
    // a fresh sample or a per-client IControllerStreamingClient request.
    Result resume();
    Result pause(VrxEdges (&cancel)[2]);
    int startHand(unsigned channel, const VrxReceiverClock& clock);
    int retireHand(unsigned channel, uint64_t session, VrxEdges& cancel);
    int read(unsigned channel, const VrxReceiverClock& clock, VrxHandFrame& frame, Delivery& state);
    const VrxHandStream* stream(unsigned channel) const;
    int publish(unsigned channel, const VrxHandFrame& frame, const StreamSample& sample,
                Dispatch& report);
    // Only a streaming client that enabled this exact binding may drive the
    // target hand's motor. No Binder or catalog locks are held during I/O.
    bool haptic(uint64_t cookie, uint64_t address, uint32_t duration_ms, uint8_t intensity);
    bool disableClient(uint64_t cookie, uint64_t address);
    bool disposeClient(uint64_t cookie);

private:
    friend class pairing::Channel;
    std::mutex runner;
    PairResult pollForeground(uint64_t token, uint64_t now, bool cancel, pairing::CommandGate* gate);
    PairResult prepareForeground(const PairRequest& request, uint64_t removal, uint64_t token,
                                 uint64_t now, uint64_t query_ns, uint64_t window_ns);
    NordicSession(NordicApi driver, std::unique_ptr<IdentityPort> owner, void* mapping)
        : api(driver), port(std::move(owner)), base(mapping) {}
    void disconnect(unsigned channel, uint64_t session);
    enum class PairStep { idle, preflight, open, remove, interval, readback, close, final_scan };
    struct PairState {
        PairStep step = PairStep::idle;
        unsigned channel = 0;
        uint64_t token = 0, last = 0, started = 0, sent = 0, budget = 0, window = 0;
        uint64_t expected = 0;
        bool forgetting = false;
        char serial[14]{};
        PairResult outcome = PairResult::waiting;
    } pair;
    PairResult sendPair(PairStep step, pairing::CommandGate* gate = nullptr);
    PairResult scanPair(PairStep step);
    PairResult finishPair(PairResult result);
    NordicApi api;
    std::unique_ptr<IdentityPort> port;
    void* base;
    VrxHandStream hands[2]{};
    uint64_t generation = 0;
    bool verified = false;
    bool started = false;
    std::atomic<bool> ready{false};
    std::mutex haptic_io;
};
}  // namespace vrx
