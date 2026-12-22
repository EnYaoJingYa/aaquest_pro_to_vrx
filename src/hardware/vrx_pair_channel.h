#pragma once
#include "vrx_controller_provider.h"
#include "vrx_receiver_loop.h"
#include <hwbinder/Binder.h>
#include <hwbinder/Parcel.h>

namespace vrx::pairing {
using android::hardware::Parcel;

// Peer credentials come from the current hwbinder transaction, never the Parcel.
struct Peer { uid_t uid; pid_t pid; const char* sid; };

class Endpoint : public android::hardware::BHwBinder {
public:
    Endpoint();
    status_t dispatch(Peer caller, uint32_t code, const Parcel& data, Parcel& reply);
private:
    friend class ServiceBinder;
    status_t onTransact(uint32_t, const Parcel&, Parcel*, uint32_t, TransactCallback) final;
    virtual status_t receive(pid_t, uint32_t, const Parcel&, Parcel&) = 0;
};

// Startup has only read-only identity queries. Finish the scan if a stop
// arrives mid-command, but never publish a service after a stopped scan.
struct Startup {
    IdentityPort::Result inventory = IdentityPort::Result::invalid;
    bool stopped = false;
    bool ready() const { return !stopped && inventory == IdentityPort::Result::complete; }
};
Startup initialInventory(NordicSession& owner, int stop_fd, uint64_t interval_ns, uint64_t timeout_ns);

struct Action;
struct Doorbell;
struct ControlReport {
    enum class End { invalid, stopped, wait_error, drain_pending, completed, stream_error, inventory_error };
    End end = End::invalid;
    Result last = Result::stale;
    uint64_t completed = 0;
};
// One channel per NordicSession. Both loops are entered by the receiver thread.
// Each submit returns a private, process-bound endpoint, never a sequence
// number or a reference to the receiver itself.
class Channel final : public Endpoint {
public:
    bool initialized() const;
    explicit Channel(std::shared_ptr<NordicSession> receiver);
    // A stop closes admission. If an untagged reply is still outstanding,
    // retain this owner and call runIdle again to finish draining it.
    ControlReport runIdle(int stop_fd, uint64_t interval_ns, uint64_t command_timeout_ns,
                          bool return_after_action = false);
    ReceiverReport runReceiver(int stop_fd, uint64_t interval_ns, ReceiverEncoder* encoder);
    // Only the receiver thread may enter this control/observation loop.
    ControlReport run(int stop_fd, uint64_t command_poll_ns, uint64_t command_timeout_ns,
                      uint64_t observation_poll_ns, ReceiverEncoder* encoder);
private:
    Result advance(uint64_t command_timeout_ns);
    int wait(int stop_fd, const timespec* delay, bool consume_notice = true);
    void shutdown();
    const std::shared_ptr<Doorbell> bell;
    bool closed = false;
    status_t receive(pid_t, uint32_t, const Parcel&, Parcel&) override;
    std::shared_ptr<NordicSession> session;
    ControllerCatalog* const catalog;
    std::mutex lock;
    std::shared_ptr<Action> pending;
};

}  // namespace vrx::pairing
