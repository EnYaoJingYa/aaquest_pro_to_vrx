#include "vrx_meta_camera_endpoint.h"

#include <android-base/unique_fd.h>
#include <android/log.h>
#include <cutils/ashmem.h>
#include <cutils/native_handle.h>
#include <hwbinder/IPCThreadState.h>
#include <sys/mman.h>

#include <algorithm>
#include <atomic>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <cstring>
#include <limits>
#include <mutex>
#include <new>
#include <system_error>
#include <thread>

namespace vrx {

int DecodeMetaExposureGain(const meta::ExposureGainSettings& input, uint32_t expected_sensors,
                          MetaExposureGainRequest& output) noexcept {
    MetaExposureGainRequest decoded{};
    static_assert(sizeof(MetaExposureGainPair) == 16);
    if (!expected_sensors || expected_sensors > decoded.cameras.size()) return -EINVAL;
    std::memcpy(&decoded.count, input.bytes.data(), sizeof(decoded.count));
    if (decoded.count != expected_sensors) return -EINVAL;
    for (uint32_t i = 0; i < decoded.count; ++i) {
        auto& value = decoded.cameras[i];
        std::memcpy(&value, input.bytes.data() + 8 + i * 16, sizeof(value));
        if (!std::isfinite(value.duration) || !std::isfinite(value.gain) ||
                value.duration < 0 || value.gain < 0) return -ERANGE;
    }
    output = decoded;
    return 0;
}

int ValidateMetaCameraConfiguration(const meta::CameraStreamConfiguration& configuration,
    const MetaCameraFmqSourceConfig& source, std::span<const MetaCameraImageLayout> layouts) noexcept {
    const size_t count = source.CameraCount();
    if (!count || count > 4 || configuration.cameras.size() != count ||
            static_cast<size_t>(layouts.size()) != count || !source.width || !source.height) return -EPROTO;
    if (!std::isfinite(configuration.frame_rate_hz) || configuration.frame_rate_hz <= 0)
        return -EPROTO;
    uint32_t seen = 0;
    for (const auto& camera : configuration.cameras) {
        size_t eye = 0;
        while (eye < count && camera.camera_id != source.streams[eye / 2].ers_camera_ids[eye % 2])
            ++eye;
        if (eye == count) return -EPROTO;
        const auto& layout = layouts[eye];
        if ((seen & (1u << eye)) || camera.stream_type != source.stream_type ||
                layout.width != source.width || layout.height != source.height ||
                layout.format != source.format || layout.stride < layout.width ||
                camera.width != layout.width || camera.height != layout.height ||
                camera.stride != layout.stride || camera.format != layout.format) return -EPROTO;
        seen |= 1u << eye;
    }
    return seen == ((1u << count) - 1) ? 0 : -EPROTO;
}

int ReadMetaCameraConfiguration(const MetaCameraEndpointConfig& config,
    std::span<const MetaCameraImageLayout> layouts, meta::CameraStreamConfiguration& output) {
    if (!config.read_configuration) return -EINVAL;
    meta::CameraStreamConfiguration ready;
    int result = config.read_configuration(config.source, layouts, ready);
    if (result) return result;
    if (config.native_frame_rate_hz) {
        const double native_rate = *config.native_frame_rate_hz;
        if (ready.frame_rate_hz != 0 && ready.frame_rate_hz != native_rate) return -EPROTO;
        ready.frame_rate_hz = native_rate;
    }
    result = ValidateMetaCameraConfiguration(ready, config.source, layouts);
    if (!result) output = std::move(ready);
    return result;
}

namespace {
constexpr char tag[] = "VrxMetaCameraStream";
using ::android::sp;
using ::android::hardware::Return;

int MakeRecycleNotification(meta::FmqConfig& output) {
    ::android::base::unique_fd fd(ashmem_create_region("vrx-camera-recycle-event", 4096));
    if (fd.get() < 0) return -errno;
    void* data = mmap(nullptr, 4096, PROT_READ | PROT_WRITE, MAP_SHARED, fd.get(), 0);
    if (data == MAP_FAILED) return -errno;
    __atomic_store_n(static_cast<uint32_t*>(data), 0, __ATOMIC_RELEASE);
    if (munmap(data, 4096) != 0) return -errno;
    native_handle_t* handle = native_handle_create(1, 0);
    if (!handle) return -ENOMEM;
    handle->data[0] = fd.release();
    meta::FmqConfig ready{};
    ready.event_handle.setTo(handle, true);
    // Original CameraStream::prepareStream constant at service RVA 0x2d838.
    ready.read_notification = 2;
    ready.write_notification = 1;
    output = std::move(ready);
    return 0;
}

class CameraStreamEndpoint final : public meta::ICameraStream {
public:
    CameraStreamEndpoint(MetaCameraEndpointConfig config, std::shared_ptr<MetaCameraQueue> channel,
                         std::shared_ptr<MetaCameraFmqSource> source)
        : config_(std::move(config)), channel_(std::move(channel)), source_(std::move(source)) {}
    ~CameraStreamEndpoint() override {
        std::lock_guard lock(control_);
        Retire(false, false);
    }

