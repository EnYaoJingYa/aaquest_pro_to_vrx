#pragma once
#include "vrx_controller_clients.h"
#include "vrx_identity_port.h"
#include "vrx_management.h"

namespace vrx {
namespace pairing { class Channel; }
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
    ManagementWindow management;

    // Sole receiver owner, monotonic nanoseconds. Only the explicit Settings
    // action may supply a nonzero identity to forget. A wake never calls it.
    enum class PairResult {
        waiting, paired, wake, forgotten, cancelled, timed_out, changed,
        invalid, busy, stale, no_inventory, io_error, bad_reply
    };
    // CMS slots are the opposite of S1154 channels. An unspecified slot
    // cannot open a receiver window. Never use an address as a side index.
    enum class QuestSlot : int32_t { right = 0, left = 1 };
    // Snapshot after Quest validates the request. No pointers or ABI-dependent
    // std::string objects cross the boundary to the receiver owner.
    struct PairRequest {
        QuestSlot slot = QuestSlot(-1);
        int32_t model = -1;
        int64_t address = -1;
        uint64_t serial_bytes = 0;
        int64_t timeout_ms = 0;
    };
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

private:
    friend class pairing::Channel;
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
    PairResult prepare(unsigned, uint64_t expected, uint64_t token, uint64_t now,
                       uint64_t query_ns, uint64_t window_ns);
    PairResult sendPair(PairStep step);
    PairResult scanPair(PairStep step);
    PairResult finishPair(PairResult result);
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
