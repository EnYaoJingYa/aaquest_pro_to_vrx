#include "vrx_meta_camera_provider.h"

#include <android/log.h>
#include <cutils/ashmem.h>
#include <hwbinder/IPCThreadState.h>
#include <cerrno>
#include <mutex>

namespace vrx {
namespace {
constexpr char tag[] = "VrxMetaCameraProvider";
using ::android::sp;
using ::android::hardware::Return;

Return<meta::Result> Unsupported(const char* method) {
    __android_log_print(ANDROID_LOG_ERROR, tag, "%s unsupported result=%d", method, -ENOTSUP);
    return meta::Result::error;
}

class CameraProvider final : public meta::ICameraProvider {
public:
    explicit CameraProvider(std::unique_ptr<MetaCameraProviderBackend> backend)
        : backend_(std::move(backend)) {}

    Return<void> getProperties(PropertiesCallback callback) override {
        meta::hidl_vec<meta::CameraProperties> properties;
        int result;
        {
            std::lock_guard lock(mutex_);
            result = backend_->Properties(properties);
        }
        Log("getProperties", result);
        // Never send partial capabilities after an acquisition error.
        if (result) properties = {};
        callback(result ? meta::Result::error : meta::Result::success, properties);
        return {};
    }

    Return<void> getCalibrationData(uint32_t id, CalibrationCallback callback) override {
        meta::hidl_handle calibration;
        int result;
        {
            std::lock_guard lock(mutex_);
            result = backend_->Calibration(id, calibration);
        }
        const auto handle = calibration.getNativeHandle();
        if (!result && (!handle || handle->numFds != 2 || handle->numInts != 0 ||
                        handle->data[0] < 0 || handle->data[1] < 0 ||
                        ashmem_get_size_region(handle->data[0]) <= 0 ||
                        ashmem_get_size_region(handle->data[1]) <= 0)) result = -EINVAL;
        __android_log_print(ANDROID_LOG_INFO, tag, "getCalibrationData camera=%u result=%d", id, result);
        if (result) calibration = {};
        callback(result ? meta::Result::error : meta::Result::success, calibration);
        return {};
    }

    Return<sp<meta::ICameraStream>> getStream(meta::FrameType type) override {
        std::lock_guard lock(mutex_);
        auto stream = backend_->Stream(type);
        __android_log_print(ANDROID_LOG_INFO, tag, "getStream type=%u available=%d",
                            static_cast<uint32_t>(type), static_cast<int>(stream != nullptr));
        return stream;
    }

    Return<sp<meta::ICameraStream>> getStreamByPurpose(const meta::hidl_string& system,
                                                     const meta::hidl_string& purpose) override {
        std::lock_guard lock(mutex_);
        auto stream = backend_->StreamByPurpose(system, purpose);
        __android_log_print(ANDROID_LOG_INFO, tag, "getStreamByPurpose system=%s purpose=%s available=%d",
                            system.c_str(), purpose.c_str(), static_cast<int>(stream != nullptr));
        return stream;
    }

    Return<sp<meta::ICameraStreamControlTarget>> getStreamController(
            const meta::hidl_string& system, const meta::hidl_string& purpose) override {
        std::lock_guard lock(mutex_);
        auto controller = backend_->Controller(system, purpose);
        __android_log_print(ANDROID_LOG_INFO, tag, "getStreamController system=%s purpose=%s available=%d",
                            system.c_str(), purpose.c_str(), static_cast<int>(controller != nullptr));
        return controller;
    }

    Return<meta::Result> controlStreams(
            const meta::hidl_vec<sp<meta::ICameraStreamControlTarget>>& streams,
            meta::StreamCommand command) override {
        std::lock_guard lock(mutex_);
        const int result = backend_->Control(streams, command);
        Log("controlStreams", result);
        return result ? meta::Result::error : meta::Result::success;
    }

