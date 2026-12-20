#include "vrx_meta_imu.h"
#include "vrx_meta_fmq_signal.h"
#include "vrx_imu_startup_rate.h"

#include <android/log.h>
#include <fmq/MessageQueue.h>
#include <hwbinder/IPCThreadState.h>
#include <sys/system_properties.h>

#include <algorithm>
#include <atomic>
#include <cerrno>
#include <chrono>
#include <condition_variable>
#include <list>
#include <mutex>
#include <optional>
#include <system_error>
#include <thread>

namespace vrx {
namespace {
using ::android::hardware::Return;
using ::android::hardware::interfacesEqual;
using ::android::hardware::hidl_death_recipient;
using ::android::sp;
using Queue = ::android::hardware::MessageQueue<meta::ImuData,
    ::android::hardware::kSynchronizedReadWrite>;
constexpr char tag[] = "VrxMetaImu";

struct MountState {
    uint32_t serial = 0;
    bool unmounted = false;
    bool mounted = false;  // Unknown is not evidence of a new mounted epoch.
    static void Read(void* context, const char*, const char* value, uint32_t serial) {
        auto& state = *static_cast<MountState*>(context);
        state.serial = serial;
        state.unmounted = value[0] == '0' && value[1] == '\0';
        state.mounted = value[0] == '1' && value[1] == '\0';
    }
    static MountState Snapshot(const prop_info* property) {
        MountState state;
        if (property) __system_property_read_callback(property, Read, &state);
        return state;
    }
};

class ImuProvider final : public meta::IImu {
public:
    explicit ImuProvider(std::unique_ptr<MetaImuCodec> codec) : codec_(std::move(codec)) {}
    ~ImuProvider() override {
        StopWorker();
        for (const auto& stream : streams_) Unlink(stream);
    }

    Return<void> getProperties(PropertiesCallback callback) override {
        meta::MotionSensorProperties properties{};
        int result;
        {
            const std::lock_guard guard(stream_mutex_);
            result = codec_->Properties(properties);
        }
        callback(result == 0 ? meta::Result::success : meta::Result::error, properties);
        return {};
    }

    Return<meta::Result> prepareStream(const meta::ImuDescriptor& descriptor,
            const sp<meta::ISensorClient>& client, const meta::FmqConfig& config) override {
        const std::lock_guard control(control_);
        if (!client) return meta::Result::invalid_client;
        const std::lock_guard streams(stream_mutex_);
        if (std::any_of(streams_.begin(), streams_.end(), [&](const Stream& stream) {
                return interfacesEqual(stream.client, client);
            })) return meta::Result::invalid_client;
        // Each process supplies its own synchronized queue; preserve its read
        // pointer. The one physical IMU writer can serve independent consumers.
        auto queue = std::make_unique<Queue>(descriptor, false);
        if (!queue->isValid() || queue->getQuantumCount() == 0) return meta::Result::error;
        auto signal = std::make_unique<MetaFmqSignal>();
        if (signal->Initialize(config) != 0) return meta::Result::error;
        const auto caller = ::android::hardware::IPCThreadState::self();
        const uint64_t generation = ++generation_;
        sp<Death> death = new Death(this);
        streams_.push_back({client, death, std::move(queue), std::move(signal),
                            generation, caller->getCallingPid(), caller->getCallingUid()});
        const auto linked = client->linkToDeath(death, generation);
        if (!linked.isOk() || !static_cast<bool>(linked)) {
            streams_.pop_back();
            return meta::Result::error;
        }
        __android_log_print(ANDROID_LOG_INFO, tag, "prepare pid=%d uid=%u capacity=%zu",
            streams_.back().pid, streams_.back().uid, streams_.back().queue->getQuantumCount());
        return meta::Result::success;
    }

