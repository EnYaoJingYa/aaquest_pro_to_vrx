#include "vrx_meta_color_endpoint.h"

#include "vrx_native_camera_limits.h"
#include "vrx_qvr_camera_factory_calibration.h"

#include <android-base/unique_fd.h>
#include <android/log.h>
#include <cutils/ashmem.h>
#include <hwbinder/IPCThreadState.h>
#include <sys/mman.h>

#include <algorithm>
#include <atomic>
#include <cerrno>
#include <chrono>
#include <limits>
#include <memory>
#include <mutex>
#include <new>
#include <system_error>
#include <thread>

namespace vrx {
namespace {
constexpr char tag[] = "VrxMetaColorStream";
using ::android::sp;
using ::android::hardware::Return;

int MakeRecycleNotification(meta::FmqConfig& output) {
    ::android::base::unique_fd fd(
        ashmem_create_region("vrx-color-recycle-event", 4096));
    if (fd.get() < 0) return -errno;
    void* data = mmap(nullptr, 4096, PROT_READ | PROT_WRITE, MAP_SHARED,
                      fd.get(), 0);
    if (data == MAP_FAILED) return -errno;
    __atomic_store_n(static_cast<uint32_t*>(data), 0, __ATOMIC_RELEASE);
    if (munmap(data, 4096) != 0) return -errno;
    native_handle_t* handle = native_handle_create(1, 0);
    if (!handle) return -ENOMEM;
    handle->data[0] = fd.release();
    meta::FmqConfig ready{};
    ready.event_handle.setTo(handle, true);
    ready.read_notification = 2;
    ready.write_notification = 1;
    output = std::move(ready);
    return 0;
}

// Count consecutive empty polls only. Do not detach a healthy camera
// when the consumer is holding its entire pool or the queue is blocked.
struct ColorDeadline {
    long long since = -1;
    bool Expired(int status, bool full, long long now_ms) {
        if (status != -EAGAIN || full) {
            since = -1;
            return false;
        }
        if (since < 0) since = now_ms;
        if (now_ms - since < 3000) return false;
        since = -1;
        return true;
    }
};

bool Transient(int status) {
    return status == -EAGAIN || status == -ENOBUFS ||
           status == -ENODATA || status == -ESTALE ||
           status == -ETIMEDOUT || status == -EINTR;
}

class ColorStreamEndpoint final : public meta::ICameraStream {
public:
    ColorStreamEndpoint(
        MetaColorEndpointConfig config,
        std::shared_ptr<MetaCameraQueue> channel,
        std::unique_ptr<VrxColorSource> source,
        std::unique_ptr<MetaColorBridge> bridge,
        const std::array<NativeCameraLimits, 2>& limits,
        const std::array<MetaCameraImageLayout, 2>& layouts)
        : config_(std::move(config)),
          channel_(std::move(channel)),
          source_(std::move(source)),
          bridge_(std::move(bridge)),
          limits_(limits),
          layouts_(layouts) {}

    ~ColorStreamEndpoint() override {
        std::lock_guard lock(control_);
        Retire(false, false);
    }

    Return<void> getMetadata(MetadataCallback callback) override {
        meta::CameraStreamMetadata metadata;
        const int result = bridge_->Metadata(metadata);
        if (result) metadata = {};
        Log("getMetadata", result);
        callback(result ? meta::Result::error : meta::Result::success, metadata);
        return {};
    }

    Return<void> prepareStream(
        const sp<meta::ISensorClient>& client,
        const meta::CameraFrameDescriptor& frames,
        const meta::FmqConfig& notification,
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
                Retire(true, true);
                descriptor = {};
                recycle_notification = {};
                result = -ENOMEM;
            }
        }
        Log("prepareStream", result);
        callback(result ? meta::Result::error : meta::Result::success,
                 descriptor, recycle_notification);
        return {};
    }

