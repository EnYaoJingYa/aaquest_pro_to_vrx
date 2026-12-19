#include <android/hidl/base/1.0/BnHwBase.h>
#include <android/hidl/base/1.0/IBase.h>
#include <android/hidl/manager/1.0/IServiceManager.h>
#include <hidl/HidlSupport.h>
#include <hidl/Static.h>
#include <hidl/HidlTransportSupport.h>
#include <hidl/ServiceManagement.h>
#include <hidl/Status.h>
#include <hwbinder/IPCThreadState.h>
#include <log/log.h>
#include "vrx_controller_paired.h"
#include "vrx_controller_factory.h"
#include "vrx_controller_state_stream.h"
#include <atomic>
#include <chrono>
#include <mutex>
#include <thread>

#include <algorithm>
#include <array>
#include <cerrno>
#include <cstring>

namespace {

constexpr char kDescriptor[] =
    "vendor.oculus.hardware.sensors@1.0::IControllerProvider";

using android::hardware::Return;
using android::hardware::Status;
using android::hardware::Void;
using android::hardware::hidl_handle;
using android::hardware::hidl_string;
using android::hardware::hidl_vec;
using android::hardware::writeToParcel;
using android::hardware::IBinder;
using android::hidl::base::V1_0::BnHwBase;
using android::hidl::base::V1_0::DebugInfo;
using android::hidl::base::V1_0::IBase;

constexpr char kStreaming[] = "vendor.oculus.hardware.sensors@1.0::IControllerStreamingClient";
constexpr char kDisposable[] = "vendor.oculus.hardware.sensors@1.0::IDisposable";
constexpr char kManagement[] = "vendor.oculus.hardware.sensors@1.0::IControllerManagementClient";

class Description final : public IBase {
    const char* const name_;
  public:
    explicit Description(const char* name = kDescriptor) : name_(name) {}
    Return<void> interfaceChain(interfaceChain_cb callback) override {
        hidl_vec<hidl_string> chain{kDescriptor, IBase::descriptor};
        if (name_ != kDescriptor) chain = hidl_vec<hidl_string>{name_, kDisposable, IBase::descriptor};
        callback(chain);
        return Void();
    }

    Return<void> interfaceDescriptor(interfaceDescriptor_cb callback) override {
        callback(name_);
        return Void();
    }

    Return<void> getHashChain(getHashChain_cb callback) override {
        hidl_vec<android::hardware::hidl_array<uint8_t, 32>> hashes(1);
        callback(hashes);
        return Void();
    }

    Return<void> debug(const hidl_handle&, const hidl_vec<hidl_string>&) override {
        return Void();
    }

    Return<void> setHALInstrumentation() override { return Void(); }

    Return<bool> linkToDeath(
            const android::sp<android::hardware::hidl_death_recipient>&, uint64_t) override {
        return false;
    }

    Return<void> ping() override { return Void(); }

    Return<void> getDebugInfo(getDebugInfo_cb callback) override {
        DebugInfo info{};
        callback(info);
        return Void();
    }

    Return<void> notifySyspropsChanged() override { return Void(); }

    Return<bool> unlinkToDeath(
            const android::sp<android::hardware::hidl_death_recipient>&) override {
        return true;
    }
};

// Quest v74 switches from streaming to this client during setup. Nordic's
// stored slots are already bonded and must never be advertised as new peers.
class ManagementBinder final : public BnHwBase {
    const int owner_;
    std::atomic<bool> disposed_{false};
    std::atomic<unsigned> scans_{0};
public:
    ManagementBinder() : BnHwBase(android::sp<IBase>(new Description(kManagement))),
        owner_(android::hardware::IPCThreadState::self()->getCallingPid()) {}