    Return<meta::Result> configureStream(const meta::MotionStreamProperties& properties) override {
        const std::lock_guard control(control_);
        const std::lock_guard streams(stream_mutex_);
        const auto caller = ::android::hardware::IPCThreadState::self();
        // The original transaction has no client object. Configure the first
        // registered stream of the calling process, as v74 does.
        const auto stream = std::find_if(streams_.begin(), streams_.end(), [&](const Stream& item) {
            return item.pid == caller->getCallingPid() && item.uid == caller->getCallingUid();
        });
        if (stream == streams_.end()) return meta::Result::invalid_client;
        auto requested = stream->properties;
        if (properties.field0_millihz) requested.field0_millihz = properties.field0_millihz;
        if (properties.field1_millihz) requested.field1_millihz = properties.field1_millihz;
        int32_t period = 0;
        const int result = codec_->Configure(requested, period);
        __android_log_print(ANDROID_LOG_INFO, tag,
            "configure pid=%d request_mHz=%u,%u period_us=%d result=%d", stream->pid,
            requested.field0_millihz, requested.field1_millihz, period, result);
        if (result || period <= 0) return meta::Result::error;
        if (stream->active && period != source_period_us_) return meta::Result::error;
        stream->properties = requested;
        stream->period_us = period;
        return meta::Result::success;
    }

    Return<meta::Result> streamControl(const sp<meta::ISensorClient>& client,
                                      meta::StreamCommand command) override {
        const std::lock_guard control(control_);
        if (!client) return meta::Result::invalid_client;
        std::unique_lock streams(stream_mutex_);
        const auto caller = ::android::hardware::IPCThreadState::self();
        const auto stream = std::find_if(streams_.begin(), streams_.end(), [&](const Stream& item) {
            return item.pid == caller->getCallingPid() && item.uid == caller->getCallingUid() &&
                interfacesEqual(item.client, client);
        });
        if (stream == streams_.end()) return meta::Result::invalid_client;
        switch (command) {
        case meta::StreamCommand::start: {
            if (stream->active) return meta::Result::error;
            if (stream->period_us <= 0 &&
                    (codec_->Configure(stream->properties, stream->period_us) != 0 ||
                     stream->period_us <= 0)) {
                stream->period_us = 0;
                return meta::Result::error;
            }
            const int32_t period = stream->period_us;
            if (worker_.joinable()) {
                if (rate_paused_ && !source_error_ && source_period_us_ == period) {
                    ready_cv_.wait_for(streams, std::chrono::milliseconds(1200),
                        [this] { return !rate_paused_ || source_error_ != 0; });
                }
                if (source_error_ || rate_paused_ || source_period_us_ != period) {
                    __android_log_print(ANDROID_LOG_ERROR, tag,
                        "cannot join IMU source pid=%d requested_us=%d running_us=%d result=%d",
                        stream->pid, period, source_period_us_,
                        source_error_ ? source_error_ : (rate_paused_ ? -EAGAIN : -ENOTSUP));
                    return meta::Result::error;
                }
                stream->active = true;
                stream->error = 0;
                stream->overflow = 0;
                __android_log_print(ANDROID_LOG_INFO, tag, "start shared pid=%d period_us=%d",
                    stream->pid, period);
                return meta::Result::success;
            }
            stop_ = false;
            ready_ = false;
            source_error_ = -EINPROGRESS;
            source_period_us_ = period;
            codec_->Reset();
            continuity_ = {};
            stream->active = true;
            stream->error = 0;
            stream->overflow = 0;
            try {
                worker_ = std::thread([this, period] { Acquire(period); });
            } catch (const std::system_error&) {
                stream->active = false;
                source_period_us_ = 0;
                source_error_ = -EAGAIN;
                stop_ = true;
                return meta::Result::error;
            }
            ready_cv_.wait(streams, [this] { return ready_; });
            __android_log_print(source_error_ ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO, tag,
                "start pid=%d period_us=%d result=%d", stream->pid, period, source_error_);
            if (source_error_ != 0) {
                stream->active = false;
                streams.unlock();
                StopWorker();
                return meta::Result::error;
            }
            return meta::Result::success;
        }
        case meta::StreamCommand::stop: {
            stream->Report("stop");
            const int result = stream->error ? stream->error : source_error_;
            stream->active = false;
            stream->error = 0;
            const bool idle = !HasActiveStream();
            streams.unlock();
            const int stopped = idle ? StopWorker() : 0;
            return result || stopped ? meta::Result::error : meta::Result::success;
        }
        case meta::StreamCommand::release: {
            if (stream->active) return meta::Result::invalid_client;
            stream->Report("release");
            auto released = std::move(*stream);
            streams_.erase(stream);
            streams.unlock();
            Unlink(released);
            return meta::Result::success;
        }
        default:
            return meta::Result::error;
        }
    }

private:
    class Death final : public hidl_death_recipient {
    public:
        explicit Death(ImuProvider* owner) : owner_(owner) {}
        void serviceDied(uint64_t generation,
                const ::android::wp<::android::hidl::base::V1_0::IBase>&) override {
            const auto owner = owner_.promote();
            if (owner) owner->RemoveDeadStream(generation);
        }
    private:
        ::android::wp<ImuProvider> owner_;
    };