    Return<void> getConfiguration(
        const sp<meta::ISensorClient>& client,
        ConfigurationCallback callback) override {
        meta::CameraStreamConfiguration configuration;
        int result;
        {
            std::lock_guard lock(control_);
            result = Owns(client) ? BuildConfiguration(configuration)
                                  : -EACCES;
            if (result) configuration = {};
            for (const auto& camera : configuration.cameras) {
                __android_log_print(
                    ANDROID_LOG_INFO, tag,
                    "getConfiguration camera=%u stream=%u size=%ux%u "
                    "stride=%u format=%u orientation=%u fps=%.3f pixels=%s "
                    "result=%d",
                    camera.camera_id, camera.stream_type, camera.width,
                    camera.height, camera.stride, camera.format,
                    camera.orientation, configuration.frame_rate_hz,
                    camera.camera_id == 4 ? "rgb-left" : "rgb-right", result);
            }
        }
        Log("getConfiguration", result);
        callback(result == -EACCES ? meta::Result::invalid_client :
                 (result ? meta::Result::error : meta::Result::success),
                 configuration);
        return {};
    }

    Return<meta::Result> streamControl(
        const sp<meta::ISensorClient>& client,
        meta::StreamCommand command) override {
        std::lock_guard lock(control_);
        int result = -EACCES;
        if (Owns(client)) {
            switch (command) {
            case meta::StreamCommand::start:
                result = worker_error_.load();
                // Duplicate start from the owning consumer is idempotent.
                if (!result && !started_) result = StartLocked();
                break;
            case meta::StreamCommand::stop:
                result = StopLocked();
                break;
            case meta::StreamCommand::release:
                result = started_ ? -EBUSY : Retire(true, true);
                break;
            default:
                result = -EINVAL;
                break;
            }
        }
        __android_log_print(
            result ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO, tag,
            "streamControl command=%u result=%d started=%d outstanding=%zu "
            "packet=%llu error=%d pid=%d",
            static_cast<uint32_t>(command), result, int(started_),
            channel_->Outstanding(),
            static_cast<unsigned long long>(packet_id_),
            worker_error_.load(),
            ::android::hardware::IPCThreadState::self()->getCallingPid());
        return result == -EACCES ? meta::Result::invalid_client :
               (result ? meta::Result::error : meta::Result::success);
    }

    Return<meta::Result> writeSessionOcalData(
        const meta::hidl_string&, const meta::hidl_vec<uint8_t>&) override {
        return Unsupported("writeSessionOcalData");
    }

    Return<void> setConfigUpdateHandling(
        const sp<meta::ISensorClient>& client,
        const sp<meta::IFrameConfigCallback>& handler,
        ConfigUpdateCallback callback) override {
        meta::MuxState state{};
        int result;
        {
            std::lock_guard lock(control_);
            if (!Owns(client)) result = -EACCES;
            else if (!handler) result = -EINVAL;
            else if (started_) result = -EBUSY;
            else if ((result = worker_error_.load()) == 0) {
                try {
                    result = InitialState(state);
                    if (!result) config_handler_ = handler;
                } catch (const std::bad_alloc&) {
                    result = -ENOMEM;
                }
            }
            __android_log_print(
                result ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO, tag,
                "setConfigUpdateHandling result=%d cameras=%zu cycle_hz=%.3f",
                result, state.cameras.size(), state.cycle_rate_hz);
        }
        callback(result == -EACCES ? meta::Result::invalid_client :
                 (result ? meta::Result::error : meta::Result::success), state);
        return {};
    }

    Return<meta::Result> startOverridingExposureSettings(
        const sp<meta::ISensorClient>&) override {
        return Unsupported("startOverridingExposureSettings");
    }
    Return<meta::Result> stopOverridingExposureSettings(
        const sp<meta::ISensorClient>&) override {
        return Unsupported("stopOverridingExposureSettings");
    }
    Return<void> setExposureGain(
        const sp<meta::ISensorClient>&,
        const meta::ExposureGainSettings&) override {
        Log("setExposureGain", -ENOTSUP);
        return {};
    }
    Return<void> setPhaseOffset(uint64_t phase) override {
        __android_log_print(
            ANDROID_LOG_INFO, tag,
            "setPhaseOffset raw=%llu color_pair_noop=1",
            static_cast<unsigned long long>(phase));
        return {};
    }
    Return<meta::Result> setCameraSyncMode(meta::CameraSyncMode) override {
        return Unsupported("setCameraSyncMode");
    }
    Return<meta::Result> setResolution(
        const meta::hidl_vec<meta::Resolution>&) override {
        return Unsupported("setResolution");
    }

private:
    class Death final : public ::android::hardware::hidl_death_recipient {
    public:
        explicit Death(ColorStreamEndpoint* owner) : owner_(owner) {}
        void serviceDied(
            uint64_t generation,
            const ::android::wp<::android::hidl::base::V1_0::IBase>&)
            override {
            const auto owner = owner_.promote();
            if (!owner) return;
            std::lock_guard lock(owner->control_);
            if (owner->client_ && owner->generation_ == generation) {
                const int result = owner->Retire(false, true);
                __android_log_print(
                    result ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO, tag,
                    "consumer died generation=%llu cleanup=%d",
                    static_cast<unsigned long long>(generation), result);
            }
        }
    private:
        ::android::wp<ColorStreamEndpoint> owner_;
    };

