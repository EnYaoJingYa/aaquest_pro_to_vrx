#pragma once
#include "vrx_controller_clients.h"
#include "vrx_identity_port.h"

namespace vrx {
// Private to the control thread. Never accept addresses, function pointers
// or memory mappings from the Quest-facing Binder interface.
struct NordicApi {
    void (*memory)(int*, int*);
    int (*start)();
    int (*stop)();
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
    static std::unique_ptr<NordicSession> create(NordicApi api);
    ~NordicSession();
    NordicSession(const NordicSession&) = delete;
    NordicSession& operator=(const NordicSession&) = delete;

    IdentityPort::Result discover(uint32_t mask, uint32_t first, uint64_t now, uint64_t timeout);
    IdentityPort::Result poll(uint64_t now);
    ControllerCatalog* catalog() const { return port->catalog(); }
    const VrxReceiver& receiver() const { return port->receiver(); }
    ControllerClients clients;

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

private:
    NordicSession(NordicApi driver, std::unique_ptr<IdentityPort> owner, void* mapping)
        : api(driver), port(std::move(owner)), base(mapping) {}
    void disconnect(unsigned channel, uint64_t session);
    NordicApi api;
    std::unique_ptr<IdentityPort> port;
    void* base;
    VrxHandStream hands[2]{};
    uint64_t generation = 0;
    bool verified = false;
    bool started = false;
    bool ready = false;
};
}  // namespace vrx