    Return<void> applyMuxModeByName(const meta::hidl_string& system, const meta::hidl_string& name,
                                  TransitionCallback callback) override {
        return SelectMuxMode(system, std::string_view(name.c_str(), name.size()), callback);
    }
    Return<void> applyMuxMode(const meta::hidl_string& system, uint8_t index,
                            TransitionCallback callback) override {
        return SelectMuxMode(system, index, callback);
    }
    Return<void> registerMuxModeTransitionCallback(const sp<meta::ICameraProviderClient>& client,
            const meta::hidl_string& system, const sp<meta::IMuxModeTransitionCallback>& callback) override {
        std::lock_guard lock(mutex_);
        backend_->RegisterMuxCallback(client, system, callback);
        return {};
    }
    Return<meta::UtilityFrequency> getUtilityFrequency() override {
        std::lock_guard lock(mutex_);
        return backend_->UtilityFrequency();
    }
    Return<void> setUtilityFrequency(meta::UtilityFrequency requested, TransitionCallback callback) override {
        meta::Result result;
        {
            std::lock_guard lock(mutex_);
            result = backend_->SetUtilityFrequency(requested);
        }
        __android_log_print(ANDROID_LOG_INFO, tag, "setUtilityFrequency request=%u result=%d",
                            static_cast<uint32_t>(requested), static_cast<int>(result));
        callback(result, 0);
        return {};
    }
    Return<meta::Result> setMipiClockRate(const meta::hidl_string&, meta::MipiClockRate) override {
        return Unsupported("setMipiClockRate");
    }
    Return<void> getChannels(ChannelsCallback callback) override {
        meta::ChannelSettings channels;
        {
            std::lock_guard lock(mutex_);
            channels = backend_->Channels();
        }
        callback(channels);
        return {};
    }
    Return<meta::Result> setChannels(const meta::ChannelSettings&) override {
        return Unsupported("setChannels");
    }
    Return<meta::Result> setFrameRate(const meta::FrameRateSettings&) override {
        return Unsupported("setFrameRate");
    }
    Return<bool> getRawImageMode() override {
        std::lock_guard lock(mutex_);
        return backend_->RawImageMode();
    }
    Return<void> getCameraMuxModeConfig(ConfigCallback callback) override {
        meta::hidl_string catalog;
        int result;
        {
            std::lock_guard lock(mutex_);
            result = backend_->CameraMuxCatalog(catalog);
        }
        Log("getCameraMuxModeConfig", result);
        callback(result ? meta::Result::error : meta::Result::success, catalog);
        return {};
    }
    Return<void> getPurposeMetadata(const meta::hidl_string& purpose, const meta::hidl_string& system,
                                    PurposeCallback callback) override {
        meta::PurposeMetadata metadata;
        int result;
        {
            std::lock_guard lock(mutex_);
            result = backend_->ReadPurposeMetadata(system, purpose, metadata);
        }
        __android_log_print(ANDROID_LOG_INFO, tag,
            "getPurposeMetadata system=%s purpose=%s camera_ids=%zu stream_types=%zu result=%d",
            system.c_str(), purpose.c_str(), metadata.camera_ids.size(), metadata.stream_types.size(), result);
        if (result) metadata = {};
        callback(result ? meta::Result::error : meta::Result::success, metadata);
        return {};
    }
private:
    Return<void> SelectMuxMode(const meta::hidl_string& system, MetaCameraProviderBackend::MuxSelection mode,
                               const TransitionCallback& callback) {
        meta::Result result;
        MetaCameraProviderBackend::MuxUpdate update;
        {
            std::lock_guard lock(mutex_);
            result = backend_->SelectMuxMode(system, mode, update);
        }
        Log("selectMuxMode", static_cast<int>(result));
        // Never hold provider or stream locks across a remote callback.
        callback(result, update.sequence);
        if (result == meta::Result::success && update.sequence) {
            const uint32_t word = (uint32_t(update.sequence) << 8) | update.index;
            for (const auto& observer : update.observers) {
                if (!observer) continue;
                auto state = observer->initial;
                WorldMux::Describe(state, word);
                auto status = observer->callback->handleCameraConfigUpdate(state);
                if (!status.isOk()) Log("frame config notification", -EPIPE);
            }
            for (const auto& subscriber : update.subscribers) {
                if (!subscriber) continue;
                auto status = subscriber->handleMuxModeTransitionResult(
                    update.index, update.sequence, result);
                if (!status.isOk()) Log("mux transition notification", -EPIPE);
            }
        }
        return {};
    }
    static void Log(const char* method, int result) {
        const auto caller = ::android::hardware::IPCThreadState::self();
        __android_log_print(ANDROID_LOG_INFO, tag, "%s pid=%d uid=%d result=%d", method,
                            caller->getCallingPid(), caller->getCallingUid(), result);
    }
    std::mutex mutex_;
    std::unique_ptr<MetaCameraProviderBackend> backend_;
};
} // namespace

sp<meta::ICameraProvider> CreateMetaCameraProvider(std::unique_ptr<MetaCameraProviderBackend> backend) {
    return backend ? sp<meta::ICameraProvider>(new CameraProvider(std::move(backend))) : nullptr;
}
} // namespace vrx
