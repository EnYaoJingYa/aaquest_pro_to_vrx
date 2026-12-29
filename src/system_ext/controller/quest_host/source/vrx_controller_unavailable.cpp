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
#include "vrx_controller_identity_cache.h"
#include "vrx_controller_paired.h"
#include "vrx_controller_pairing.h"
#include "vrx_controller_factory.h"
#include "vrx_controller_haptic.h"
#include "vrx_controller_quest_calibration.h"
#include "vrx_controller_state_stream.h"
#include <atomic>
#include <chrono>
#include <mutex>
#include <thread>

#include <algorithm>
#include <array>
#include <cerrno>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

namespace vrx {
namespace {

// Factory-persistent, non-secret identity metadata. Unlike /data it survives a
// userdata wipe so Nordic's stored bindings can reconnect on first boot.
constexpr char kIdentityCachePath[] =
    "/mnt/vendor/persist/misc/vrx_controller_identities.bin";
constexpr char kIdentityCacheTempPath[] =
    "/mnt/vendor/persist/misc/vrx_controller_identities.tmp";
constexpr char kLegacyIdentityCachePath[] =
    "/data/misc/vrx_controller/identities.bin";

int LoadIdentityCacheFile(const char* path, ControllerIdentityCache& cache) {
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return -errno;
    std::array<uint8_t, kIdentityCacheWireBytes + 1> wire{};
    size_t total = 0;
    int error = 0;
    while (total < wire.size()) {
        const ssize_t got = read(fd, wire.data() + total, wire.size() - total);
        if (got > 0) {
            total += static_cast<size_t>(got);
            continue;
        }
        if (!got) break;
        if (errno == EINTR) continue;
        error = -errno;
        break;
    }
    close(fd);
    if (error) return error;
    return DecodeControllerIdentityCache(wire.data(), total, cache);
}

int StoreIdentityCacheFile(const char* path, const char* temp,
                           const ControllerIdentityCache& cache) {
    std::array<uint8_t, kIdentityCacheWireBytes> wire{};
    const int encoded = EncodeControllerIdentityCache(cache, wire);
    if (encoded) return encoded;
    int fd = open(temp,
                  O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0640);
    if (fd < 0) return -errno;
    size_t written = 0;
    int error = 0;
    while (written < wire.size()) {
        const ssize_t count = write(fd, wire.data() + written, wire.size() - written);
        if (count > 0) {
            written += static_cast<size_t>(count);
            continue;
        }
        if (count < 0 && errno == EINTR) continue;
        error = count ? -errno : -ENOSPC;
        break;
    }
    if (!error && fsync(fd)) error = -errno;
    if (close(fd) && !error) error = -errno;
    if (!error && rename(temp, path))
        error = -errno;
    if (error) unlink(temp);
    return error;
}

int StoreIdentityCache(const ControllerIdentityCache& cache);

int LoadIdentityCache(ControllerIdentityCache& cache) {
    const int persistent = LoadIdentityCacheFile(kIdentityCachePath, cache);
    if (!persistent) return 0;
    ControllerIdentityCache legacy{};
    const int old = LoadIdentityCacheFile(kLegacyIdentityCachePath, legacy);
    if (!old) {
        cache = legacy;
        static std::atomic<unsigned> migration_logs{0};
        const int migrated = StoreIdentityCache(cache);
        if (migrated && !migration_logs.fetch_add(1))
            ALOGW("controller identity cache persistence migration result=%d", migrated);
        else if (!migrated && !migration_logs.fetch_add(1))
            ALOGI("controller identity cache migrated to persistent storage");
        return 0;
    }
    return persistent == -ENOENT ? old : persistent;
}

int StoreIdentityCache(const ControllerIdentityCache& cache) {
    return StoreIdentityCacheFile(kIdentityCachePath, kIdentityCacheTempPath, cache);
}

}  // namespace

int ReadMetaPairedControllersWithCache(MetaPairedControllers& output) {
    MetaPairedControllers live;
    const int result = ReadMetaPairedControllers(live);
    if (result) return result;
    ControllerIdentityCache cache{};
    const int loaded = LoadIdentityCache(cache);
    if (loaded && loaded != -ENOENT)
        ALOGW("controller identity cache read result=%d", loaded);
    return MergeCachedControllerIdentities(live, cache, output);
}

int RememberControllerIdentities(const MetaPairedControllers& observed) {
    ControllerIdentityCache cache{};
    const int loaded = LoadIdentityCache(cache);
    static std::atomic<unsigned> observed_load_errors{0};
    if (loaded && loaded != -ENOENT && !observed_load_errors.fetch_add(1))
        ALOGW("controller identity cache reset after read result=%d", loaded);
    if (loaded && loaded != -ENOENT) cache = {};
    if (!ObserveControllerIdentities(observed, cache)) return 0;
    const int stored = StoreIdentityCache(cache);
    static std::atomic<unsigned> observed_store_errors{0};
    if (stored && !observed_store_errors.fetch_add(1))
        ALOGW("controller identity cache write result=%d", stored);
    return stored;
}

}  // namespace vrx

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
    const bool cms_;
    std::atomic<bool> disposed_{false};
    std::atomic<unsigned> scans_{0};