    android::status_t onTransact(uint32_t code, const android::hardware::Parcel& request,
            android::hardware::Parcel* reply, uint32_t flags, TransactCallback callback) override {
        if (code >= 0x0f000000) return BnHwBase::onTransact(code, request, reply, flags, callback);
        if (!reply || !callback || (flags & IBinder::FLAG_ONEWAY)) return android::BAD_TYPE;
        if (owner_ != android::hardware::IPCThreadState::self()->getCallingPid() ||
                !request.enforceInterface(code == 1 ? kDisposable : kManagement))
            return android::PERMISSION_DENIED;
        if (code < 1 || code > 7) return android::UNKNOWN_TRANSACTION;
        if (code != 1 && disposed_.load()) return android::DEAD_OBJECT;
        if (code >= 3) {
            size_t handle;
            const void* raw = nullptr;
            if (request.readBuffer(sizeof(uint64_t), &handle, &raw) != android::OK || !raw)
                return android::BAD_VALUE;
            if (code == 7) {
                uint32_t type;
                android::sp<IBinder> progress;
                uint64_t cookie;
                if (request.readUint32(&type) || request.readNullableStrongBinder(&progress) ||
                        request.readUint64(&cookie)) return android::BAD_VALUE;
            }
        }
        if (request.dataAvail()) return android::BAD_VALUE;
        auto rc = writeToParcel(Status::ok(), reply);
        if (rc) return rc;
        if (code == 1) {
            disposed_.store(true);
            ALOGI("VRX management dispose pid=%d scans=%u", owner_, scans_.load());
        } else if (code == 2) {
            // No unpaired advertisers from the Nordic backend. The v74
            // vector header and zero-length child must live through callback.
            hidl_vec<uint8_t> empty;
            size_t handle;
            rc = reply->writeBuffer(&empty, sizeof(empty), &handle);
            if (!rc) rc = reply->writeEmbeddedBuffer(empty.data(), 0, nullptr, handle, 0);
            if (!scans_.fetch_add(1)) ALOGI("VRX management scan pid=%d new=0 rc=%d", owner_, rc);
            if (!rc) callback(*reply);
            return rc;
        } else {
            // The v74 management wrapper uses result 2 for failure. No
            // DMM, radio writes, unpairing, new bonds or firmware changes.
            rc = reply->writeUint32(2);
            ALOGW("VRX management command=%u unavailable", code);
        }
        if (!rc) callback(*reply);
        return rc;
    }
};

class StreamingBinder final : public BnHwBase {
    vrx::ControllerChange change_;
public:
    explicit StreamingBinder(vrx::ControllerChange change)
        : BnHwBase(android::sp<IBase>(new Description(kStreaming))), change_(std::move(change)) {
        setRequestingSid(true);
    }
    android::status_t onTransact(uint32_t code, const android::hardware::Parcel& request,
            android::hardware::Parcel* reply, uint32_t flags, TransactCallback callback) override {
        if (code >= 0x0f000000) return BnHwBase::onTransact(code, request, reply, flags, callback);
        if (!reply || !callback || (flags & IBinder::FLAG_ONEWAY)) return android::BAD_TYPE;
        if (!request.enforceInterface(code == 1 ? kDisposable : kStreaming))
            return android::PERMISSION_DENIED;
        uint64_t address = 0;
        if (code == 2 || code == 3 || code == 4) {
            size_t handle;
            const void* raw = nullptr;
            const auto rc = request.readBuffer(sizeof(address), &handle, &raw);
            if (rc != android::OK) return rc;
            std::memcpy(&address, raw, sizeof(address));
            if (code == 2) {
                // CMS 0xce320 caches the supplied model verbatim. The independent
                // trackingserver parser requires Touch-specific IMU and lens
                // fields. Never direct a Lenovo profile to that decoder.
                uint8_t policy = 0;
                if (request.readUint8(&policy) != android::OK || !address)
                    return android::BAD_VALUE;
                const auto access = change_(code, address);
                if (access != android::OK) return access;
                struct Calibration {
                    uint16_t version;
                    uint8_t reserved[6];
                    hidl_string contents;
                };
                static_assert(sizeof(Calibration) == 24 && offsetof(Calibration, contents) == 8);
                auto* caller = android::hardware::IPCThreadState::self();
                const char* sid = caller->getCallingSid();
                const bool cms = sid && std::strcmp(sid, "u:r:cms_app:s0") == 0;
                const int hand = vrx::ControllerProfileHand(address, cms, policy);
                const Calibration profile{0, {}, hidl_string(hand < 0 ? "" : vrx::kFactoryProfiles[hand])};
                size_t parent;
                auto result = writeToParcel(Status::ok(), reply);
                if (!result) result = reply->writeBuffer(&profile, sizeof(profile), &parent);
                if (!result) result = android::hardware::writeEmbeddedToParcel(
                    profile.contents, reply, parent, offsetof(Calibration, contents));
                ALOGI("VRX calibration pid=%d sid=%s policy=%u hand=%d bytes=%zu result=%d",
                      caller->getCallingPid(), sid ? sid : "unknown", policy, hand,
                      profile.contents.size(), result);
                if (!result) callback(*reply);
                return result;
            }
        } else if (code != 1) {
            ALOGW("controller stream unsupported code=%u", code);
            const auto rc = writeToParcel(Status::fromExceptionCode(
                    Status::EX_UNSUPPORTED_OPERATION, "unsupported controller stream operation"), reply);
            if (rc == android::OK) callback(*reply);
            return rc;
        }
        const auto rc = change_(code, address);
        ALOGI("controller stream command=%u result=%d", code, rc);
        if (rc != android::OK) return rc;
        const auto status = writeToParcel(Status::ok(), reply);
        if (status == android::OK) callback(*reply);
        return status;
    }
};

class ControllerService final : public IBase, public BnHwBase {
    std::mutex enumeration_;
  public:
    ControllerService() : BnHwBase(android::sp<IBase>(new Description())) {}
    using BnHwBase::linkToDeath;
    using BnHwBase::unlinkToDeath;