    Return<void> getMetadata(MetadataCallback callback) override {
        meta::CameraStreamMetadata metadata;
        int result;
        try { result = source_->Metadata(metadata); }
        catch (const std::bad_alloc&) { result = -ENOMEM; }
        if (result) metadata = {};
        Log("getMetadata", result);
        callback(result ? meta::Result::error : meta::Result::success, metadata);
        return {};
    }

    Return<void> prepareStream(const sp<meta::ISensorClient>& client,
            const meta::CameraFrameDescriptor& frames, const meta::FmqConfig& notification,
            PrepareCallback callback) override {
        meta::CameraRecycleDescriptor descriptor;
        meta::FmqConfig recycle_notification{};
        int result;
        {
            std::lock_guard lock(control_);
            try {
                result = Prepare(client, frames, notification);
                if (!result) {
                    descriptor = *recycle_queue_->getDesc();
                    recycle_notification = recycle_notification_;
                }
            } catch (const std::bad_alloc&) {
                // Prepare handles its own setup exceptions. A failure here is
                // response descriptor cloning, before a reply was published.
                Retire(true, true);
                descriptor = {};
                recycle_notification = {};
                result = -ENOMEM;
            }
        }
        Log("prepareStream", result);
        // Binder callback/serialization runs outside control_: a consumer can
        // immediately issue getConfiguration/start on another Binder thread.
        callback(result ? meta::Result::error : meta::Result::success, descriptor, recycle_notification);
        return {};
    }

    Return<void> getConfiguration(const sp<meta::ISensorClient>& client,
                                  ConfigurationCallback callback) override {
        meta::CameraStreamConfiguration configuration;
        int result;
        {
            std::lock_guard lock(control_);
            try {
                result = Owns(client)
                    ? ReadMetaCameraConfiguration(config_, source_->ImageLayouts(), configuration)
                    : -EACCES;
            }
            catch (const std::bad_alloc&) { result = -ENOMEM; }
            catch (...) { result = -EFAULT; }
            for (const auto& camera : configuration.cameras) {
                __android_log_print(ANDROID_LOG_INFO, tag,
                    "getConfiguration camera=%u stream=%u size=%ux%u stride=%u format=%u "
                    "orientation=%u fps=%.3f expected=%ux%u result=%d",
                    camera.camera_id, camera.stream_type, camera.width, camera.height,
                    camera.stride, camera.format, camera.orientation, configuration.frame_rate_hz,
                    config_.source.width, config_.source.height, result);
            }
            if (result) configuration = {};
        }
        Log("getConfiguration", result);
        callback(result == -EACCES ? meta::Result::invalid_client :
            (result ? meta::Result::error : meta::Result::success), configuration);
        return {};
    }

