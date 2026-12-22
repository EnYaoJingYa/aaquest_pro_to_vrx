#include "vrx_pair_client.h"
#include "vrx_management.h"
#include <hidl/HidlBinderSupport.h>
#include <hidl/ServiceManagement.h>
#include <android/hidl/manager/1.0/IServiceManager.h>
#include <hwbinder/Parcel.h>
#include <mutex>
#include <poll.h>

// Use the v74 generated proxy factory on both sides of the process boundary.
namespace vendor::oculus::hardware::sensors::V1_0 {
struct BpHwControllerManagementClient;
struct BnHwControllerManagementClient;
}
namespace android::hardware {
using namespace ::vendor::oculus::hardware::sensors::V1_0;
extern template sp<IControllerManagementClient> fromBinder<
    IControllerManagementClient, BpHwControllerManagementClient, BnHwControllerManagementClient>(
        const sp<IBinder>&);
}

namespace vrx::pairing {
namespace sensors = ::vendor::oculus::hardware::sensors::V1_0;
using android::hardware::Parcel;
namespace {
status_t transaction(const sp<IBinder>& endpoint, uint32_t code, Parcel& in, Parcel& out) {
    if (!endpoint) return android::BAD_VALUE;
    auto rc = endpoint->transact(code, in, &out, 0, [](Parcel&) {});
    if (!rc) out.setDataPosition(0);
    return rc;
}

status_t start(const sp<IBinder>& channel, uint32_t code, Parcel& in, sp<IBinder>& ticket) {
    if (ticket) return android::INVALID_OPERATION;
    Parcel out;
    auto rc = transaction(channel, code, in, out);
    if (rc) return rc;
    sp<IBinder> handle;
    if (out.readStrongBinder(&handle) || !handle || out.dataAvail()) return android::BAD_VALUE;
    ticket = handle;
    return android::OK;
}
}  // namespace

sp<IBinder> findService() {
    auto manager = android::hardware::defaultServiceManager();
    if (!manager) return nullptr;
    return findService(*manager);
}

sp<IBinder> findService(android::hidl::manager::V1_0::IServiceManager& manager) {
    using Manager = android::hidl::manager::V1_0::IServiceManager;
    auto transport = manager.getTransport(kService, kInstance);
    if (!transport.isOk() || Manager::Transport(transport) != Manager::Transport::HWBINDER)
        return nullptr;
    auto found = manager.get(kService, kInstance);
    if (!found.isOk()) return nullptr;
    sp<android::hidl::base::V1_0::IBase> service = found;
    if (!service || !service->isRemote()) return nullptr;
    bool matches = false;
    auto checked = service->interfaceDescriptor([&](const auto& name) { matches = name == kService; });
    if (!checked.isOk() || !matches) return nullptr;
    return android::hardware::getOrCreateCachedBinder(service.get());
}

status_t radioState(const sp<IBinder>& channel, Slot slot, RadioState& state) {
    state = {};
    Parcel in, out;
    if (in.writeInterfaceToken(kService) || in.writeInt32(int32_t(slot))) return android::BAD_VALUE;
    const auto rc = transaction(channel, kRadioState, in, out);
    if (rc) return rc;
    int32_t raw, battery;
    uint64_t address;
    if (out.readInt32(&raw) || out.readUint64(&address) || out.readInt32(&battery) ||
        out.dataAvail() || raw < 0 || raw > int32_t(Link::online)) return android::BAD_VALUE;
    const auto link = Link(raw);
    if ((link == Link::online || link == Link::offline) != bool(address) ||
        address >= 0xffffffffffffULL ||
        (link == Link::online ? battery < 0 || battery > 100 : battery != -1)) return android::BAD_VALUE;
    state = {link, address, battery};
    return android::OK;
}

status_t submit(const sp<IBinder>& channel, const Request& r, sp<IBinder>& ticket) {
    Parcel in;
    if (in.writeInterfaceToken(kService) || in.writeInt32(int32_t(r.slot)) ||
        in.writeInt32(r.model) || in.writeInt64(r.address) || in.writeUint64(r.serial_bytes) ||
        in.writeInt64(r.timeout_ms)) return android::BAD_VALUE;
    return start(channel, kPair, in, ticket);
}

status_t forget(const sp<IBinder>& channel, Slot slot,
                uint64_t expected, sp<IBinder>& ticket) {
    Parcel in;
    if (in.writeInterfaceToken(kService) || in.writeInt32(int32_t(slot)) ||
        in.writeUint64(expected)) return android::BAD_VALUE;
    return start(channel, kForget, in, ticket);
}

status_t collect(const sp<IBinder>& ticket, Result& result, Client& client) {
    Parcel in, out;
    result = Result::invalid;
    if (client || in.writeInterfaceToken(kTicket)) return android::BAD_VALUE;
    auto rc = transaction(ticket, kCollect, in, out);
    if (rc) return rc;
    int32_t raw;
    if (out.readInt32(&raw) || raw < 0 || raw > int32_t(Result::bad_reply)) return android::BAD_VALUE;
    if (Result(raw) == Result::paired || Result(raw) == Result::forgotten) {
        sp<IBinder> handle;
        if (out.readStrongBinder(&handle) || !handle || out.dataAvail()) return android::BAD_VALUE;
        client = android::hardware::fromBinder<sensors::IControllerManagementClient,
            sensors::BpHwControllerManagementClient, sensors::BnHwControllerManagementClient>(handle);
        if (!client) return android::NO_INIT;
    } else if (out.dataAvail()) return android::BAD_VALUE;
    result = Result(raw);
    return android::OK;
}

status_t cancel(const sp<IBinder>& ticket) {
    Parcel in, out;
    if (in.writeInterfaceToken(kTicket)) return android::BAD_VALUE;
    auto rc = transaction(ticket, kCancel, in, out);
    if (rc) return rc;
    int32_t ack;
    if (out.readInt32(&ack) || ack || out.dataAvail()) return android::BAD_VALUE;
    return android::OK;
}
namespace {
using namespace ::vendor::oculus::hardware::sensors::V1_0;

// v74 obtains its management client before starting the scan timer. It
// repeatedly asks that object for a vector, including while the receiver is
// still binding. Never wait for the whole operation in the constructor.
class Scan final : public IControllerManagementClient {
    std::mutex lock;
    sp<IBinder> ticket;
    Client confirmed;
    bool polling = false;
    bool disposed = false;

