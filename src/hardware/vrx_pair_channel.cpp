#include "vrx_pair_channel.h"
#include <hidl/HidlBinderSupport.h>
#include <hwbinder/IPCThreadState.h>
#include <cstring>
#include <algorithm>
#include <time.h>

namespace vrx::pairing {
namespace {
uint64_t monotonic() {
    timespec t{};
    if (clock_gettime(CLOCK_MONOTONIC, &t) || t.tv_sec < 0) return 0;
    return uint64_t(t.tv_sec)*1'000'000'000 + t.tv_nsec;
}
}  // namespace

Endpoint::Endpoint() { setRequestingSid(true); }

status_t Endpoint::onTransact(uint32_t code, const Parcel& data, Parcel* reply, uint32_t flags,
                              TransactCallback callback) {
    if (!reply || flags) return android::BAD_VALUE;
    auto* ipc = android::hardware::IPCThreadState::self();
    const Peer caller{ipc->getCallingUid(), ipc->getCallingPid(), ipc->getCallingSid()};
    auto rc = dispatch(caller, code, data, *reply);
    if (!rc && callback) callback(*reply);
    return rc;
}

status_t Endpoint::dispatch(Peer caller, uint32_t code, const Parcel& data, Parcel& reply) {
    if (caller.uid != 1000 || caller.pid <= 0 || !caller.sid ||
        std::strcmp(caller.sid, "u:r:cms_app:s0")) return android::PERMISSION_DENIED;
    return receive(caller.pid, code, data, reply);
}

struct Action {
    std::weak_ptr<NordicSession> session;
    Request request;
    uint64_t submitted = 0, removal = 0;
    // The token becomes readable once the result is published under lock.
    uint64_t token = 0;
    Client active;
    std::mutex lock;
    bool abandoned = false, collected = false, removal_started = false;
    Result result = Result::waiting;
    Client ready;

    bool abandon() {
        std::lock_guard guard(lock);
        // A removal may already be in the kernel. Its caller must observe
        // the readback instead of being told it was cancelled.
        if (collected || removal_started || result != Result::waiting) return false;
        abandoned = true;
        return true;
    }
};

namespace {
class Ticket final : public Endpoint {
public:
    Ticket(pid_t origin, std::shared_ptr<Action> op) : pid(origin), action(std::move(op)) {}
    ~Ticket() override { action->abandon(); }
private:
    const pid_t pid;
    const std::shared_ptr<Action> action;
    status_t receive(pid_t caller, uint32_t code, const Parcel& in, Parcel& out) override {
        if (pid != caller) return android::PERMISSION_DENIED;
        if (!in.enforceInterface(kTicket) || in.dataAvail()) return android::BAD_VALUE;
        if (code == kCancel) {
            if (!action->abandon()) return android::INVALID_OPERATION;
            return out.writeInt32(0);
        }
        if (code != kCollect) return android::UNKNOWN_TRANSACTION;
        std::lock_guard guard(action->lock);
        if (action->collected) return android::INVALID_OPERATION;
        auto result = action->abandoned ? Result::cancelled : action->result;
        if (result == Result::paired || result == Result::forgotten) {
            using Status = sensors::ManagementResult;
            auto session = action->session.lock();
            auto status = session ? session->management.available(action->token) : Status::error;
            if (status != Status::success) {
                result = status == Status::timeout ? Result::timed_out : Result::stale;
                action->ready.clear();
            }
        }
        auto rc = out.writeInt32(int32_t(result));
        if (rc || result == Result::waiting) return rc;
        if (result == Result::paired || result == Result::forgotten) {
            auto handle = android::hardware::getOrCreateCachedBinder(action->ready.get());
            if (!handle) return android::NO_INIT;
            if ((rc = out.writeStrongBinder(handle))) return rc;
            action->ready.clear();
        }
        action->collected = true;
        return android::OK;
    }
};
}  // namespace

Channel::Channel(std::shared_ptr<NordicSession> receiver) : session(std::move(receiver)) {}

status_t Channel::receive(pid_t caller, uint32_t code, const Parcel& in, Parcel& out) {
    if (!session) return android::NO_INIT;
    int32_t slot;
    if (!in.enforceInterface(kService) || in.readInt32(&slot) || (slot != 0 && slot != 1))
        return android::BAD_VALUE;
    auto op = std::make_shared<Action>();
    op->session = session;
    auto& request = op->request;
    request.slot = NordicSession::QuestSlot(slot);
    if (code == kPair) {
        if (in.readInt32(&request.model) || in.readInt64(&request.address) ||
            in.readUint64(&request.serial_bytes) || in.readInt64(&request.timeout_ms) ||
            !NordicSession::accepts(request)) return android::BAD_VALUE;
    } else if (code == kForget) {
        if (in.readUint64(&op->removal) || !op->removal) return android::BAD_VALUE;
    } else return android::UNKNOWN_TRANSACTION;
    if (in.dataAvail()) return android::BAD_VALUE;
    op->submitted = monotonic();
    if (!op->submitted) return android::NO_INIT;
    std::lock_guard guard(lock);
    if (pending) return android::WOULD_BLOCK;
    sp<IBinder> ticket = new Ticket(caller, op);
    auto rc = out.writeStrongBinder(ticket);
    if (!rc) pending = op;
    return rc;
}

Result Channel::advance(uint64_t command_timeout_ns) {
    std::shared_ptr<Action> op;
    {
        std::lock_guard guard(lock);
        op = pending;
    }
    if (!op) return Result::stale;
    bool cancelled;
    {
        std::lock_guard guard(op->lock);
        cancelled = op->abandoned || op->result != Result::waiting;
        if (op->removal && op->token && !cancelled) op->removal_started = true;
    }
    // No queue or ticket mutex held during receiver I/O.
    const uint64_t now = monotonic();
    if (!now || now < op->submitted) {
        std::lock_guard guard(op->lock);
        op->result = Result::io_error;
        return Result::io_error;
    }
    auto result = Result::waiting;
    if (!op->token) {
        const auto elapsed = now - op->submitted;
        const auto limit = op->removal ? kPairWindowNs :
            std::min<uint64_t>(kPairWindowNs, uint64_t(op->request.timeout_ms)*1'000'000);
        if (cancelled) result = Result::cancelled;
        else if (elapsed >= limit) result = Result::timed_out;
        else {
            const uint64_t token = session->pair.token + 1;
            result = session->prepareForeground(op->request, op->removal, token, now,
                                                command_timeout_ns, limit - elapsed);
            if (session->pair.token == token && session->pairing()) op->token = token;
            if (result == Result::waiting) {
                op->active = takeManagementClient(session, token);
                if (!op->active) result = Result::io_error;
            }
        }
    } else {
        result = session->pollPair(op->token, now, cancelled || !op->active);
    }
    // Keep draining untagged replies after an error. They must never be
    // consumed by the next request, even after its predecessor was dropped.
    if (result == Result::waiting) return result;
    {
        std::lock_guard guard(op->lock);
        if (op->result == Result::waiting) {
            op->result = result;
            if (!op->abandoned && (result == Result::paired || result == Result::forgotten))
                op->ready = op->active;
        }
    }
    if (!op->token || !session->pairing()) {
        op->active.clear();
        std::lock_guard guard(lock);
        pending.reset();
    }
    return result;
}

}  // namespace vrx::pairing
