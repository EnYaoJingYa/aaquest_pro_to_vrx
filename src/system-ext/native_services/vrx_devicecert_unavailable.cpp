#include <android/hidl/base/1.0/BnHwBase.h>
#include <android/hidl/base/1.0/IBase.h>
#include <android/hidl/manager/1.0/IServiceManager.h>
#include <hidl/HidlBinderSupport.h>
#include <hidl/HidlTransportSupport.h>
#include <hidl/ServiceManagement.h>
#include <hidl/Static.h>
#include <hwbinder/Parcel.h>
#include <log/log.h>

#include <cstring>

namespace {

constexpr char kDescriptor[] = "vendor.oculus.hardware.devicecert@1.0::IDeviceCert";
constexpr int32_t kUnsupported = 102;  // OVRTZ_FAILURE_ERROR_UNSUPPORTED_CMD

using android::hardware::Return;
using android::hardware::Status;
using android::hardware::Void;
using android::hardware::hidl_handle;
using android::hardware::hidl_string;
using android::hardware::hidl_vec;
using android::hardware::IBinder;
using android::hardware::writeToParcel;
using android::hidl::base::V1_0::BnHwBase;
using android::hidl::base::V1_0::DebugInfo;
using android::hidl::base::V1_0::IBase;

class Description final : public IBase {
  public:
    Return<void> interfaceChain(interfaceChain_cb callback) override {
        hidl_vec<hidl_string> chain{kDescriptor, IBase::descriptor};
        callback(chain);
        return Void();
    }

    Return<void> interfaceDescriptor(interfaceDescriptor_cb callback) override {
        callback(kDescriptor);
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

class DeviceCertService final : public IBase, public BnHwBase {
  public:
    DeviceCertService() : BnHwBase(android::sp<IBase>(new Description())) {}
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
        if (code > 13) return BnHwBase::onTransact(code, data, reply, flags, callback);

        if (code == 4) {
            // A read-only key lookup is answerable on this backend: there
            // are no Meta keys. The boolean is the actual verification
            // decision. Signing, provisioning and nonce operations stay closed.
            if (!reply || !callback || (flags & IBinder::FLAG_ONEWAY)) return android::BAD_TYPE;
            if (!data.enforceInterface(kDescriptor)) return android::PERMISSION_DENIED;
            size_t handle;
            const void* buffer = nullptr;
            auto result = data.readBuffer(sizeof(hidl_string), &handle, &buffer);
            if (result != android::OK || !buffer) return android::BAD_VALUE;
            const auto& alias = *static_cast<const hidl_string*>(buffer);
            result = android::hardware::readEmbeddedFromParcel(alias, data, handle, 0);
            if (result != android::OK || !alias.size() || data.dataAvail()) return android::BAD_VALUE;
            result = writeToParcel(Status::ok(), reply);
            if (!result) result = reply->writeInt32(0);  // Query completed.
            if (!result) result = reply->writeBool(false);  // No matching key.
            if (!result) callback(*reply);
            return result;
        }
        if (code == 12) {
            // The original Java proxy reads an int followed by a HIDL string.
            // A String16 parcel has the wrong layout and fails in HwParcel.readString.
            // Keep the credential operation unsupported; never produce a nonce.
            if (!reply || !callback || (flags & IBinder::FLAG_ONEWAY)) return android::BAD_TYPE;
            if (!data.enforceInterface(kDescriptor)) return android::PERMISSION_DENIED;
            const hidl_string nonce{""};
            size_t parent;
            auto result = writeToParcel(Status::ok(), reply);
            if (result == android::OK) result = reply->writeInt32(kUnsupported);
            if (result == android::OK) result = reply->writeBuffer(&nonce, sizeof(nonce), &parent);
            if (result == android::OK) {
                result = android::hardware::writeEmbeddedToParcel(nonce, reply, parent, 0);
            }
            if (result == android::OK) callback(*reply);
            return result;
        }
        const Status ok = Status::ok();
        writeToParcel(ok, reply);
        switch (code) {
            case 9:   // getDeviceLockState
            case 13:  // verifyNonce
                if (reply->writeInt32(kUnsupported) != android::OK ||
                        reply->writeBool(false) != android::OK) {
                    return android::UNKNOWN_ERROR;
                }
                return android::NO_ERROR;
            case 6:  // sign
            case 7:  // loadCertificate
                if (reply->writeInt32(kUnsupported) != android::OK ||
                        reply->writeUint32(0) != android::OK) {
                    return android::UNKNOWN_ERROR;
                }
                return android::NO_ERROR;
            default:
                if (reply->writeInt32(kUnsupported) != android::OK ||
                        reply->writeBool(false) != android::OK) {
                    return android::UNKNOWN_ERROR;
                }
                return android::NO_ERROR;
        }
    }
};

}  // namespace

int main() {
    android::hardware::configureRpcThreadpool(1, true);

    android::sp<DeviceCertService> implementation = new DeviceCertService();
    android::sp<IBase> service = implementation;
    android::sp<IBinder> binder = implementation;
    android::hardware::details::getBnConstructorMap().set(
            std::string(kDescriptor),
            [binder](void*) -> android::sp<IBinder> { return binder; });
    android::sp<android::hidl::manager::V1_0::IServiceManager> manager =
            android::hardware::defaultServiceManager();
    if (manager == nullptr) {
        ALOGE("could not get hwservicemanager for device certificate provider");
        return 1;
    }
    auto registration = manager->add("default", service);
    if (!registration.isOk()) {
        ALOGE("device certificate provider add failed: %s",
              registration.description().c_str());
        return 1;
    }
    if (!bool(registration)) {
        ALOGE("hwservicemanager rejected device certificate provider");
        return 1;
    }

    ALOGI("registered unavailable IDeviceCert/default; credential operations fail closed");
    android::hardware::joinRpcThreadpool();
    return 0;
}