    struct Stream {
        sp<meta::ISensorClient> client;
        sp<Death> death;
        std::unique_ptr<Queue> queue;
        std::unique_ptr<MetaFmqSignal> signal;
        uint64_t generation;
        pid_t pid;
        uid_t uid;
        meta::MotionStreamProperties properties{};
        int32_t period_us = 0;
        int error = 0;
        uint64_t overflow = 0;
        bool active = false;
        uint64_t published = 0;

        void Report(const char* action) const {
            // Queue depth is a snapshot. It cannot establish downstream pose validity.
            __android_log_print(ANDROID_LOG_INFO, tag,
                "%s pid=%d uid=%u published=%llu pending=%zu error=%d", action, pid, uid,
                static_cast<unsigned long long>(published), queue->availableToRead(), error);
        }
    };

    bool HasActiveStream() const {
        return std::any_of(streams_.begin(), streams_.end(), [](const Stream& stream) {
            return stream.active;
        });
    }

    void RemoveDeadStream(uint64_t generation) {
        const std::lock_guard control(control_);
        std::unique_lock streams(stream_mutex_);
        const auto stream = std::find_if(streams_.begin(), streams_.end(), [&](const Stream& item) {
            return item.generation == generation;
        });
        if (stream == streams_.end()) return;
        stream->Report("client death");
        streams_.erase(stream);
        const bool idle = !HasActiveStream();
        streams.unlock();
        if (idle) StopWorker();
    }

    static int OnSample(void* context, const AndroidImuSample& sample) noexcept {
        auto& self = *static_cast<ImuProvider*>(context);
        const std::lock_guard streams(self.stream_mutex_);
        if (self.stop_) return -ECANCELED;
        if (!self.HasActiveStream()) return 0;
        const int continuity = self.continuity_.Observe(sample.sensor == ImuSensor::gyro,
            sample.capture_monotonic_ns, sample.arrival_monotonic_ns);
        if (continuity) return continuity;
        auto& timing = self.continuity_.timing;
        // One accel can complete several earlier gyros. Publish all of them
        // under the current stream lock, before reset or the next event.
        const int result = self.codec_->Submit(sample,
            [&](const MetaHostImuMeasurement& measurement) noexcept {
                timing.Pair(measurement.capture_monotonic_ns, measurement.arrival_monotonic_ns);
                return self.Publish(measurement);
            });
        if (timing.gyros == 4096) {
            __android_log_print(ANDROID_LOG_INFO, tag,
                "timing gyros=%u gaps=%u late=%u pairs=%u late_pairs=%u max_pair_ns=%llu",
                timing.gyros, timing.gaps, timing.late, timing.pairs, timing.late_pairs,
                static_cast<unsigned long long>(timing.max_pair_ns));
            timing = {};
        }
        return result;
    }

    int Publish(const MetaHostImuMeasurement& measurement) noexcept {
        meta::ImuData record;
        const int encoded = VrxEncodeMetaHostImuPacket(&measurement, &record.bytes);
        if (encoded) return encoded;
        for (auto& stream : streams_) {
            if (!stream.active || stream.error) continue;
            // v74 continues on queue pressure. One slow consumer must not
            // overwrite unread records or interrupt another consumer's data.
            if (stream.queue->availableToWrite() == 0) {
                if (stream.overflow++ == 0) __android_log_print(ANDROID_LOG_WARN, tag,
                    "IMU queue full pid=%d", stream.pid);
                continue;
            }
            if (!stream.queue->write(&record, 1)) {
                stream.error = -EIO;
                __android_log_print(ANDROID_LOG_ERROR, tag, "IMU queue write failed pid=%d", stream.pid);
                continue;
            }
            if (stream.overflow) {
                __android_log_print(ANDROID_LOG_WARN, tag,
                    "IMU queue resumed pid=%d dropped=%llu", stream.pid,
                    static_cast<unsigned long long>(stream.overflow));
                stream.overflow = 0;
            }
            stream.error = stream.signal->Wake();
            ++stream.published;
            if (stream.published == 1 || stream.published % 4096 == 0)
                stream.Report("FMQ");
            if (stream.error) __android_log_print(ANDROID_LOG_ERROR, tag,
                "IMU notification failed pid=%d result=%d", stream.pid, stream.error);
        }
        return 0;
    }