    bool Owns(const sp<meta::ISensorClient>& client) const {
        const auto caller = ::android::hardware::IPCThreadState::self();
        return client_ && client && ::android::hardware::interfacesEqual(client_,
                                                                         client) &&
               owner_pid_ == caller->getCallingPid() &&
               owner_uid_ == caller->getCallingUid();
    }

    int BuildConfiguration(meta::CameraStreamConfiguration& output) const {
        if (layouts_[0].width != factory_camera_calibration[4].width ||
                layouts_[0].height != factory_camera_calibration[4].height ||
                layouts_[1].width != factory_camera_calibration[5].width ||
                layouts_[1].height != factory_camera_calibration[5].height ||
                layouts_[0].width != layouts_[1].width ||
                layouts_[0].height != layouts_[1].height ||
                layouts_[0].format != 3 || layouts_[1].format != 3)
            return -EPROTO;
        meta::CameraStreamConfiguration ready{};
        ready.frame_rate_hz = config_.binding.output_rate_hz;
        ready.cameras.resize(2);
        for (size_t eye = 0; eye < ready.cameras.size(); ++eye) {
            auto& camera = ready.cameras[eye];
            const auto& layout = layouts_[eye];
            const auto& limits = limits_[eye];
            camera = {};
            camera.camera_id = config_.binding.camera_ids[eye];
            camera.stream_type = config_.binding.stream_type;
            camera.width = layout.width;
            camera.height = layout.height;
            camera.stride = layout.stride;
            camera.format = layout.format;
            camera.orientation = config_.orientation;
            camera.exposure_range = {
                limits.min_exposure_ns * 1e-9,
                limits.max_exposure_ns * 1e-9, 0};
            camera.gain_range = {
                limits.min_iso / 100.0, limits.max_total_iso / 100.0, 0};
            camera.scale = 1.0;
            camera.tail[0] = std::byte{1};
        }
        output = std::move(ready);
        return 0;
    }

    int InitialState(meta::MuxState& state) {
        meta::CameraStreamConfiguration config;
        const int result = BuildConfiguration(config);
        if (result) return result;
        state.mode_index = config_.binding.mode_index;
        state.mode_sequence_id = 0;
        // The color catalog has one slot. Its output rate is also the
        // configured cycle rate for that slot.
        state.cycle_rate_hz = config_.binding.output_rate_hz;
        state.mode.name = "default";
        state.mode.configuration = "default";
        state.mode.purposes.resize(1);
        state.mode.purposes[0].name = "passthrough";
        state.mode.purposes[0].slots.resize(1);
        state.mode.purposes[0].slots[0] = 0;
        state.cameras = std::move(config.cameras);
        return 0;
    }

    int Prepare(const sp<meta::ISensorClient>& client,
                const meta::CameraFrameDescriptor& frames,
                const meta::FmqConfig& notification) {
        if (!client) return -EINVAL;
        if (client_ || started_ || worker_.joinable()) return -EBUSY;
        if (worker_error_) return worker_error_;
        if (generation_ == std::numeric_limits<uint64_t>::max())
            return -EOVERFLOW;
        try {
            MetaFrameSetQueue check(frames, false);
            if (!check.isValid() || !check.getQuantumCount() ||
                    check.getQuantumCount() > 1024 ||
                    check.availableToRead())
                return -EINVAL;
            auto returns = std::make_unique<MetaFrameSetRecycleQueue>(
                std::max(check.getQuantumCount(),
                         static_cast<size_t>(config_.buffer_count)),
                false);
            if (!returns->isValid()) return -ENOMEM;
            meta::FmqConfig signal{};
            int result = MakeRecycleNotification(signal);
            if (result) return result;
            result = channel_->Initialize(
                frames, *returns->getDesc(), notification, signal);
            if (result) {
                Retire(false, true);
                return result;
            }
            channel_->Stop();
            recycle_queue_ = std::move(returns);
            recycle_notification_ = std::move(signal);
            const auto caller =
                ::android::hardware::IPCThreadState::self();
            owner_pid_ = caller->getCallingPid();
            owner_uid_ = caller->getCallingUid();
            client_ = client;
            sp<Death> death = new Death(this);
            const auto linked =
                client->linkToDeath(death, ++generation_);
            if (!linked.isOk() || !static_cast<bool>(linked)) {
                Retire(false, true);
                return -ENOTCONN;
            }
            death_ = death;
            prepared_owner_ = this;
            __android_log_print(
                ANDROID_LOG_INFO, tag,
                "prepared pid=%d uid=%d generation=%llu forward=%zu "
                "recycle=%zu stream=color/passthrough",
                owner_pid_, owner_uid_,
                static_cast<unsigned long long>(generation_),
                check.getQuantumCount(), recycle_queue_->getQuantumCount());
            return 0;
        } catch (const std::bad_alloc&) {
            Retire(true, true);
            return -ENOMEM;
        } catch (const std::system_error& error) {
            Retire(true, true);
            return error.code().value() > 0 ? -error.code().value() : -EIO;
        }
    }