    Return<meta::Result> streamControl(const sp<meta::ISensorClient>& client,
                                       meta::StreamCommand command) override {
        std::lock_guard lock(control_);
        int result = -EACCES;
        if (Owns(client)) {
            switch (command) {
            case meta::StreamCommand::start:
                result = return_error_.load();
                // A retry by the same owning consumer after a transient
                // process/camera teardown is idempotent. Do not turn a
                // duplicate start into a fatal MRSS assertion.
                if (!result && !started_) {
                    result = source_->Start();
                    for (int attempt = 1;
                         result && attempt <= 3 &&
                         (result == -EALREADY || result == -EBUSY || result == -EAGAIN);
                         ++attempt) {
                        const int stopped = source_->Stop();
                        std::this_thread::sleep_for(std::chrono::milliseconds(20));
                        const int retried = source_->Start();
                        __android_log_print(
                            ANDROID_LOG_WARN, tag,
                            "start retry attempt=%d previous=%d stop=%d result=%d purpose=%s",
                            attempt, result, stopped, retried,
                            config_.world_purpose.c_str());
                        result = retried;
                    }
                    if (result) {
                        const int stopped = source_->Stop();
                        __android_log_print(
                            ANDROID_LOG_ERROR, tag,
                            "start failed result=%d cleanup=%d purpose=%s",
                            result, stopped, config_.world_purpose.c_str());
                    }
                    if (!result) started_ = true;
                }
                break;
            case meta::StreamCommand::stop:
                result = source_->Stop();
                started_ = false;
                // Stop keeps the same FMQ and does not restart a failed
                // return worker. Only Prepare may clear its terminal error.
                break;
            case meta::StreamCommand::release:
                // Original removeStoppedClient rejects a still-started client.
                // Explicit release is the consumer's acknowledged teardown;
                // ordinary Stop does not release pending image leases.
                result = started_ ? -EBUSY : Retire(true, true);
                break;
            default: result = -EINVAL; break;
            }
        }
        __android_log_print(result ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO, tag,
            "streamControl command=%u result=%d outstanding=%zu purpose=%s pid=%d",
            static_cast<uint32_t>(command), result, channel_->Outstanding(), config_.world_purpose.c_str(),
            ::android::hardware::IPCThreadState::self()->getCallingPid());
        Log("streamControl", result);
        return result == -EACCES ? meta::Result::invalid_client :
            (result ? meta::Result::error : meta::Result::success);
    }