    int ResumeDirect(AndroidDirectImuSource& source, int32_t period_us, int reason) {
        // A confirmed stale epoch cannot accept shared starts during close.
        // Do not poll mount on healthy streams or change other recovery modes.
        const bool stale = reason == -ESTALE;
        if (stale) {
            const std::lock_guard streams(stream_mutex_);
            rate_paused_ = true;
        }
        const int closed = source.Stop();
        if (closed) {
            if (stale) __android_log_print(ANDROID_LOG_ERROR, tag,
                "IMU capture discontinuity: %d close failed: %d", reason, closed);
            return closed;
        }
        {
            const std::lock_guard streams(stream_mutex_);
            rate_paused_ = true;
            codec_->Reset();
            continuity_ = {};
        }
        __android_log_print(ANDROID_LOG_WARN, tag,
            "IMU acquisition paused after capture discontinuity: %d", reason);
        auto delay = std::chrono::milliseconds(100);
        // This is only a recovery gate after a real stream discontinuity.
        // Never stop a healthy channel or override SensorService privacy.
        const auto* mounted = __system_property_find("sys.hmt.mounted");
        bool parked = false;
        while (!stop_) {
            const auto state = MountState::Snapshot(mounted);
            if (state.unmounted || (stale && !state.mounted)) {
                if (!parked) __android_log_write(ANDROID_LOG_INFO, tag,
                    "IMU recovery waiting for mount with direct channels closed");
                parked = true;
                if (!mounted) {
                    // A missing property can appear later. Do not spin on
                    // unrelated global property changes or treat it as 1.
                    std::unique_lock retry(retry_mutex_);
                    if (retry_cv_.wait_for(retry, std::chrono::milliseconds(100),
                                           [this] { return stop_.load(); }))
                        return -ECANCELED;
                    mounted = __system_property_find("sys.hmt.mounted");
                    continue;
                }
                // A per-property wait wakes on a new serial, including a change
                // between read and wait. Bound teardown latency for StopWorker.
                constexpr timespec timeout{0, 100000000};
                uint32_t observed = 0;
                __system_property_wait(mounted, state.serial, &observed, &timeout);
                continue;
            }
            if (parked) {
                parked = false;
                delay = std::chrono::milliseconds(50);
            } else {
                std::unique_lock retry(retry_mutex_);
                if (retry_cv_.wait_for(retry, delay, [this] { return stop_.load(); }))
                    return -ECANCELED;
            }
            if (stop_) return -ECANCELED;
            const int ready = codec_->CheckReady();
            if (ready && ready != -EAGAIN) return ready;
            if (!ready) {
                // Start rechecks both real sensor rates and rejects pre-open samples.
                // The retry delay, SSC check and native rate window can all
                // outlast a mount edge. Commit one verified epoch under lock.
                MountState before;
                if (stale) {
                    before = MountState::Snapshot(mounted);
                    if (!before.mounted) continue;
                    if (stop_) return -ECANCELED;
                }
                const int status = source.Start(period_us);
                if (!status) {
                    std::unique_lock streams(stream_mutex_);
                    if (stale) {
                        const auto after = MountState::Snapshot(mounted);
                        if (stop_) return -ECANCELED;  // Acquire closes on exit.
                        if (!after.mounted || before.serial != after.serial) {
                            streams.unlock();
                            const int rejected = source.Stop();
                            if (rejected) return rejected;
                            __android_log_write(ANDROID_LOG_WARN, tag,
                                "IMU recovery mount changed during native rate check; channels closed");
                            continue;
                        }
                    }
                    rate_paused_ = false;
                    ready_cv_.notify_all();
                    __android_log_write(ANDROID_LOG_INFO, tag,
                        "IMU resumed with verified native rates and fresh sample epoch");
                    return 0;
                }
                if (!ImuContinuity::Recoverable(status)) return status;
            }
            delay = std::min(delay * 2, std::chrono::milliseconds(1000));
        }
        return -ECANCELED;
    }