    int StartLocked() {
        if (worker_error_) return worker_error_;
        // The v74 compositor may still own all color frames when it resumes
        // after suspend. Preserve them within the real pool capacity; the
        // queue applies backpressure until the consumer returns one.
        const size_t retained_limit = config_.buffer_count;
        int result = 0;
        for (int attempt = 1; attempt <= 4; ++attempt) {
            result = channel_->Start(retained_limit);
            if (!result) {
                result = source_->Start(config_.connection, config_.tolerance_ns);
            }
            if (!result) break;
            const bool transient =
                result == -EALREADY || result == -EBUSY || result == -EAGAIN;
            if (!transient || attempt == 4) break;
            const int stopped = source_->Stop();
            channel_->Stop();
            std::this_thread::sleep_for(std::chrono::milliseconds(20));
            __android_log_print(
                ANDROID_LOG_WARN, tag,
                "color start retry attempt=%d result=%d stop=%d retained_limit=%zu",
                attempt, result, stopped, retained_limit);
        }
        if (result) {
            const int stopped = source_->Stop();
            channel_->Stop();
            __android_log_print(
                ANDROID_LOG_ERROR, tag,
                "source start failed result=%d stop=%d", result, stopped);
            return result;
        }
        stop_requested_.store(false);
        started_ = true;
        try {
            worker_ = std::thread(&ColorStreamEndpoint::Run, this);
        } catch (const std::system_error& error) {
            started_ = false;
            source_->Stop();
            channel_->Stop();
            return error.code().value() > 0 ? -error.code().value() : -EIO;
        }
        __android_log_print(
            ANDROID_LOG_INFO, tag,
            "started color=%s rate=%u tolerance_ns=%llu buffers=%u",
            "rgb", config_.binding.output_rate_hz,
            static_cast<unsigned long long>(config_.tolerance_ns),
            config_.buffer_count);
        return 0;
    }

    int StopLocked() {
        const int worker_error = worker_error_.load();
        stop_requested_.store(true);
        if (worker_.joinable()) worker_.join();
        const int source_result = source_->Stop();
        channel_->Stop();
        started_ = false;
        // A frame-validation failure is an asynchronous worker result from
        // this run, not a failure of the original consumer's synchronous
        // Stop command. The camera and channel have been reaped above, so a
        // later prepare/start must establish and validate a fresh session.
        // A nonzero QVR stop result is logged by VrxQvrCamera; the client has
        // still been detached and released, so the HIDL stop itself is done.
        worker_error_.store(0);
        __android_log_print(
            source_result ? ANDROID_LOG_WARN : ANDROID_LOG_INFO, tag,
            "stopped raw_result=%d reported=0 outstanding=%zu packet=%llu error=%d",
            source_result, channel_->Outstanding(),
            static_cast<unsigned long long>(packet_id_),
            worker_error);
        return 0;
    }

