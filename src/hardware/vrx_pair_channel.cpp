#include "vrx_pair_channel.h"
#include <hidl/HidlBinderSupport.h>
#include <hwbinder/IPCThreadState.h>
#include <cstring>
#include <algorithm>
#include <time.h>
#include <errno.h>
#include <poll.h>
#include <sys/eventfd.h>
#include <unistd.h>

namespace vrx::pairing {
namespace {
uint64_t monotonic() {
    timespec t{};
    if (clock_gettime(CLOCK_MONOTONIC, &t) || t.tv_sec < 0) return 0;
    return uint64_t(t.tv_sec)*1'000'000'000 + t.tv_nsec;
}
}  // namespace

static Startup inventory(NordicSession& owner, int stop_fd, uint64_t interval_ns, uint64_t timeout_ns) {
    using IO = IdentityPort::Result;
    if (stop_fd < 0 || !interval_ns || interval_ns >= timeout_ns ||
        timeout_ns > kPairWindowNs) return {};
    const timespec interval{time_t(interval_ns / 1000000000), long(interval_ns % 1000000000)};
    const timespec immediate{};
    pollfd stop{stop_fd, POLLIN, 0};
    auto waitForStop = [&](const timespec& delay) {
        int status;
        do {
            status = ppoll(&stop, 1, &delay, nullptr);
        } while (status < 0 && errno == EINTR && !delay.tv_sec && !delay.tv_nsec);
        if (status < 0 && errno == EINTR) return 0;
        if (status == 0) return 0;
        return status == 1 && stop.revents == POLLIN ? 1 : -1;
    };
    const int pending = waitForStop(immediate);
    if (pending < 0) return {IO::io_error, false};
    if (pending) return {IO::invalid, true};
    auto last = monotonic();
    if (!last) return {IO::io_error, false};
    Startup scan{owner.discover(3, 0, last, timeout_ns), false};
    while (scan.inventory == IO::waiting) {
        const int event = waitForStop(interval);
        if (event < 0) return {IO::io_error, scan.stopped};
        if (event) {
            scan.stopped = true;
            stop.fd = -1;
        }
        const auto now = monotonic();
        if (!now || now < last) return {IO::io_error, scan.stopped};
        last = now;
        scan.inventory = owner.poll(now);
    }
    if (scan.ready()) {
        const int event = waitForStop(immediate);
        if (event < 0) return {IO::io_error, false};
        scan.stopped = event != 0;
    }
    return scan;
}

Startup initialInventory(NordicSession& owner, int stop_fd, uint64_t interval_ns, uint64_t timeout_ns) {
    if (owner.catalog()) return {};
    return inventory(owner, stop_fd, interval_ns, timeout_ns);
}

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

struct Doorbell {
    const int fd = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC);
    ~Doorbell() { if (fd >= 0) close(fd); }
    bool notify() const {
        const uint64_t one = 1;
        ssize_t n;
        do { n = write(fd, &one, sizeof(one)); } while (n < 0 && errno == EINTR);
        return n == sizeof(one) || (n < 0 && errno == EAGAIN);
    }
};

struct Action final : CommandGate {
    std::weak_ptr<Doorbell> bell;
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

    bool commit(bool removing) override {
        std::lock_guard guard(lock);
        if (abandoned || result != Result::waiting) return false;
        removal_started = removing;
        return true;
    }

