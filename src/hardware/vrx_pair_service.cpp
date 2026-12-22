#include "vrx_pair_service.h"
#include "vrx_pair_hash.h"

#include <hidl/ConcurrentMap.h>
#include <hidl/HidlBinderSupport.h>
#include <hidl/HidlTransportSupport.h>
#include <hidl/ServiceManagement.h>

// VNDK 30 and Pro both export this transport entry point. The pinned VNDK
// header archive omits the generated stubs' constructor declaration.
namespace android::hardware::details {
using Factory = std::function<sp<IBinder>(void*)>;
ConcurrentMap<std::string, Factory>& getBnConstructorMap();
}  // namespace android::hardware::details

namespace vrx::pairing {
using android::hardware::Return;
using android::hardware::hidl_vec;
using android::hardware::hidl_string;
using android::hardware::hidl_array;
using android::hidl::base::V1_0::BnHwBase;

namespace {
class Service final : public Base {
public:
    const sp<Channel> channel;
    explicit Service(const sp<Channel>& endpoint) : channel(endpoint) {}

    Return<void> interfaceDescriptor(interfaceDescriptor_cb reply) override {
        reply(kService);
        return {};
    }
    Return<void> interfaceChain(interfaceChain_cb reply) override {
        reply({kService, Base::descriptor});
        return {};
    }
    Return<void> getHashChain(getHashChain_cb reply) override {
        return Base::getHashChain([&](const auto& base) {
            hidl_vec<hidl_array<uint8_t, 32>> chain(base.size() + 1);
            for (unsigned i = 0; i < 32; ++i) chain[0][i] = kInterfaceHash[i];
            for (size_t i = 0; i < base.size(); ++i) chain[i+1] = base[i];
            reply(chain);
        });
    }
};
}  // namespace

class ServiceBinder final : public BnHwBase {
    const sp<Channel> channel;
public:
    explicit ServiceBinder(const sp<Service>& service)
        : BnHwBase(service), channel(service->channel) {}
    status_t onTransact(uint32_t code, const Parcel& data, Parcel* reply, uint32_t flags,
                        TransactCallback callback) override {
        if (code == kPair || code == kForget || code == kRadioState)
            return channel->onTransact(code, data, reply, flags, std::move(callback));
        return BnHwBase::onTransact(code, data, reply, flags, std::move(callback));
    }
};

namespace {
bool installTransport() {
    auto& registry = android::hardware::details::getBnConstructorMap();
    auto guard = registry.lock();
    // Register only our own class. Leave all Meta and platform entries intact.
    if (registry.getLocked(kService, {})) return false;
    registry.setLocked(kService, [](void* raw) -> sp<IBinder> {
        auto* service = static_cast<Service*>(static_cast<Base*>(raw));
        return new ServiceBinder(service);
    });
    return true;
}
}  // namespace

sp<Base> createService(const sp<Channel>& channel) {
    if (!channel || !channel->initialized()) return nullptr;
    static const bool installed = installTransport();
    if (!installed) return nullptr;
    sp<Base> service = new Service(channel);
    if (!android::hardware::setRequestingSid(service, true)) return nullptr;
    return service;
}

status_t registerService(const sp<Channel>& channel) {
    auto service = createService(channel);
    if (!service) return android::NO_INIT;
    auto binder = android::hardware::getOrCreateCachedBinder(service.get());
    if (!binder || !binder->localBinder() || !binder->localBinder()->isRequestingSid())
        return android::PERMISSION_DENIED;
    return android::hardware::details::registerAsServiceInternal(service, kInstance);
}
}  // namespace vrx::pairing