    // These controls need verified native control/online-calibration contracts.
    // Do not acknowledge writes that the hardware never performed.
    Return<meta::Result> writeSessionOcalData(const meta::hidl_string&,
            const meta::hidl_vec<uint8_t>&) override { return Unsupported("writeSessionOcalData"); }
    Return<void> setConfigUpdateHandling(const sp<meta::ISensorClient>& client,
            const sp<meta::IFrameConfigCallback>& handler, ConfigUpdateCallback callback) override {
        meta::MuxState state{};
        int result;
        {
            std::lock_guard lock(control_);
            try {
                if (!Owns(client)) result = -EACCES;
                else if (!handler) result = -EINVAL;
                else if (started_) result = -EBUSY;
                else if (fatal_) result = fatal_;
                else if ((result = return_error_.load()) == 0) {
                    result = InitialIotMux(state);
                    if (!result && config_.world_mux) {
                        auto& mux = *config_.world_mux;
                        std::lock_guard mux_lock(mux.mutex);
                        WorldMux::Describe(state, mux.active.load());
                        auto observer = std::make_shared<WorldMux::Observer>();
                        observer->initial = state;
                        observer->callback = handler;
                        result = -ENOSPC;
                        for (auto& entry : mux.observers) {
                            if (entry.expired() || entry.lock() == config_handler_) {
                                entry = observer;
                                config_handler_ = std::move(observer);
                                result = 0;
                                break;
                            }
                        }
                    } else if (!result) result = -ENODEV;
                }
            } catch (const std::bad_alloc&) { result = -ENOMEM; }
              catch (...) { result = -EFAULT; }
            __android_log_print(result ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO, tag,
                "setConfigUpdateHandling pid=%d result=%d cameras=%zu cycle_hz=%.3f purpose=%s",
                owner_pid_, result, size_t(state.cameras.size()), state.cycle_rate_hz,
                config_.world_purpose.c_str());
        }
        // One response outside the endpoint lock, even on failure.
        if (result) callback(result == -EACCES ? meta::Result::invalid_client :
                             meta::Result::error, meta::MuxState{});
        else callback(meta::Result::success, state);
        return {};
    }
    Return<meta::Result> startOverridingExposureSettings(const sp<meta::ISensorClient>&) override {
        return Unsupported("startOverridingExposureSettings");
    }
    Return<meta::Result> stopOverridingExposureSettings(const sp<meta::ISensorClient>&) override {
        return Unsupported("stopOverridingExposureSettings");
    }
    Return<void> setExposureGain(const sp<meta::ISensorClient>& client,
            const meta::ExposureGainSettings& settings) override {
        std::lock_guard lock(control_);
        if (!Owns(client)) {
            Log("setExposureGain", -EACCES);
            return {};
        }
        if (!config_.world_purpose.empty() && config_.world_purpose != "iot") {
            Log("setExposureGain non-owner purpose", -EACCES);
            return {};
        }
        if (__android_log_is_loggable(ANDROID_LOG_VERBOSE, tag, ANDROID_LOG_INFO)) {
            constexpr char digits[] = "0123456789abcdef";
            std::array<char, 337> raw{};
            for (size_t i = 0; i < settings.bytes.size(); ++i) {
                const auto value = std::to_integer<unsigned>(settings.bytes[i]);
                raw[2 * i] = digits[value >> 4];
                raw[2 * i + 1] = digits[value & 15];
            }
            __android_log_print(ANDROID_LOG_VERBOSE, tag, "setExposureGain raw=%s", raw.data());
        }
        MetaExposureGainRequest request{};
        std::array<QvrNativeExposureGain, 2> native{};
        const auto groups = std::span(native).first(config_.source.streams.size());
        int result;
        try {
            result = DecodeMetaExposureGain(settings, config_.source.CameraCount(), request);
            if (!result) result = config_.encode_exposure_gain(request, groups);
        }
        catch (const std::bad_alloc&) { result = -ENOMEM; }
        catch (...) { result = -EFAULT; }
        if (result) {
            // The original setter logs and drops unrepresentable requests
            // before touching the active hardware stream.
            Log("setExposureGain rejected before native write", result);
            return {};
        }
        try {
            result = source_->SetNativeExposureAndGain(groups);
        }
        catch (const std::bad_alloc&) { result = -ENOMEM; }
        catch (...) { result = -EFAULT; }
        ControlResult("setExposureGain", result);
        return {};
    }
    Return<void> setPhaseOffset(uint64_t phase) override {
        // Original CameraStream::setPhaseOffset at 0x5b378 only submits a
        // trigger request for the exact stream name "eye" (literal 0x2557f).
        // Eye streams are rejected by this VRX factory. Preserve the original
        // non-eye no-op instead of inventing a trigger control for SLAM cams.
        __android_log_print(ANDROID_LOG_INFO, tag,
            "setPhaseOffset stream=%s raw=%llu original_non_eye_noop=1",
            config_.original_stream_name.c_str(), static_cast<unsigned long long>(phase));
        return {};
    }
    Return<meta::Result> setCameraSyncMode(meta::CameraSyncMode) override {
        return Unsupported("setCameraSyncMode");
    }
    Return<meta::Result> setResolution(const meta::hidl_vec<meta::Resolution>&) override {
        return Unsupported("setResolution");
    }

private:
    void ControlResult(const char* method, int result) {
        Log(method, result);
        if (result) {
            fatal_ = result;
            return_error_ = result;
            const int stopped = source_->Stop();
            started_ = false;
            __android_log_print(ANDROID_LOG_ERROR, tag,
                "native control failed method=%s result=%d source_stop=%d", method, result, stopped);
        }
    }