    void Run() noexcept {
        const int gpu = bridge_->BeginThread();
        if (gpu) {
            Fail("gpu-init", gpu);
            return;
        }
        struct ThreadExit {
            MetaColorBridge* bridge;
            ~ThreadExit() { bridge->EndThread(); }
        } thread_exit{bridge_.get()};
        try {
            uint64_t frames = 0;
            unsigned release_reopens = 0;
            unsigned healthy_pairs = 0;
            int transient_count = 0;
            int last_transient = 0;
            ColorDeadline deadline;
            while (!stop_requested_.load(std::memory_order_acquire)) {
                const int drained = channel_->DrainReturned();
                if (drained < 0) {
                    Fail("return", drained);
                    return;
                }
                const int status = bridge_->ReadAndPublish(
                    *source_, *channel_, packet_id_);
                const bool stalled = deadline.Expired(status,
                    status == -EAGAIN && channel_->Outstanding() >= config_.buffer_count,
                    std::chrono::duration_cast<std::chrono::milliseconds>(
                        std::chrono::steady_clock::now().time_since_epoch()).count());
                if (!status) {
                    transient_count = 0;
                    // Replenish only after a second of actual publications.
                    // EAGAIN polls and a successful Start are not frames.
                    if (release_reopens && ++healthy_pairs >= config_.binding.output_rate_hz) {
                        healthy_pairs = 0;
                        release_reopens = 0;
                    }
                    if (!frames || frames % 450 == 0) {
                        __android_log_print(
                            ANDROID_LOG_INFO, tag,
                            "published count=%llu packet=%llu outstanding=%zu",
                            static_cast<unsigned long long>(frames + 1),
                            static_cast<unsigned long long>(packet_id_),
                            channel_->Outstanding());
                    }
                    ++frames;
                    continue;
                }
                if (source_->ReleaseFailed() || stalled) {
                    // A failed release has detached already. For a stalled
                    // reader Stop below detaches it. Discard the failed frame,
                    // retire cached EGL images and rebind calibration/clock.
                    // Keep the same output pool, outstanding leases and FMQ IDs.
                    if (stop_requested_.load()) return;
                    if (release_reopens >= 2 || channel_->Fault()) {
                        Fail(stalled ? "no-progress" : "release", status);
                        return;
                    }
                    healthy_pairs = 0;
                    ++release_reopens;
                    source_->Stop();
                    bridge_->EndThread();
                    if (stop_requested_.load()) return;
                    int restart = bridge_->BeginThread();
                    if (!restart && !stop_requested_.load())
                        restart = source_->Start(config_.connection, config_.tolerance_ns);
                    __android_log_print(restart ? ANDROID_LOG_ERROR : ANDROID_LOG_WARN, tag,
                        "color %s fault=%d reopen=%u result=%d", stalled ? "no-progress" : "release",
                        status, release_reopens, restart);
                    if (restart) { Fail("reopen", restart); return; }
                    transient_count = 0;
                    continue;
                }
                if (Transient(status)) {
                    ++transient_count;
                    last_transient = status;
                    if (transient_count <= 5 ||
                            transient_count % 500 == 0) {
                        __android_log_print(
                            ANDROID_LOG_INFO, tag,
                            "waiting result=%d count=%d packets=%llu "
                            "outstanding=%zu",
                            status, transient_count,
                            static_cast<unsigned long long>(frame_count_),
                            channel_->Outstanding());
                    }
                    ++frame_count_;
                    std::this_thread::sleep_for(
                        std::chrono::milliseconds(2));
                    continue;
                }
                __android_log_print(
                    ANDROID_LOG_ERROR, tag,
                    "publish failed result=%d transient=%d last_transient=%d "
                    "packets=%llu outstanding=%zu",
                    status, transient_count, last_transient,
                    static_cast<unsigned long long>(frame_count_),
                    channel_->Outstanding());
                Fail("publish", status);
                return;
            }
        } catch (...) {
            Fail("exception", -EFAULT);
        }
    }

    void Fail(const char* stage, int error) noexcept {
        int expected = 0;
        if (worker_error_.compare_exchange_strong(expected, error)) {
            __android_log_print(
                ANDROID_LOG_ERROR, tag,
                "fault stage=%s result=%d outstanding=%zu",
                stage, error, channel_->Outstanding());
        }
        // This runs after ReadAndPublish returned, so no camera read is in
        // flight and no SDK buffer is still borrowed by this worker.
        source_->Stop();
        channel_->Stop();
    }

