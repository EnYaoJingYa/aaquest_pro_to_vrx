#include "vrx_qxr_bootstrap.h"

#include <android/binder_parcel.h>
#include <algorithm>
#include <array>
#include <cerrno>
#include <dlfcn.h>
#include <memory>
#include <mutex>
#include <sys/socket.h>
#include <vector>

namespace vrx {
namespace {
struct Route {
    const char* component;
    const char* descriptor;
    const char* service;
};
// Exact component strings used by the reviewed original camera SDK and the
// original Java XRCB service types. SplitServiceRVR is not assumed equivalent.
constexpr Route routes[] = {
    {"com.qualcomm.qti.xrcb.XRCBCoreService", "vendor.qti.hardware.qxr.IQXRCoreService",
     "vendor.qti.hardware.qxr.IQXRCoreService/default"},
    {"com.qualcomm.qti.xrcb.XRCBCamService", "vendor.qti.hardware.qxr.IQXRCamService",
     "vendor.qti.hardware.qxr.IQXRCamService/default"},
    {"com.qualcomm.qti.xrcb.XRCBSplitService", "vendor.qti.hardware.qxr.IQXRSplitService",
     "vendor.qti.hardware.qxr.IQXRSplitService/default"},
    {"com.qualcomm.qti.xrcb.XRCBModService", "vendor.qti.hardware.qxr.IQXRModService",
     "vendor.qti.hardware.qxr.IQXRModService/default"},
};
void* EmptyCreate(void*) { return nullptr; }
void EmptyDestroy(void*) {}
binder_status_t NotServer(AIBinder*, transaction_code_t, const AParcel*, AParcel*) {
    return STATUS_UNKNOWN_TRANSACTION;
}
struct State {
    std::vector<uid_t> callers;
    ConnectQxrFd connect;
};
using Owner = std::shared_ptr<State>;
void* CreateOwner(void* owner) { return new Owner(*static_cast<Owner*>(owner)); }
void DestroyOwner(void* owner) { delete static_cast<Owner*>(owner); }
struct Component {
    std::array<char, 256> bytes{};
    int32_t length = 0;
};
bool AllocateComponent(void* context, int32_t length, char** buffer) {
    auto& component = *static_cast<Component*>(context);
    if (length <= 0 || static_cast<size_t>(length) > component.bytes.size()) return false;
    component.length = length;
    *buffer = component.bytes.data();
    return true;
}

binder_status_t GetFd(AIBinder* binder, transaction_code_t code, const AParcel* input, AParcel* output) {
    if (code != 1) return STATUS_UNKNOWN_TRANSACTION;
    const auto* owner = static_cast<const Owner*>(AIBinder_getUserData(binder));
    if (!owner || !*owner) return STATUS_DEAD_OBJECT;
    const auto& state = **owner;
    const uid_t uid = AIBinder_getCallingUid();
    if (std::find(state.callers.begin(), state.callers.end(), uid) == state.callers.end())
        return STATUS_PERMISSION_DENIED;
    Component component;
    binder_status_t status = AParcel_readString(input, &component, AllocateComponent);
    if (status != STATUS_OK) return status;
    if (component.length < 2 || component.bytes[component.length - 1] != '\0' ||
        std::find(component.bytes.begin(), component.bytes.begin() + component.length - 1, '\0') !=
            component.bytes.begin() + component.length - 1) return STATUS_BAD_VALUE;
    int32_t protocol = 0;
    status = AParcel_readInt32(input, &protocol);
    if (status != STATUS_OK) return status;
    ndk::ScopedFileDescriptor peer;
    const int result = state.connect(std::string_view(component.bytes.data(), component.length - 1),
                                      protocol, peer);
    if (result < 0 || peer.get() < 0) {
        const int failure = result < 0 ? -result : EPROTO;
        return AParcel_writeStatusHeader(output, ndk::ScopedAStatus::fromServiceSpecificError(failure).get());
    }
    status = AParcel_writeStatusHeader(output, ndk::ScopedAStatus::ok().get());
    if (status == STATUS_OK) status = AParcel_writeInt32(output, 1); // Non-null IXRCBParcelableFd.
    if (status != STATUS_OK) return status;
    const int32_t start = AParcel_getDataPosition(output);
    if (start < 0) return STATUS_BAD_VALUE;
    status = AParcel_writeInt32(output, 0); // Size, including this field.
    if (status == STATUS_OK) status = AParcel_writeInt32(output, 1); // fdValid.
    if (status == STATUS_OK) status = AParcel_writeParcelFileDescriptor(output, peer.get());
    if (status != STATUS_OK) return status;
    const int32_t end = AParcel_getDataPosition(output);
    if (end <= start) return STATUS_BAD_VALUE;
    status = AParcel_setDataPosition(output, start);
    if (status == STATUS_OK) status = AParcel_writeInt32(output, end - start);
    if (status == STATUS_OK) status = AParcel_setDataPosition(output, end);
    // Parcel owns a duplicate after writeParcelFileDescriptor. Vendor owns the
    // opposite endpoint after its successful transaction; no integer fd is
    // transported as a substitute for an actual descriptor.
    return status;
}
} // namespace

int ConnectOriginalQxrFd(std::string_view component, int32_t protocol, ndk::ScopedFileDescriptor& peer) {
    peer.set(-1);
    const auto found = std::find_if(std::begin(routes), std::end(routes),
        [&](const Route& route) { return component == route.component; });
    if (found == std::end(routes)) return -ENOTSUP;
    using Check = AIBinder* (*)(const char*);
    const auto check = reinterpret_cast<Check>(dlsym(RTLD_DEFAULT, "AServiceManager_checkService"));
    if (!check) return -ENOSYS;
    ndk::SpAIBinder service(check(found->service));
    if (!service.get()) return -ENOTCONN;
    static std::array<AIBinder_Class*, std::size(routes)> classes{};
    static std::once_flag initialized;
    std::call_once(initialized, [] {
        for (size_t i = 0; i != std::size(routes); ++i)
            classes[i] = AIBinder_Class_define(routes[i].descriptor, EmptyCreate, EmptyDestroy, NotServer);
    });
    if (!AIBinder_associateClass(service.get(), classes[found - routes])) return -EPROTO;
    int endpoints[2];
    if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, endpoints) != 0) return -errno;
    ndk::ScopedFileDescriptor vendor(endpoints[0]), consumer(endpoints[1]);
    ndk::ScopedAParcel request, reply;
    binder_status_t status = AIBinder_prepareTransaction(service.get(), request.getR());
    // Original V1 NDK setFd writes just the PFD and int32, in that order. The
    // PFD API itself emits its nullable representation; do not add another 1.
    if (status == STATUS_OK) status = AParcel_writeParcelFileDescriptor(request.get(), vendor.get());
    if (status == STATUS_OK) status = AParcel_writeInt32(request.get(), protocol);
    if (status == STATUS_OK) status = AIBinder_transact(service.get(), 1, request.getR(), reply.getR(), 0);
    if (status != STATUS_OK) return status;
    ndk::ScopedAStatus response;
    status = AParcel_readStatusHeader(reply.get(), response.getR());
    if (status != STATUS_OK) return status;
    if (!response.isOk()) {
        const int error = response.getServiceSpecificError();
        return error > 0 ? -error : -EIO;
    }
    int32_t result = -EPROTO;
    status = AParcel_readInt32(reply.get(), &result);
    if (status != STATUS_OK) return status;
    // The original Java XRCB checks for -1. Preserve any negative failure;
    // nonnegative vendor results mean that this endpoint was accepted.
    if (result < 0) return result;
    peer = std::move(consumer);
    return result;
}

ndk::SpAIBinder MakeQxrBootstrapBinder(std::span<const uid_t> callers, ConnectQxrFd connect) {
    if (callers.empty() || !connect) return {};
    auto state = std::make_shared<State>();
    state->callers.assign(callers.begin(), callers.end());
    state->connect = connect;
    static AIBinder_Class* server_class = AIBinder_Class_define(
        qxr_bootstrap_descriptor, CreateOwner, DestroyOwner, GetFd);
    return ndk::SpAIBinder(AIBinder_new(server_class, &state));
}
} // namespace vrx