    class Death final : public ::android::hardware::hidl_death_recipient {
    public:
        explicit Death(CameraStreamEndpoint* owner) : owner_(owner) {}
        void serviceDied(uint64_t generation,
                const ::android::wp<::android::hidl::base::V1_0::IBase>&) override {
            const auto owner = owner_.promote();
            if (!owner) return;
            std::lock_guard lock(owner->control_);
            if (owner->client_ && owner->generation_ == generation) {
                const int result = owner->Retire(false, true);
                __android_log_print(result ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO, tag,
                    "consumer died generation=%llu cleanup=%d",
                    static_cast<unsigned long long>(generation), result);
            }
        }
    private:
        ::android::wp<CameraStreamEndpoint> owner_;
    };

    int InitialIotMux(meta::MuxState& state) {
        const auto& streams = config_.source.streams;
        const auto hz = config_.native_frame_rate_hz.value_or(0);
        const bool front = config_.world_purpose == "mr_monochrome";
        if (config_.original_stream_name != "worldTracking" || !config_.source.map_frame ||
            streams.size() != (front ? 1u : 2u) || streams[0].native_stream != "tracking" ||
            (!front && streams[1].native_stream != "ctrl-tracking") ||
            streams[0].ers_camera_ids != std::array<uint32_t, 2>{0, 1} ||
            (!front && streams[1].ers_camera_ids != std::array<uint32_t, 2>{2, 3}) ||
            (hz != 50 && hz != 60)) return -ENOTSUP;
        meta::CameraStreamConfiguration config;
        const int status = ReadMetaCameraConfiguration(config_, source_->ImageLayouts(), config);
        if (status) return status;
        if (config.cameras.size() != streams.size() * 2) return -EPROTO;
        // v74 service 0xcd4b0..0xcd524 divides the base frequency by ALL
        // slots in the configuration. Only 0 and 2 carry iot frames.
        if (!config_.world_mux) return -ENODEV;
        WorldMux::Describe(state, config_.world_mux->active.load());
        state.cycle_rate_hz = config.frame_rate_hz / 4.0;
        state.mode.configuration = "default";
        state.mode.illuminations.resize(1);
        state.mode.illuminations[0].field0 = "constellation_led";
        auto& pulses = state.mode.illuminations[0].field16;
        pulses.resize(2);
        pulses[0] = 1;
        pulses[1] = 3;
        state.mode.purposes.resize(kVrxWorldPurposes.size());
        for (size_t i = 0; i < kVrxWorldPurposes.size(); ++i) {
            auto& purpose = state.mode.purposes[i];
            purpose.name = kVrxWorldPurposes[i];
            const auto mask = VrxSlotMask(kVrxWorldPurposes[i]);
            if (!mask) return -EPROTO;
            purpose.slots.resize(__builtin_popcount(mask));
            size_t next = 0;
            for (uint8_t slot = 0; slot < kVrxFrameTags.size(); ++slot)
                if (mask & (1u << slot)) purpose.slots[next++] = slot;
        }
        state.cameras = std::move(config.cameras);
        return 0;
    }

    bool Owns(const sp<meta::ISensorClient>& client) const {
        const auto caller = ::android::hardware::IPCThreadState::self();
        return client_ && client && ::android::hardware::interfacesEqual(client_, client) &&
               owner_pid_ == caller->getCallingPid() &&
               owner_uid_ == caller->getCallingUid();
    }