    Return<void> interfaceChain(interfaceChain_cb callback) override {
        return BnHwBase::getImpl()->interfaceChain(callback);
    }

    Return<void> interfaceDescriptor(interfaceDescriptor_cb callback) override {
        return BnHwBase::getImpl()->interfaceDescriptor(callback);
    }

    Return<void> getHashChain(getHashChain_cb callback) override {
        return BnHwBase::getImpl()->getHashChain(callback);
    }

    Return<void> debug(const hidl_handle& handle,
                       const hidl_vec<hidl_string>& options) override {
        return BnHwBase::getImpl()->debug(handle, options);
    }

    Return<void> setHALInstrumentation() override {
        return BnHwBase::getImpl()->setHALInstrumentation();
    }

    Return<bool> linkToDeath(
            const android::sp<android::hardware::hidl_death_recipient>& recipient,
            uint64_t cookie) override {
        return BnHwBase::getImpl()->linkToDeath(recipient, cookie);
    }

    Return<void> ping() override { return BnHwBase::getImpl()->ping(); }

    Return<void> getDebugInfo(getDebugInfo_cb callback) override {
        return BnHwBase::getImpl()->getDebugInfo(callback);
    }

    Return<void> notifySyspropsChanged() override {
        return BnHwBase::getImpl()->notifySyspropsChanged();
    }

    Return<bool> unlinkToDeath(
            const android::sp<android::hardware::hidl_death_recipient>& recipient) override {
        return BnHwBase::getImpl()->unlinkToDeath(recipient);
    }