    int Retire(bool unlink, bool renew) {
        const int stopped = started_ ? StopLocked() : source_->Stop();
        channel_->Stop();
        const int released = channel_->PeerDisconnected();
        const int worker_error = worker_error_.load();
        if (unlink && client_ && death_) {
            const auto status = client_->unlinkToDeath(death_);
            if (!status.isOk())
                __android_log_write(ANDROID_LOG_WARN, tag,
                                    "unlinkToDeath failed");
        }
        config_handler_.clear();
        client_.clear();
        death_.clear();
        recycle_queue_.reset();
        recycle_notification_ = {};
        owner_pid_ = -1;
        owner_uid_ = static_cast<uid_t>(-1);
        started_ = false;
        if (renew && worker_error) {
            __android_log_print(
                ANDROID_LOG_WARN, tag,
                "retire preserves worker error=%d", worker_error);
        }
        const int result =
            stopped ? stopped : (released ? released : worker_error);
        __android_log_print(
            result ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO, tag,
            "retire stop=%d release=%d worker=%d outstanding=%zu packet=%llu",
            stopped, released, worker_error, channel_->Outstanding(),
            static_cast<unsigned long long>(packet_id_));
        prepared_owner_.clear();
        return result;
    }

    static void Log(const char* method, int result) {
        const auto caller = ::android::hardware::IPCThreadState::self();
        __android_log_print(
            result ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO, tag,
            "%s pid=%d uid=%d result=%d", method, caller->getCallingPid(),
            caller->getCallingUid(), result);
    }

    static Return<meta::Result> Unsupported(const char* method) {
        Log(method, -ENOTSUP);
        return meta::Result::error;
    }

    MetaColorEndpointConfig config_;
    std::shared_ptr<MetaCameraQueue> channel_;
    std::unique_ptr<VrxColorSource> source_;
    std::unique_ptr<MetaColorBridge> bridge_;
    const std::array<NativeCameraLimits, 2> limits_;
    const std::array<MetaCameraImageLayout, 2> layouts_;
    std::unique_ptr<MetaFrameSetRecycleQueue> recycle_queue_;
    meta::FmqConfig recycle_notification_{};
    std::mutex control_;
    sp<meta::ISensorClient> client_;
    sp<meta::IFrameConfigCallback> config_handler_;
    sp<Death> death_;
    sp<ColorStreamEndpoint> prepared_owner_;
    std::thread worker_;
    std::atomic<bool> stop_requested_{true};
    std::atomic<int> worker_error_{0};
    uint64_t frame_count_ = 0;
    uint64_t packet_id_ = 0;
    pid_t owner_pid_ = -1;
    uid_t owner_uid_ = static_cast<uid_t>(-1);
    uint64_t generation_ = 0;
    bool started_ = false;
};
}  // namespace

int CreateMetaColorEndpoint(const MetaColorEndpointConfig& config,
                            ::android::sp<meta::ICameraStream>& output) {
    if (config.binding.camera_ids != std::array<uint32_t, 2>{4, 5} ||
            config.binding.mode_index == 0xff ||
            config.binding.slot_index == 0xff ||
            !config.binding.output_rate_hz ||
            90 % config.binding.output_rate_hz ||
            !config.tolerance_ns ||
            config.tolerance_ns >= 1'000'000'000 / 90 / 2 ||
            config.buffer_count < 3 || config.orientation < 1 ||
            config.orientation > 8 ||
            config.connection.kind != QvrCameraClientKind::system_sdk)
        return -EINVAL;
    try {
        NativeCameraLimits raw_limits[2]{};
        int result = ReadVrxColorCameraLimits(raw_limits);
        if (result) return result;
        const std::array<NativeCameraLimits, 2> limits{
            raw_limits[0], raw_limits[1]};
        auto channel = std::make_shared<MetaCameraQueue>();
        std::unique_ptr<MetaColorBridge> bridge;
        result = MetaColorBridge::Create(
            config.binding, config.buffer_count, bridge);
        if (result) return result;
        std::array<MetaCameraImageLayout, 2> layouts{};
        result = bridge->ImageLayouts(layouts);
        if (result) return result;
        for (const auto& layout : layouts) {
            if (layout.format != 3 || layout.width != 2460 ||
                    layout.height != 2460 || layout.stride < layout.width)
                return -ENOTSUP;
        }
        if (layouts[0] != layouts[1]) return -EPROTO;
        auto source = std::make_unique<VrxColorSource>();
        output = new ColorStreamEndpoint(
            config, std::move(channel), std::move(source),
            std::move(bridge), limits, layouts);
        return 0;
    } catch (const std::bad_alloc&) {
        return -ENOMEM;
    }
}
}  // namespace vrx