public:
    ManagementBinder() : BnHwBase(android::sp<IBase>(new Description(kManagement))),
        owner_(android::hardware::IPCThreadState::self()->getCallingPid()),
        cms_([] {
            const char* sid = android::hardware::IPCThreadState::self()->getCallingSid();
            return sid && std::strcmp(sid, "u:r:cms_app:s0") == 0;
        }()) {}

    android::status_t onTransact(uint32_t code, const android::hardware::Parcel& request,
            android::hardware::Parcel* reply, uint32_t flags, TransactCallback callback) override {
        if (code >= 0x0f000000) return BnHwBase::onTransact(code, request, reply, flags, callback);
        if (!reply || !callback || (flags & IBinder::FLAG_ONEWAY)) return android::BAD_TYPE;
        if (owner_ != android::hardware::IPCThreadState::self()->getCallingPid() ||
                !request.enforceInterface(code == 1 ? kDisposable : kManagement))
            return android::PERMISSION_DENIED;
        if (code < 1 || code > 7) return android::UNKNOWN_TRANSACTION;
        if (code != 1 && disposed_.load()) return android::DEAD_OBJECT;
        uint64_t address = 0;
        if (code >= 3) {
            size_t handle;
            const void* raw = nullptr;
            if (request.readBuffer(sizeof(uint64_t), &handle, &raw) != android::OK || !raw)
                return android::BAD_VALUE;
            std::memcpy(&address, raw, sizeof(address));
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
            // S1154 pairs by a user-selected hand and never exposes a list
            // of unbound MACs. Offer the native panel once per CMS session.
            // Never invent advertisers or send a radio command during a scan.
            if (!scans_.fetch_add(1) && cms_) vrx::RequestPairingPanel();
            hidl_vec<uint8_t> empty;
            size_t handle;
            rc = reply->writeBuffer(&empty, sizeof(empty), &handle);
            if (!rc) rc = reply->writeEmbeddedBuffer(empty.data(), 0, nullptr, handle, 0);
            if (scans_.load() == 1) ALOGI("VRX hand selection requested cms=%d rc=%d", cms_, rc);
            if (!rc) callback(*reply);
            return rc;
        } else {
            int result = -EOPNOTSUPP;
            if (cms_ && code == 5) {
                // A successful slot bind may already have arrived on the
                // state stream. Only acknowledge this exact live address.
                unsigned hand;
                result = vrx::MatchControllerAddress(address, hand);
                if (result) vrx::RequestPairingPanel();
            } else if (cms_ && code == 6) {
                result = vrx::UnpairConfirmedAddress(address);
            }
            rc = reply->writeUint32(result == 0 ? 0 : 2);
            ALOGI("VRX management command=%u result=%d", code, result);
        }
        if (!rc) callback(*reply);
        return rc;
    }
};