    int Prepare(const sp<meta::ISensorClient>& client, const meta::CameraFrameDescriptor& frames,
                const meta::FmqConfig& notification) {
        if (!client) return -EINVAL;
        if (client_ || return_worker_.joinable()) return -EBUSY;
        if (fatal_) return fatal_;
        if (generation_ == std::numeric_limits<uint64_t>::max()) return -EOVERFLOW;
        try {
            // The mapping is observational: never reset peer counters.
            MetaFrameSetQueue check(frames, false);
            if (!check.isValid() || !check.getQuantumCount() || check.getQuantumCount() > 1024 ||
                    check.availableToRead()) return -EINVAL;
            auto returns = std::make_unique<MetaFrameSetRecycleQueue>(
                std::max(check.getQuantumCount(), static_cast<size_t>(config_.source.buffer_count)), false);
            if (!returns->isValid()) return -ENOMEM;
            meta::FmqConfig signal{};
            int result = MakeRecycleNotification(signal);
            if (result) return result;
            result = channel_->Initialize(frames, *returns->getDesc(), notification, signal);
            if (result) {
                // Initialize can have created partial local mappings, but no
                // capture or response has been published to this consumer.
                Retire(false, true);
                return result;
            }
            channel_->Stop();
            recycle_queue_ = std::move(returns);
            recycle_notification_ = std::move(signal);
            const auto caller = ::android::hardware::IPCThreadState::self();
            owner_pid_ = caller->getCallingPid();
            owner_uid_ = caller->getCallingUid();
            client_ = client;
            sp<Death> death = new Death(this);
            const auto linked = client->linkToDeath(death, ++generation_);
            if (!linked.isOk() || !static_cast<bool>(linked)) {
                Retire(false, true);
                return -ENOTCONN;
            }
            death_ = death;
            return_stop_ = false;
            return_error_ = 0;
            return_worker_ = std::thread(&CameraStreamEndpoint::ReturnFrames, this, channel_, source_);
            // Retain this endpoint through explicit client release or Binder
            // death. Dropping a provider's local reference must not recycle
            // images that a still-live consumer may be reading.
            prepared_owner_ = this;
            __android_log_print(ANDROID_LOG_INFO, tag,
                "prepared pid=%d uid=%d generation=%llu forward=%zu recycle=%zu stream=%s",
                owner_pid_, owner_uid_, static_cast<unsigned long long>(generation_),
                check.getQuantumCount(), recycle_queue_->getQuantumCount(), config_.original_stream_name.c_str());
            return 0;
        } catch (const std::bad_alloc&) {
            Retire(true, true);
            return -ENOMEM;
        } catch (const std::system_error& error) {
            Retire(true, true);
            return error.code().value() > 0 ? -error.code().value() : -EIO;
        }
    }

    void ReturnFrames(std::shared_ptr<MetaCameraQueue> channel,
                      std::shared_ptr<MetaCameraFmqSource> source) noexcept {
        int result = 0;
        const bool hand = config_.world_purpose == "hand";
        uint64_t returned = 0;
        try {
            while (!return_stop_) {
                const int drained = source->DrainReturned();
                if (drained < 0) { result = drained; break; }
                // This endpoint owns one consumer's queue. A matching recycle
                // proves delivery to that client, never successful joint detection.
                if (hand && drained > 0) {
                    const auto previous = returned;
                    returned += static_cast<uint64_t>(drained);
                    if (!previous || previous / 120 != returned / 120)
                        __android_log_print(previous ? ANDROID_LOG_DEBUG : ANDROID_LOG_INFO, tag,
                            "hand recycled=%llu outstanding=%zu",
                            static_cast<unsigned long long>(returned), channel->Outstanding());
                }
                if (return_stop_) break;
                const int waited = channel->WaitReturned(20000000);
                if (waited && waited != -ETIMEDOUT && waited != -EAGAIN && waited != -EINTR) {
                    result = waited;
                    break;
                }
            }
        } catch (...) { result = -EFAULT; }
        if (result) {
            return_error_ = result;
            source->Stop();
            __android_log_print(ANDROID_LOG_ERROR, tag,
                "return worker stopped result=%d outstanding=%zu purpose=%s",
                result, channel->Outstanding(), config_.world_purpose.c_str());
        }
    }