    Client pollOnce() {
        sp<IBinder> current;
        {
            std::lock_guard guard(lock);
            if (disposed || polling) return nullptr;
            if (confirmed || !ticket) return confirmed;
            polling = true;
            current = ticket;
        }
        Client client;
        Result state;
        const auto status = collect(current, state, client);
        std::lock_guard guard(lock);
        polling = false;
        if (disposed) return nullptr;
        if (status || state != Result::waiting) ticket.clear();
        if (!status && state == Result::paired) confirmed = client;
        return confirmed;
    }
public:
    explicit Scan(const sp<IBinder>& action) : ticket(action) {}
    Return<void> dispose() override {
        sp<IBinder> pending;
        Client active;
        {
            std::lock_guard guard(lock);
            if (disposed) return {};
            disposed = true;
            pending = std::move(ticket);
            active = std::move(confirmed);
        }
        if (pending) cancel(pending);
        if (active) return active->dispose();
        return {};
    }
    Return<void> getAdvertisingControllers(Callback reply) override {
        auto client = pollOnce();
        if (client) return client->getAdvertisingControllers(std::move(reply));
        // ControllerGlue immediately repeats an empty scan. Limit that loop
        // on its caller's thread without holding a lock or sleeping in HAL.
        const timespec interval{0, 10'000'000};
        ppoll(nullptr, 0, &interval, nullptr);
        reply(Advertising{});
        return {};
    }
    Return<ManagementResult> pairController(const ControllerAddr& address) override {
        Client client;
        {
            std::lock_guard guard(lock);
            client = confirmed;
        }
        if (!client) return ManagementResult::error;
        return client->pairController(address);
    }
    // Removal requires a separate explicit Settings operation. No part of
    // this scan is allowed to perform maintenance on the Lenovo firmware.
    Return<ManagementResult> unpairController(const ControllerAddr&) override { return ManagementResult::error; }
    Return<ManagementResult> enterDMM(const ControllerAddr&) override { return ManagementResult::error; }
    Return<ManagementResult> exitDMM(const ControllerAddr&) override { return ManagementResult::error; }
    Return<ManagementResult> updateFirmware(const ControllerAddr&, ControllerType,
                                           const FWUpdateCallbackConfig&) override {
        return ManagementResult::error;
    }
};
}  // namespace

Client scanClient(const sp<IBinder>& ticket) {
    if (!ticket) return nullptr;
    return new Scan(ticket);
}
}  // namespace vrx::pairing