    android::status_t onTransact(
            uint32_t code, const android::hardware::Parcel& data,
            android::hardware::Parcel* reply, uint32_t flags = 0,
            TransactCallback callback = nullptr) override {
        if (code > 25) return BnHwBase::onTransact(code, data, reply, flags, callback);

        if (code == 12) return vrx::OpenControllerStreamingClient(data, reply, flags, callback);
        if (code == 13) return vrx::PrepareControllerStateStream(data, reply, flags, callback);
        if (code == 15) return vrx::PrepareControllerImuStream(data, reply, flags, callback);
        if (code == 16) return vrx::PrepareControllerInputStream(data, reply, flags, callback);
        if (code == 14 || (code >= 17 && code <= 25))
            return vrx::PrepareOptionalControllerStream(code, data, reply, flags, callback);
        if (code == 1) {
            if (!reply || !callback || (flags & IBinder::FLAG_ONEWAY)) return android::BAD_TYPE;
            if (!data.enforceInterface(kDescriptor)) return android::PERMISSION_DENIED;
            vrx::MetaPairedControllers current;
            // At most one outstanding enumeration may wait. Keep the second
            // Binder worker available to the original trackingservice.
            std::unique_lock guard(enumeration_, std::try_to_lock);
            if (!guard.owns_lock()) return -EAGAIN;
            using Clock = std::chrono::steady_clock;
            const auto start = Clock::now();
            const int error = vrx::AwaitPairedControllers(current, vrx::ReadMetaPairedControllers,
                    [start](int delay_ms) {
                        auto delay = std::chrono::milliseconds(delay_ms);
                        if (Clock::now() + delay >= start + std::chrono::seconds(3)) return false;
                        std::this_thread::sleep_for(delay);
                        return Clock::now() < start + std::chrono::seconds(3);
                    });
            guard.unlock();
            if (!error && (current.address_unavailable[0] || current.address_unavailable[1]))
                ALOGI("Nordic identity pending left=%d right=%d; monitoring state stream",
                      int(current.address_unavailable[0]), int(current.address_unavailable[1]));
            ALOGI("controller enumeration count=%zu status=%d duration_ms=%lld",
                  current.size, error, static_cast<long long>(
                      std::chrono::duration_cast<std::chrono::milliseconds>(Clock::now() - start).count()));
            if (error) {
                ALOGE("getPairedControllers: Nordic snapshot failed (%d)", error);
                return error;
            }
            hidl_vec<vrx::MetaPairedController> wire;
            wire.setToExternal(current.controllers.data(), current.size);
            size_t handle;
            auto status = writeToParcel(Status::ok(), reply);
            if (status == android::OK) status = reply->writeBuffer(&wire, sizeof(wire), &handle);
            if (status == android::OK) {
                status = reply->writeEmbeddedBuffer(wire.data(), current.size * sizeof(wire[0]),
                                                    nullptr, handle, 0);
            }
            // The Binder reply must consume the header and records before they leave scope.
            if (status == android::OK) callback(*reply);
            return status;
        }

        if (!reply || !callback || (flags & IBinder::FLAG_ONEWAY)) return android::BAD_TYPE;
        if (!data.enforceInterface(kDescriptor)) return android::PERMISSION_DENIED;

        android::status_t status;
        if (code == 11) {
            if (data.dataAvail()) return android::BAD_VALUE;
            android::sp<IBinder> client = new ManagementBinder();
            status = writeToParcel(Status::ok(), reply);
            if (!status) status = reply->writeStrongBinder(client);
            ALOGI("VRX management open result=%d", status);
            if (!status) callback(*reply);
            return status;
        } else if (code == 10) {
            // The v74 Bn reads a 32-byte SecureDeviceInfo buffer before returning
            // its decision. This backend has no Meta trust provider.
            size_t handle;
            const void* device_info;
            status = data.readBuffer(32, &handle, &device_info);
            if (status != android::OK) return status;
            status = writeToParcel(Status::ok(), reply);
            if (status == android::OK) status = reply->writeBool(false);
        } else {
            // getHostInfo has no valid payload without a secure-host identity.
            static std::array<std::atomic<bool>, 26> logged{};
            if (!logged[code].exchange(true)) ALOGW("unsupported controller transaction %u", code);
            const char* message = code == 9 ? "secure host information unavailable"
                                            : "controller operation unavailable";
            status = writeToParcel(Status::fromExceptionCode(
                    Status::EX_UNSUPPORTED_OPERATION, message), reply);
        }
        if (status == android::OK) callback(*reply);
        return status;
    }
};

}  // namespace

android::sp<IBinder> vrx::CreateStreamingBinder(vrx::ControllerChange change) {
    return new StreamingBinder(std::move(change));
}

#ifndef VRX_CONTROLLER_SCAFFOLD_TEST
int main() {
    android::hardware::configureRpcThreadpool(2, true);
    android::sp<ControllerService> implementation = new ControllerService();
    android::sp<IBase> service = implementation;
    android::sp<IBinder> binder = implementation;
    android::hardware::details::getBnConstructorMap().set(
            std::string(kDescriptor),
            [binder](void*) -> android::sp<IBinder> { return binder; });
    android::sp<android::hidl::manager::V1_0::IServiceManager> manager =
            android::hardware::defaultServiceManager();
    if (manager == nullptr) {
        ALOGE("could not get hwservicemanager for controller scaffold");
        return 1;
    }
    auto registration = manager->add("default", service);
    if (!registration.isOk()) {
        ALOGE("controller scaffold add failed: %s",
              registration.description().c_str());
        return 1;
    }
    if (!bool(registration)) {
        ALOGE("hwservicemanager rejected controller scaffold");
        return 1;
    }
    ALOGI("registered IControllerProvider/default");
    android::hardware::joinRpcThreadpool();
    return 0;
}
#else
namespace {

bool CheckStatus(android::hardware::Parcel& reply, bool expect_ok) {
    reply.setDataPosition(0);
    Status status;
    if (android::hardware::readFromParcel(&status, reply) != android::OK) return false;
    return expect_ok ? status.isOk()
                     : status.exceptionCode() == Status::EX_UNSUPPORTED_OPERATION;
}

}  // namespace