    bool abandon() {
        std::lock_guard guard(lock);
        // A removal may already be in the kernel. Its caller must observe
        // the readback instead of being told it was cancelled.
        if (abandoned || collected || removal_started || result != Result::waiting) return false;
        abandoned = true;
        if (auto signal = bell.lock()) signal->notify();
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

Channel::Channel(std::shared_ptr<NordicSession> receiver)
    : bell(std::make_shared<Doorbell>()), session(std::move(receiver)),
      catalog(session ? session->catalog() : nullptr) {}

bool Channel::initialized() const { return catalog && bell->fd >= 0; }

status_t Channel::receive(pid_t caller, uint32_t code, const Parcel& in, Parcel& out) {
    if (!catalog) return android::NO_INIT;
    int32_t slot;
    if (!in.enforceInterface(kService) || in.readInt32(&slot) || (slot != 0 && slot != 1))
        return android::BAD_VALUE;
    if (code == kRadioState) {
        if (in.dataAvail()) return android::BAD_VALUE;
        std::lock_guard guard(lock);
        if (closed) return android::NO_INIT;
        const auto state = catalog->radioState(Slot(slot) == Slot::right ? 1 : 0);
        auto rc = out.writeInt32(int32_t(state.link));
        if (!rc) rc = out.writeUint64(state.address);
        if (!rc) rc = out.writeInt32(state.battery_percent);
        return rc;
    }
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
    if (closed || bell->fd < 0) return android::NO_INIT;
    if (pending) return android::WOULD_BLOCK;
    // The owner takes this same lock before inspecting pending.
    if (!bell->notify()) return android::NO_INIT;
    op->bell = bell;
    sp<IBinder> ticket = new Ticket(caller, op);
    auto rc = out.writeStrongBinder(ticket);
    if (!rc) pending = op;
    return rc;
}

int Channel::wait(int stop_fd, const timespec* delay, bool consume_notice) {
    if (bell->fd < 0 || stop_fd == bell->fd) return -1;
    pollfd fds[] = {{stop_fd, POLLIN, 0}, {bell->fd, POLLIN, 0}};
    const int rc = ppoll(fds, 2, delay, nullptr);
    if (rc < 0 && errno == EINTR) return -2;
    if (rc <= 0) return rc;
    if (fds[0].revents & (POLLIN | POLLHUP)) return 1;
    if (fds[0].revents || fds[1].revents != POLLIN) return -1;
    if (!consume_notice) return 0;
    uint64_t count;
    ssize_t n;
    do { n = read(bell->fd, &count, sizeof(count)); } while (n < 0 && errno == EINTR);
    return n == sizeof(count) ? 0 : -1;
}

void Channel::shutdown() {
    std::lock_guard guard(lock);
    closed = true;
    if (!pending) return;
    pending->abandon();
    // No command has reached the receiver. A ticket may outlive the loop.
    if (!pending->token) pending.reset();
}

ControlReport Channel::run(int stop_fd, uint64_t command_poll_ns, uint64_t command_timeout_ns,
                           uint64_t observation_poll_ns, ReceiverEncoder* encoder) {
    using End = ControlReport::End;
    using StreamEnd = ReceiverReport::End;
    if (!initialized() || stop_fd < 0 || !command_poll_ns || !observation_poll_ns ||
        command_poll_ns >= command_timeout_ns || command_timeout_ns > kPairWindowNs) return {};
    for (;;) {
        if (!session->verified) {
            // The control thread owns both the query and the command slot.
            // Never reissue a failed write or acquire a second radio client.
            const auto scan = inventory(*session, stop_fd, command_poll_ns, command_timeout_ns);
            if (scan.stopped) { shutdown(); return {End::stopped}; }
            if (!scan.ready()) { shutdown(); return {End::inventory_error}; }
        }
        const auto& hands = session->receiver().hands;
        bool command;
        {
            std::lock_guard guard(lock);
            command = pending != nullptr;
        }
        if (command || (hands[0].last_confirmed != kBound && hands[1].last_confirmed != kBound)) {
            const auto result = runIdle(stop_fd, command_poll_ns, command_timeout_ns, true);
            if (result.end != End::completed) return result;
            continue;
        }
        const auto stream = runReceiver(stop_fd, observation_poll_ns, encoder);
        if (stream.stop != NordicSession::Result::ok) { shutdown(); return {End::stream_error}; }
        if (stream.end == StreamEnd::cancelled) return {End::stopped};
        // A new BOOTTIME offset invalidates both cursors. Re-query the
        // identities in this process before opening either hand again.
        if (stream.end == StreamEnd::suspended) continue;
        if (stream.end != StreamEnd::control) { shutdown(); return {End::stream_error}; }
        // A wakeup may have been consumed in runReceiver. Re-signal this
        // same ticket before handing the slot to the command loop.
        if (!bell->notify()) { shutdown(); return {End::wait_error}; }
    }
}

ControlReport Channel::runIdle(int stop_fd, uint64_t interval_ns, uint64_t command_timeout_ns,
                               bool return_after_action) {
    using End = ControlReport::End;
    ControlReport report;
    if (!session) return report;
    std::unique_lock running(session->runner, std::try_to_lock);
    if (!running || session->started || stop_fd < 0 || !interval_ns ||
        interval_ns > command_timeout_ns || command_timeout_ns > kPairWindowNs) return report;

    if (session->pairing()) {
        std::lock_guard guard(lock);
        if (!pending || pending->token != session->pair.token) return report;
    }
    const timespec interval{time_t(interval_ns / 1000000000), long(interval_ns % 1000000000)};
    uint64_t drain_start = 0;
    for (;;) {
        if (closed && !session->pairing()) {
            report.end = End::stopped;
            return report;
        }
        // Idle has no polling timer. Once the foreground operation owns
        // the command slot it needs periodic reads even if its peer exits.
        if (closed && !drain_start) drain_start = monotonic();
        const int event = wait(closed ? -1 : stop_fd, session->pairing() ? &interval : nullptr);
        if (event == -2) continue;
        if (event != 0) {
            shutdown();
            if (event < 0) {
                report.end = session->pairing() ? End::drain_pending : End::wait_error;
                return report;
            }
            if (!session->pairing()) continue;
            drain_start = monotonic();
        }
        const auto state = advance(command_timeout_ns);
        if (state != Result::stale && !session->pairing()) {
            report.last = state;
            ++report.completed;
        }
        if (return_after_action && !closed && !session->pairing()) {
            report.end = End::completed;
            return report;
        }
        if (closed && session->pairing()) {
            const uint64_t now = monotonic();
            if (!drain_start || now < drain_start || now - drain_start >= command_timeout_ns) {
                report.end = End::drain_pending;
                return report;
            }
        }
    }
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
    }
    // No queue or ticket mutex held during receiver I/O.
    const uint64_t now = monotonic();
    auto result = Result::waiting;
    if (!now || now < op->submitted) {
        result = Result::io_error;
    } else if (!op->token) {
        const auto elapsed = now - op->submitted;
        const auto limit = op->removal ? kPairWindowNs :
            std::min<uint64_t>(kPairWindowNs, uint64_t(op->request.timeout_ms)*1'000'000);
        if (cancelled) result = Result::cancelled;
        else if (elapsed >= limit) result = Result::timed_out;
        else if (session->started) {
            const unsigned c = op->request.slot == Slot::right ? 1 : 0;
            const auto& hand = session->receiver().hands[c];
            const uint64_t id = vrx_controller_id(c, &hand);
            result = Result::busy;
            if (session->ready && session->verified) {
                if (!op->removal && id) result = Result::wake;
                else if (op->removal == id && !session->management.reserved())
                    return Result::waiting;
            }
        } else {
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
        result = session->pollForeground(op->token, now, cancelled || !op->active, op.get());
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