class StreamingBinder final : public BnHwBase {
    vrx::ControllerChange change_;
    vrx::ControllerHaptic haptic_;
    std::atomic<unsigned> haptic_logs_{0};
public:
    StreamingBinder(vrx::ControllerChange change, vrx::ControllerHaptic haptic)
        : BnHwBase(android::sp<IBase>(new Description(kStreaming))),
          change_(std::move(change)), haptic_(std::move(haptic)) {
        setRequestingSid(true);
    }
    android::status_t onTransact(uint32_t code, const android::hardware::Parcel& request,
            android::hardware::Parcel* reply, uint32_t flags, TransactCallback callback) override {
        if (code >= 0x0f000000) return BnHwBase::onTransact(code, request, reply, flags, callback);
        if (!reply || !callback || (flags & IBinder::FLAG_ONEWAY)) return android::BAD_TYPE;
        if (!request.enforceInterface(code == 1 ? kDisposable : kStreaming))
            return android::PERMISSION_DENIED;
        uint64_t address = 0;
        if (code == 2 || code == 3 || code == 4 || code == 12) {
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
                const bool tracking =
                    sid && std::strcmp(sid, "u:r:trackingserver:s0") == 0;
                int hand = -1;
                const char* content = "";
                if (cms) {
                    hand = vrx::ControllerProfileHand(address, true, policy);
                    if (hand >= 0) content = vrx::kFactoryProfiles[hand];
                } else if (tracking) {
                    hand = vrx::ControllerAddressHand(address);
                    if (hand >= 0) {
                        content = hand == 0 ? vrx::kQuestVrxLeftCalibration
                                            : vrx::kQuestVrxRightCalibration;
                    }
                }
                const Calibration profile{0, {}, hidl_string(content)};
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
            if (code == 12) {
                double seconds = 0;
                uint8_t count = 0;
                bool flag = false;
                if (request.readDouble(&seconds) != android::OK
                        || request.readUint8(&count) != android::OK
                        || request.readBool(&flag) != android::OK
                        || !count) return android::BAD_VALUE;
                hidl_vec<uint8_t> samples;
                size_t samples_handle = 0, child_handle = 0;
                const void* samples_raw = nullptr;
                auto rc = request.readBuffer(sizeof(samples), &samples_handle, &samples_raw);
                if (rc != android::OK || !samples_raw) return android::BAD_VALUE;
                samples = *static_cast<const hidl_vec<uint8_t>*>(samples_raw);
                rc = android::hardware::readEmbeddedFromParcel(
                    samples, request, samples_handle, 0, &child_handle);
                if (rc != android::OK || samples.size() != count || request.dataAvail())
                    return android::BAD_VALUE;
                vrx::ControllerHapticPulse pulse;
                const int decoded = vrx::DecodeQuestBufferedHaptic(
                    seconds, samples.data(), samples.size(), flag, pulse);
                if (decoded) return android::BAD_VALUE;
                const int64_t duration = pulse.duration_ns;
                const float amplitude = pulse.amplitude;
                if (++haptic_logs_ == 1 || haptic_logs_ % 100 == 0)
                    ALOGI("Quest buffered haptic duration_ns=%lld samples=%u flag=%d amplitude=%.3f",
                          (long long)duration, unsigned(count), flag, double(amplitude));
                if (!pulse.active) {
                    const auto result = writeToParcel(Status::ok(), reply);
                    if (result == android::OK) callback(*reply);
                    return result;
                }
                const int result = haptic_ ? haptic_(address, duration, 0.f, amplitude) : -ENOSYS;
                if (result) {
                    ALOGW("Controller haptic failed result=%d", result);
                    return result == -EINVAL ? android::BAD_VALUE
                         : result == -ENOENT ? android::NAME_NOT_FOUND
                         : result == -ETIMEDOUT ? android::TIMED_OUT
                         : android::UNKNOWN_ERROR;
                }
                const auto status = writeToParcel(Status::ok(), reply);
                if (status == android::OK) callback(*reply);
                ALOGV("Controller haptic delivered address=%016llx duration_ns=%lld amplitude=%.3f",
                      (unsigned long long)address, (long long)duration, double(amplitude));
                return status;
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
    ControllerService() : BnHwBase(android::sp<IBase>(new Description())) {
        // HwBinder only exposes the calling SID when the published object
        // requests it before registration. getPairedControllers needs the SID
        // to split CMS and trackingserver capability views.
        setRequestingSid(true);
    }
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
            const char* sid = android::hardware::IPCThreadState::self()->getCallingSid();
            const bool tracking_server =
                sid && std::strcmp(sid, "u:r:trackingserver:s0") == 0;
            vrx::MetaPairedControllers current;
            // At most one outstanding enumeration may wait. Keep the second
            // Binder worker available to the original trackingservice.
            std::unique_lock guard(enumeration_, std::try_to_lock);
            if (!guard.owns_lock()) return -EAGAIN;
            using Clock = std::chrono::steady_clock;
            const auto start = Clock::now();
            const int error = vrx::AwaitPairedControllers(
                    current, vrx::ReadMetaPairedControllersWithCache,
                    [start](int delay_ms) {
                        auto delay = std::chrono::milliseconds(delay_ms);
                        if (Clock::now() + delay >= start + std::chrono::seconds(15)) return false;
                        std::this_thread::sleep_for(delay);
                        return Clock::now() < start + std::chrono::seconds(15);
                    });
            guard.unlock();
            // Only bit 9 applies. Quest tracks the physical VRX markers.
            if (!error && (current.address_unavailable[0] || current.address_unavailable[1]))
                ALOGI("Nordic identity pending left=%d right=%d; monitoring state stream",
                      int(current.address_unavailable[0]), int(current.address_unavailable[1]));
            if (!error && (current.BatteryPending(0) || current.BatteryPending(1)))
                ALOGW("Nordic discovery incomplete left_error=%d right_error=%d",
                      current.errors[0], current.errors[1]);
            ALOGI("controller enumeration count=%zu status=%d cached_left=%d cached_right=%d tracking_server=%d duration_ms=%lld",
                  current.size, error, int(current.cached[0]), int(current.cached[1]),
                  int(tracking_server),
                  static_cast<long long>(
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

android::sp<IBinder> vrx::CreateStreamingBinder(
        vrx::ControllerChange change, vrx::ControllerHaptic haptic) {
    return new StreamingBinder(std::move(change), std::move(haptic));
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
    if (const int error = vrx::StartPairingService())
        ALOGE("VRX pairing panel transport unavailable error=%d", error);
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
    if (!service.isRequestingSid()) return 21;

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
        auto invoke = [&](unsigned code, const char* name) -> int {
            android::hardware::Parcel in, out;
            if (in.writeInterfaceToken(name)) return 15;
            in.setDataPosition(0);
            unsigned calls = 0;
            auto rc = management->onTransact(code, in, &out, 0, [&](auto&) { ++calls; });
            if (rc) return calls ? 17 : rc;
            if (calls != 1 || !CheckStatus(out, true)) return 18;
            return 0;
        };
        if (invoke(2, kStreaming) != android::PERMISSION_DENIED ||
            invoke(2, kManagement) || invoke(1, kDisposable) ||
            invoke(2, kManagement) != android::DEAD_OBJECT) return 20;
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