    void Acquire(int32_t period_us) {
        AndroidDirectImuSource source;
        // The temperature reader obtains the first physical sample through an
        // asynchronous Binder worker. Do not acknowledge start before this
        // required dependency is usable, or a missing service stops the
        // acquisition just after streamControl has reported success.
        int result = 0;
        // SSC registers only after the first hardware observation. V181 needed
        // two seconds on the wired headset. Retry transient discovery and dead
        // Binder handles only; permission and data errors must fail immediately.
        const auto temperature_deadline = std::chrono::steady_clock::now() + std::chrono::seconds(3);
        do {
            result = codec_->CheckReady();
            if (stop_ || (result != -EAGAIN && result != -ENOTCONN && result != -EPIPE)) break;
            std::this_thread::sleep_for(std::chrono::milliseconds(10));
        } while (std::chrono::steady_clock::now() < temperature_deadline);
        if (result == -EAGAIN) result = -ETIMEDOUT;
        if (stop_) result = -ECANCELED;
        if (!result) {
            const auto begin = std::chrono::steady_clock::now();
            for (unsigned attempt = 1; ; ++attempt) {
                result = source.Start(period_us);
                const auto elapsed = std::chrono::duration_cast<std::chrono::milliseconds>(
                    std::chrono::steady_clock::now() - begin).count();
                if (!ImuContinuity::RetryStartup(result, attempt, elapsed)) break;
                __android_log_print(ANDROID_LOG_WARN, tag,
                    "IMU startup retry attempt=%u result=%d", attempt, result);
                std::unique_lock retry(retry_mutex_);
                if (retry_cv_.wait_for(retry, std::chrono::milliseconds(50),
                                       [this] { return stop_.load(); })) {
                    result = -ECANCELED;
                    break;
                }
            }
        }
        {
            const std::lock_guard streams(stream_mutex_);
            source_error_ = result;
            ready_ = true;
        }
        ready_cv_.notify_one();
        std::optional<std::chrono::steady_clock::time_point> last_reopen;
        const auto monotonic = [] {
            return static_cast<uint64_t>(std::chrono::duration_cast<std::chrono::nanoseconds>(
                std::chrono::steady_clock::now().time_since_epoch()).count());
        };
        uint64_t started = 0;
        bool recovered_silence = false;
        const auto* mount = __system_property_find("sys.hmt.mounted");
        while (result == 0 && !stop_) {
            int read = source.ReadAvailable(OnSample, this, 20);
            if (read >= 0) {
                const auto now = monotonic();
                if (!started) started = now;
                const auto quiet = continuity_.QuietChannels(started, now);
                if (!quiet) {
                    if (now - started >= 1'000'000'000ULL && continuity_.timing.pairs)
                        recovered_silence = false;
                    continue;
                }
                if (!mount) mount = __system_property_find("sys.hmt.mounted");
                bool active;
                {
                    const std::lock_guard streams(stream_mutex_);
                    active = HasActiveStream();
                }
                if (stop_ || !active || !MountState::Snapshot(mount).mounted) {
                    started = 0;
                    continue;
                }
                __android_log_print(ANDROID_LOG_WARN, tag,
                    "IMU no progress mask=%u pairs=%u retry=%d", quiet,
                    continuity_.timing.pairs, !recovered_silence);
                if (recovered_silence) { result = -ETIMEDOUT; break; }
                recovered_silence = true;
                // Use the existing mount-aware reopen and discard stale epochs.
                read = -ESTALE;
            }
            started = 0;
            result = read;
            if (ImuContinuity::Recoverable(read)) {
                result = ResumeDirect(source, period_us, read);
                continue;
            }
            if ((result == -EPIPE || result == -ENOTCONN) && !stop_) {
                // A genuine temperature Binder outage must not be disguised
                // as valid data. Preserve the failure for control calls,
                // release the direct channels and wait for a real reading.
                const int outage = result;
                const int closed = source.Stop();
                if (closed) { result = closed; break; }
                {
                    const std::lock_guard streams(stream_mutex_);
                    source_error_ = outage;
                    codec_->Reset();
                    continuity_ = {};
                }
                __android_log_print(ANDROID_LOG_ERROR, tag,
                    "IMU temperature service unavailable: %d; acquisition paused", outage);
                auto delay = std::chrono::milliseconds(250);
                while (!stop_) {
                    {
                        std::unique_lock retry(retry_mutex_);
                        retry_cv_.wait_for(retry, delay, [this] { return stop_.load(); });
                    }
                    if (stop_) break;
                    const int ready = codec_->CheckReady();
                    if (ready == -EAGAIN || ready == -EPIPE || ready == -ENOTCONN) {
                        delay = std::min(delay * 2, std::chrono::milliseconds(4000));
                        continue;
                    }
                    if (ready) { result = ready; break; }
                    result = source.Start(period_us);
                    if (result) break;
                    {
                        const std::lock_guard streams(stream_mutex_);
                        source_error_ = 0;
                    }
                    __android_log_write(ANDROID_LOG_INFO, tag,
                        "IMU temperature service recovered; acquisition reopened");
                    break;
                }
                continue;
            }
            if (result != -EOVERFLOW || stop_) break;

            // Recover a lapped hardware ring as a new capture epoch. If it
            // laps again immediately, surface the error rather than cycling
            // the hardware continuously while the consumer is still active.
            const auto now = std::chrono::steady_clock::now();
            if (last_reopen && now - *last_reopen < std::chrono::seconds(1)) break;
            last_reopen = now;
            result = source.Stop();
            if (result || stop_) break;
            {
                const std::lock_guard streams(stream_mutex_);
                codec_->Reset();
                continuity_ = {};
            }
            __android_log_write(ANDROID_LOG_WARN, tag,
                "IMU direct ring overrun; reopening both hardware channels");
            result = source.Start(period_us);
            if (ImuContinuity::Recoverable(result))
                result = ResumeDirect(source, period_us, result);
        }
        const int stopped = source.Stop();
        if (result == -ECANCELED && stop_) result = 0;
        if (!result) result = stopped;
        {
            const std::lock_guard streams(stream_mutex_);
            source_error_ = result;
        }
        ready_cv_.notify_all();
        if (result) __android_log_print(ANDROID_LOG_ERROR, tag, "IMU stream stopped: %d", result);
    }

    // Called under control_, without stream_mutex_. The worker acquires the
    // latter while publishing and owns both hardware buffers until exit.
    int StopWorker() {
        {
            const std::lock_guard retry(retry_mutex_);
            stop_ = true;
        }
        retry_cv_.notify_all();
        if (worker_.joinable()) worker_.join();
        const std::lock_guard streams(stream_mutex_);
        codec_->Reset();
        const int result = source_error_;
        source_period_us_ = 0;
        source_error_ = 0;
        rate_paused_ = false;
        return result;
    }

    static void Unlink(const Stream& stream) {
        const auto result = stream.client->unlinkToDeath(stream.death);
        if (!result.isOk() || !static_cast<bool>(result))
            __android_log_write(ANDROID_LOG_WARN, tag, "unlinkToDeath failed");
    }

    std::unique_ptr<MetaImuCodec> codec_;
    std::mutex control_;
    std::mutex stream_mutex_;
    std::list<Stream> streams_;
    std::condition_variable ready_cv_;
    std::mutex retry_mutex_;
    std::condition_variable retry_cv_;
    bool ready_ = false;
    bool rate_paused_ = false;
    ImuContinuity continuity_{};
    std::atomic<bool> stop_{true};
    int source_error_ = 0;
    int32_t source_period_us_ = 0;
    std::thread worker_;
    uint64_t generation_ = 0;
};
} // namespace

sp<meta::IImu> CreateMetaImuProvider(std::unique_ptr<MetaImuCodec> codec) {
    if (!codec) return nullptr;
    return new ImuProvider(std::move(codec));
}

sp<meta::IImu> CreateVrxMetaImuProvider(VrxMetaImuBinding binding) {
    if (!binding.read_temperature_c) BindVrxSscImuTemperature(binding);
    return CreateMetaImuProvider(CreateVrxMetaImuCodec(std::move(binding)));
}
} // namespace vrx
