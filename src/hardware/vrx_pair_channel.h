#pragma once
#include "vrx_controller_provider.h"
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
    status_t onTransact(uint32_t, const Parcel&, Parcel*, uint32_t, TransactCallback) final;
    virtual status_t receive(pid_t, uint32_t, const Parcel&, Parcel&) = 0;
};

struct Action;
// One channel per NordicSession. Only the receiver thread calls advance.
// Each submit returns a private, process-bound endpoint, never a sequence
// number or a reference to the receiver itself.
class Channel final : public Endpoint {
public:
    explicit Channel(std::shared_ptr<NordicSession> receiver);
    Result advance(uint64_t command_timeout_ns);
private:
    status_t receive(pid_t, uint32_t, const Parcel&, Parcel&) override;
    std::shared_ptr<NordicSession> session;
    std::mutex lock;
    std::shared_ptr<Action> pending;
};

}  // namespace vrx::pairing