int main() {
    ControllerService service;

    {
        android::hardware::Parcel request;
        android::hardware::Parcel reply;
        if (request.writeInterfaceToken("invalid.controller.test") != android::OK) return 1;
        request.setDataPosition(0);
        if (service.onTransact(1, request, &reply, 0, [](android::hardware::Parcel&) {}) !=
                android::PERMISSION_DENIED) return 2;
    }
    {
        android::hardware::Parcel request;
        android::hardware::Parcel reply;
        if (request.writeInterfaceToken(kDescriptor) != android::OK) return 3;
        request.setDataPosition(0);
        int replies = 0;
        if (service.onTransact(9, request, &reply, 0, [&](auto&) { ++replies; }) != android::OK ||
                replies != 1 || !CheckStatus(reply, false) || reply.dataAvail() != 0) return 4;
    }
    {
        android::hardware::Parcel request;
        android::hardware::Parcel reply;
        std::array<uint8_t, 32> device_info{};
        size_t handle;
        if (request.writeInterfaceToken(kDescriptor) != android::OK ||
                request.writeBuffer(device_info.data(), device_info.size(), &handle) != android::OK) return 5;
        request.setDataPosition(0);
        bool allowed = true;
        int replies = 0;
        if (service.onTransact(10, request, &reply, 0, [&](auto&) { ++replies; }) != android::OK ||
                replies != 1 || !CheckStatus(reply, true) ||
                reply.readBool(&allowed) != android::OK || allowed || reply.dataAvail() != 0) return 6;
    }
    {
        android::hardware::Parcel request;
        android::hardware::Parcel reply;
        if (request.writeInterfaceToken(kDescriptor) != android::OK) return 7;
        request.setDataPosition(0);
        int replies = 0;
        if (service.onTransact(10, request, &reply, 0, [&](auto&) { ++replies; }) == android::OK ||
                replies != 0) return 8;
    }
    {
        android::hardware::Parcel request;
        android::hardware::Parcel reply;
        if (request.writeInterfaceToken(kDescriptor) != android::OK) return 9;
        request.setDataPosition(0);
        int replies = 0;
        if (service.onTransact(11, request, &reply, 0, [&](auto&) { ++replies; }) != android::OK ||
                replies != 1 || !CheckStatus(reply, true)) return 10;
        android::sp<IBinder> binder;
        if (reply.readNullableStrongBinder(&binder) || !binder) return 14;
        auto* management = static_cast<ManagementBinder*>(binder.get());
        auto invoke = [&](unsigned code, const char* name, bool address) -> int {
            android::hardware::Parcel in, out;
            uint64_t value = 42;
            size_t handle;
            if (in.writeInterfaceToken(name)) return 15;
            if (address && in.writeBuffer(&value, sizeof(value), &handle)) return 16;
            in.setDataPosition(0);
            unsigned calls = 0;
            auto rc = management->onTransact(code, in, &out, 0, [&](auto&) { ++calls; });
            if (rc) return calls ? 17 : rc;
            if (calls != 1 || !CheckStatus(out, true)) return 18;
            if (code >= 3) {
                uint32_t result = 0;
                if (out.readUint32(&result) || result != 2) return 19;
            }
            return 0;
        };
        if (invoke(2, kStreaming, false) != android::PERMISSION_DENIED ||
            invoke(2, kManagement, false) || invoke(5, kManagement, true) ||
            invoke(6, kManagement, true) || invoke(1, kDisposable, false) ||
            invoke(2, kManagement, false) != android::DEAD_OBJECT) return 20;
    }
    {
        android::hardware::Parcel request;
        android::hardware::Parcel reply;
        if (service.onTransact(13, request, &reply) != android::BAD_TYPE) return 11;
        if (request.writeInterfaceToken(kDescriptor) != android::OK) return 12;
        request.setDataPosition(0);
        if (service.onTransact(13, request, &reply, 0, [](android::hardware::Parcel&) {}) ==
                android::OK) return 13;
    }
    return 0;
}
#endif