    int Retire(bool unlink, bool renew) {
        const int stopped = source_->Stop();
        return_stop_ = true;
        if (return_worker_.joinable()) return_worker_.join();
        const int released = source_->PeerDisconnected();
        const int worker_error = return_error_.load();
        if (unlink && client_ && death_) {
            const auto status = client_->unlinkToDeath(death_);
            if (!status.isOk()) __android_log_write(ANDROID_LOG_WARN, tag, "unlinkToDeath failed");
        }
        config_handler_.reset();
        client_.clear();
        death_.clear();
        recycle_queue_.reset();
        recycle_notification_ = {};
        owner_pid_ = -1;
        owner_uid_ = static_cast<uid_t>(-1);
        started_ = false;
        int rebound = 0;
        if (renew) {
            try {
                auto fresh = std::make_shared<MetaCameraQueue>();
                rebound = source_->RebindChannel(fresh);
                if (!rebound) channel_ = std::move(fresh);
            } catch (const std::bad_alloc&) { rebound = -ENOMEM; }
            if (!fatal_) fatal_ = stopped ? stopped : (released ? released : rebound);
        }
        const int result = stopped ? stopped : (released ? released : (worker_error ? worker_error : rebound));
        __android_log_print(result ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO, tag,
            "retire stop=%d release=%d worker=%d rebind=%d outstanding=%zu",
            stopped, released, worker_error, rebound, channel_->Outstanding());
        prepared_owner_.clear();
        return result;
    }

    static void Log(const char* method, int result) {
        const auto caller = ::android::hardware::IPCThreadState::self();
        __android_log_print(result ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO, tag,
            "%s pid=%d uid=%d result=%d", method, caller->getCallingPid(), caller->getCallingUid(), result);
    }
    static Return<meta::Result> Unsupported(const char* method) {
        Log(method, -ENOTSUP);
        return meta::Result::error;
    }

    MetaCameraEndpointConfig config_;
    std::shared_ptr<MetaCameraQueue> channel_;
    std::shared_ptr<MetaCameraFmqSource> source_;
    std::unique_ptr<MetaFrameSetRecycleQueue> recycle_queue_;
    meta::FmqConfig recycle_notification_{};
    std::mutex control_;
    sp<meta::ISensorClient> client_;
    std::shared_ptr<WorldMux::Observer> config_handler_;
    sp<Death> death_;
    sp<CameraStreamEndpoint> prepared_owner_;
    std::thread return_worker_;
    std::atomic<bool> return_stop_{true};
    std::atomic<int> return_error_{0};
    pid_t owner_pid_ = -1;
    uid_t owner_uid_ = static_cast<uid_t>(-1);
    uint64_t generation_ = 0;
    bool started_ = false;
    int fatal_ = 0;
};
} // namespace

int CreateMetaCameraEndpoint(MetaCameraEndpointConfig config, sp<meta::ICameraStream>& output,
                            std::shared_ptr<MetaCameraFmqSource>* physical_source) {
    if (!config.read_configuration || !config.encode_exposure_gain || config.original_stream_name.empty() ||
            config.original_stream_name.find('\0') != std::string::npos)
        return -EINVAL;
    if (config.original_stream_name == "eye") return -ENODEV;
    try {
        auto channel = std::make_shared<MetaCameraQueue>();
        std::shared_ptr<MetaCameraFmqSource> source;
        const int result = MetaCameraFmqSource::Create(config.source, channel, source);
        if (result) return result;
        output = new CameraStreamEndpoint(std::move(config), std::move(channel), source);
        // Allows the concrete physical provider to query calibration through
        // the same serialized capture client. Lifecycle remains with endpoint.
        if (physical_source) *physical_source = std::move(source);
        return 0;
    } catch (const std::bad_alloc&) { return -ENOMEM; }
}
} // namespace vrx
