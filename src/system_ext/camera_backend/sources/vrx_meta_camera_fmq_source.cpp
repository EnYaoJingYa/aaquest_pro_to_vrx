#include "vrx_meta_camera_fmq_source.h"
#include "vrx_camera_slots.h"

#include <android/log.h>
#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <sys/system_properties.h>
#include <limits>
#include <new>

namespace vrx {
namespace {
constexpr char tag[] = "VrxMetaCameraSource";
// The tracking and MR endpoints have separate control_ locks but share
// S1154 devices. Order: owner control_, group transition, capture lifecycle.
// Frame callbacks and lease returns never take this lock.
std::mutex tracking_transition;
constexpr unsigned stable_publications = 90;
uint64_t IotClockMs() {
    return std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now().time_since_epoch()).count();
}

// S1154 OV7251 pairs synchronize integration centers, not SOFs. Keep
// measured per-lens offsets. v74 InsideOutHealthMonitor (0x12f9844)
// flags deltas >= 100 us; never substitute one lens timestamp for another.
constexpr bool ExposureCenter(uint64_t& start, uint64_t duration, uint64_t arrival) {
    if (!start || !duration || start > arrival || duration / 2 > arrival - start) return false;
    start += duration / 2;
    return true;
}

constexpr bool TrackingSpreadValid(uint64_t earliest, uint64_t latest) {
    return earliest && earliest <= latest && latest - earliest < 100'000;
}

bool IsTransientStartError(int error) noexcept {
    return error == -EALREADY || error == -EBUSY || error == -EAGAIN;
}
}

int MetaCameraFmqSource::Create(MetaCameraFmqSourceConfig config,
        std::shared_ptr<MetaCameraQueue> channel, std::shared_ptr<MetaCameraFmqSource>& output) {
    if (!channel || !config.map_frame || config.streams.empty() || config.streams.size() > 2 ||
            (config.streams.size() == 2 && !config.max_start_delta_ns)) return -EINVAL;
    std::array<uint32_t, 4> ids{};
    size_t id_count = 0;
    for (const auto& binding : config.streams) {
        if (binding.native_stream.empty() || binding.native_stream.find('\0') != std::string::npos)
            return -EINVAL;
        if (binding.timestamp_source == QvrCameraTimestampSource::unknown) {
            __android_log_print(ANDROID_LOG_ERROR, tag, "missing timestamp source native=%s",
                binding.native_stream.c_str());
            return -ENODATA;
        }
        if (binding.global_shutter && (!std::isfinite(binding.global_shutter->unity_gain_iso) ||
                binding.global_shutter->unity_gain_iso <= 0)) return -EINVAL;
        for (uint32_t id : binding.ers_camera_ids) {
            const auto end = ids.begin() + id_count;
            if (std::find(ids.begin(), end, id) != end) return -EINVAL;
            ids[id_count++] = id;
        }
    }
    if (config.streams.size() == 2 &&
            config.streams[0].native_stream == config.streams[1].native_stream) return -EINVAL;
    try {
        auto source = std::shared_ptr<MetaCameraFmqSource>(new MetaCameraFmqSource);
        source->config_ = std::move(config);
        source->channel_ = std::move(channel);
        const auto& cfg = source->config_;
        if (cfg.align_exposure_midpoints &&
                (cfg.streams.size() != 2 || !std::all_of(cfg.streams.begin(), cfg.streams.end(),
                    [](const auto& stream) { return stream.timestamp_source == QvrCameraTimestampSource::boottime; })))
            return -EINVAL;
        for (size_t i = 0; i < cfg.streams.size(); ++i) {
            std::unique_ptr<MetaStereoFramePool> pool;
            const int result = MetaStereoFramePool::Create(cfg.width, cfg.height,
                cfg.format, cfg.buffer_count, pool);
            if (result) return result;
            std::array<MetaCameraImageLayout, 2> layouts{};
            const int status = pool->ImageLayouts(layouts);
            if (status) return status;
            std::copy(layouts.begin(), layouts.end(), source->layouts_.begin() + 2 * i);
            auto& slot = source->slots_[i];
            slot.source = source.get();
            slot.index = i;
            // Leave one capture buffer available for the next frame on a
            // stream whose other stereo pair has not arrived yet.
            slot.pending.reserve(cfg.buffer_count - 1);
            slot.capture = std::make_unique<MetaStereoCapture>(std::move(pool), cfg.connection);
        }
        output = std::move(source);
        return 0;
    } catch (const std::bad_alloc&) { return -ENOMEM; }
}

MetaCameraFmqSource::~MetaCameraFmqSource() { if (channel_) Stop(); }

bool MetaCameraFmqSource::IsCaptureThread() const noexcept {
    return std::any_of(slots_.begin(), slots_.end(), [](const auto& slot) {
        return slot.capture && slot.capture->IsCaptureThread();
    });
}

int MetaCameraFmqSource::Start() {
    if (IsCaptureThread()) return -EDEADLK;
    std::lock_guard lock(control_);
    std::lock_guard transition(tracking_transition);
    if (!accepting_) capture_reopens_ = 0;
    return StartLocked();
}

int MetaCameraFmqSource::StartLocked() {
    if (disconnected_) return -ENOTCONN;
    if (error_) return error_;
    if (accepting_) return -EALREADY;
    committed_since_start_ = 0;
    returned_since_start_ = 0;
    progress_ = {};
    drops_ = {};
    iot_start_failed_ = false;
    if (fault_since_ms_) SignalIotStall(0);
    // A v74 consumer can enter suspend while still holding any number of its
    // published frames up to the pool/recycle capacity. Keep every lease and
    // its generation intact across the native camera stop/start. The same
    // queue and pools survive Stop and no new owner may join.
    const size_t retained_limit = config_.buffer_count;
    __android_log_print(ANDROID_LOG_INFO, tag,
        "start prepare retained=%zu limit=%zu",
        channel_->Outstanding(), retained_limit);
    const int result = channel_->Start(retained_limit);
    if (result) return result;
    // Match the Lenovo synchronization order used during calibration.
    // Slot numbers stay in the ERS order expected by the v74 consumer.
    const bool master_last = config_.align_exposure_midpoints && config_.streams.size() == 2 &&
            config_.streams[0].native_stream == "tracking" &&
            config_.streams[1].native_stream == "ctrl-tracking";
    for (size_t step = 0; step < config_.streams.size(); ++step) {
        const size_t i = master_last ? 1 - step : step;
        auto& slot = slots_[i];
        const auto& name = config_.streams[i].native_stream;
        const int started = slot.capture->Start(name, Deliver, &slot, retained_limit);
        __android_log_print(started ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO, tag,
            "start native=%s result=%d", name.c_str(), started);
        if (started) {
            // A transient error before accepting_ is enabled is a failed
            // startup attempt, not a fault in an established stream. Stop
            // every partially started capture so the owning endpoint can
            // retry this same prepared session. Latch only when rollback
            // itself fails or the startup error is not retryable.
            const bool transient = IsTransientStartError(started);
            const int stopped = StopLocked();
            const int result = stopped ? stopped : started;
            if (!transient || stopped) Fail(result);
            __android_log_print(started ? ANDROID_LOG_WARN : ANDROID_LOG_INFO,
                tag, "start rollback native=%s result=%d stop=%d retryable=%d",
                name.c_str(), started, stopped, int(transient && !stopped));
            return result;
        }
    }
    // A return failure from a callback may occur while the second camera is
    // starting. Serialize the transition with Receive so it cannot overwrite
    // the fault and report a healthy running group.
    {
        std::lock_guard publication(publication_);
        if (!error_) accepting_ = true;
    }
    if (const int error = error_.load()) {
        StopLocked();
        return error;
    }
    return 0;
}

int MetaCameraFmqSource::Stop() {
    if (IsCaptureThread()) return -EDEADLK;
    std::lock_guard lock(control_);
    std::lock_guard transition(tracking_transition);
    return StopLocked();
}

int MetaCameraFmqSource::StopLocked() {
    accepting_ = false;
    iot_start_failed_ = false;
    if (fault_since_ms_) SignalIotStall(0);
    channel_->Stop();
    int native_result = 0;
    for (size_t i = 0; i < slots_.size(); ++i) {
        auto& slot = slots_[i];
        if (!slot.capture) continue;
        const int stopped = slot.capture->Stop();
        if (stopped) {
            __android_log_print(
                ANDROID_LOG_WARN, tag,
                "stop native=%s raw_result=%d client_detach=complete",
                config_.streams[i].native_stream.c_str(), stopped);
            if (!native_result) native_result = stopped;
        }
    }
    // Callbacks have joined. Only the unmatched frames belong to us now.
    // Published frames remain owned by the return queue until acknowledged.
    const int released = ClearPending();
    // Quest's HidlWrapper asserts on any error returned by CameraStream::stop
    // and tears down the whole tracking service. Once every native client has
    // been stopped/joined and detached, a nonzero stop status is a diagnostic
    // condition rather than an incomplete teardown. Keep a real return-queue
    // failure fatal, but do not report a completed stop as a HIDL failure.
    if (native_result == -EDEADLK) {
        Fail(native_result);
        return native_result;
    }
    if (released) {
        Fail(released);
        return released;
    }
    if (native_result) {
        __android_log_print(
            ANDROID_LOG_WARN, tag,
            "stop completed raw_native=%d; reporting idempotent success", native_result);
    }
    // A completed stop releases all camera clients. Allow the same prepared
    // stream to reconnect on the next wake instead of latching the old run's
    // transient fault into the new run.
    error_.store(0);
    return 0;
}

void MetaCameraFmqSource::Fail(int error) noexcept {
    int expected = 0;
    if (error && error_.compare_exchange_strong(expected, error)) {
        accepting_ = false;
        channel_->Stop();
        __android_log_print(ANDROID_LOG_ERROR, tag, "stream fault=%d outstanding=%zu",
                            error, channel_->Outstanding());
    }
}

int MetaCameraFmqSource::ReturnLease(size_t stream, uint32_t id, uint64_t generation) {
    auto& capture = *slots_[stream].capture;
    const int left = capture.ReturnEye(id, generation, 0);
    const int right = capture.ReturnEye(id, generation, 1);
    const int result = left ? left : right;
    if (result) Fail(result);
    return result;
}

int MetaCameraFmqSource::DropOldest(size_t stream) {
    auto& pending = slots_[stream].pending;
    const auto& lease = pending.front().lease;
    const int result = ReturnLease(stream, lease.buffer_id, lease.generation);
    pending.erase(pending.begin());
    return result;
}

int MetaCameraFmqSource::ClearPending() {
    int result = 0;
    for (auto& slot : slots_) {
        while (!slot.pending.empty()) {
            const int released = DropOldest(slot.index);
            if (!result) result = released;
        }
    }
    return result;
}

int MetaCameraFmqSource::EncodeFrameSet(std::span<const MetaCameraCapturedPair> frames,
                                       MetaQueuedFrameSet& packet) {
    MetaCameraFrameSetMapping mapping;
    const int mapped = config_.map_frame(frames, mapping);
    if (mapped) return mapped;
    // FrameSetCollator::releaseFrameSet reads the donor 18-entry frame type
    // table. NOT_RECEIVED/INVALID have no image; valid slots are 2..17.
    if (mapping.frame_type < 2 || mapping.frame_type > 17 ||
            mapping.mode_index == 0xff || mapping.slot_index == 0xff) return -EPROTO;
    if (packet_id_ == std::numeric_limits<uint64_t>::max()) return -EOVERFLOW;
    MetaQueuedFrameSet ready{};
    ready.packet_id = packet_id_ + 1;
    ready.frame_type = mapping.frame_type;
    ready.mode_index = mapping.mode_index;
    ready.slot_index = mapping.slot_index;
    ready.mode_sequence_id = mapping.mode_sequence_id;
    ready.frame_count = static_cast<uint8_t>(config_.CameraCount());
    for (size_t i = 0; i < static_cast<size_t>(frames.size()); ++i) {
        const auto& pair = frames[i];
        const auto& native = config_.streams[i];
        if (mapping.mr_exposure_center &&
                (frames.size() != 1 || native.native_stream != "tracking" || !native.global_shutter ||
                 native.timestamp_source != QvrCameraTimestampSource::boottime ||
                 native.tracking_clock != MetaTrackingClock::host_monotonic ||
                 native.ers_camera_ids != std::array<uint32_t, 2>{0, 1}))
            return -EINVAL;
        const auto& observations = pair.lease.native_clocks;
        if (observations.status || !observations.read_end_monotonic_ns)
            return observations.status ? observations.status : -ENODATA;
        const uint64_t capture_processing_ns = pair.capture_processing_ns;
        if (!pair.lease.native_metadata.primary_sensitivity_iso ||
                !pair.lease.native_metadata.secondary_exposure) return -ENODATA;
        const std::array<QvrCameraExposure, 2> exposure{{
            {pair.timing.exposure_duration_ns, *pair.lease.native_metadata.primary_sensitivity_iso},
            *pair.lease.native_metadata.secondary_exposure,
        }};
        for (size_t eye = 0; eye < 2; ++eye) {
            const size_t index = 2 * i + eye;
            const auto& camera = mapping.cameras[index];
            const auto& sample = exposure[eye];
            double unity_gain_iso = camera.unity_gain_iso;
            auto readout_seconds = camera.readout_seconds;
            if (native.global_shutter) {
                unity_gain_iso = native.global_shutter->unity_gain_iso;
                readout_seconds = 0.0;
            }
            const auto& measured_readout = pair.lease.native_metadata.primary_readout;
            if (!eye && measured_readout && (measured_readout->sensor_skew_ns ||
                                            measured_readout->output_skew_ns)) {
                if (native.global_shutter) {
                    __android_log_print(ANDROID_LOG_ERROR, tag,
                        "global shutter contradicts native frame stream=%s frame=%d sensor_ns=%lld output_ns=%lld",
                        native.native_stream.c_str(), pair.lease.native_frame,
                        static_cast<long long>(measured_readout->sensor_skew_ns),
                        static_cast<long long>(measured_readout->output_skew_ns));
                    return -EPROTO;
                }
                if (measured_readout->output_skew_ns > 0)
                    readout_seconds = measured_readout->output_skew_ns * 1e-9;
            }
            uint64_t camera_processing_ns = capture_processing_ns;
            if (eye && pair.secondary_capture_processing_ns) {
                camera_processing_ns = *pair.secondary_capture_processing_ns;
            } else if (native.tracking_clock == MetaTrackingClock::platform_mapping) {
                if (eye && !camera.shutter_offset_from_pair_ns) return -ENODATA;
                const int shifted = AlignCameraCaptureTime(camera_processing_ns,
                    observations.read_end_monotonic_ns, camera.shutter_offset_from_pair_ns.value_or(0),
                    camera_processing_ns);
                if (shifted) return shifted;
            }
            uint64_t tracking_ns = camera.capture_tracking_ns;
            if (native.tracking_clock == MetaTrackingClock::host_monotonic) {
                if (eye && !pair.secondary_capture_processing_ns) return -ENODATA;
                const int timestamp = AlignCameraCaptureTime(camera_processing_ns,
                    observations.read_end_monotonic_ns, native.host_capture_alignment_ns[eye],
                    camera_processing_ns);
                if (timestamp) return timestamp;
                // In Lenovo discrete AEC the two SOFs move in opposite
                // directions as exposure durations change. Use each actual
                // integration center independently. Never copy a peer time.
                if (mapping.mr_exposure_center || config_.align_exposure_midpoints) {
                    if (!native.global_shutter || !ExposureCenter(camera_processing_ns,
                            sample.duration_ns, observations.read_end_monotonic_ns)) return -ESTALE;
                }
                tracking_ns = camera_processing_ns;
            }
            if (!tracking_ns ||
                    !std::isfinite(unity_gain_iso) || unity_gain_iso <= 0 ||
                    !readout_seconds || !std::isfinite(*readout_seconds) ||
                    *readout_seconds < 0 || !sample.duration_ns || sample.sensitivity_iso <= 0)
                return -ERANGE;
            const double gain = sample.sensitivity_iso / unity_gain_iso;
            if (!std::isfinite(gain) || gain <= 0) return -ERANGE;
            auto& frame = ready.frames[index];
            frame.camera_id = config_.streams[i].ers_camera_ids[eye];
            frame.buffer_id = pair.lease.buffer_id;
            frame.stream_type = config_.stream_type;
            frame.frame_type = mapping.frame_type;
            frame.mode_index = mapping.mode_index;
            frame.slot_index = mapping.slot_index;
            frame.frame_tag = mapping.frame_tag;
            frame.exposure_seconds = sample.duration_ns * 1e-9;
            frame.gain = gain;
            frame.rolling_shutter_readout_seconds = *readout_seconds;
            frame.capture_tracking_ns = tracking_ns;
            frame.capture_processing_ns = camera_processing_ns;
            frame.arrival_processing_ns = observations.read_end_monotonic_ns;
            if (frame.capture_tracking_ns <= last_capture_tracking_ns_[index] ||
                    frame.capture_processing_ns <= last_capture_processing_ns_[index]) return -ESTALE;
            // This producer uses the original non-illuminated camera path.
            // It has no Syncboss light event to advertise.
        }
    }
    if (config_.align_exposure_midpoints) {
        if (ready.frame_count != 4) return -EPROTO;
        auto first = ready.frames[0].capture_tracking_ns;
        auto last = first;
        for (size_t i = 1; i < ready.frame_count; ++i) {
            first = std::min(first, ready.frames[i].capture_tracking_ns);
            last = std::max(last, ready.frames[i].capture_tracking_ns);
        }
        if (!TrackingSpreadValid(first, last)) {
            if (++tracking_skew_rejects_ == 1 || tracking_skew_rejects_ % 60 == 0)
                __android_log_print(ANDROID_LOG_WARN, tag,
                    "tracking center skew_ns=%llu rejected=%llu",
                    (unsigned long long)(last - first), (unsigned long long)tracking_skew_rejects_);
            return -EAGAIN;
        }
    }
    if (mapping.mr_exposure_center) {
        const auto left = ready.frames[0].capture_processing_ns;
        const auto right = ready.frames[1].capture_processing_ns;
        const auto& pair = frames[0];
        const auto& meta = pair.lease.native_metadata;
        const auto& peer = *meta.secondary_exposure;
        const auto duration = pair.timing.exposure_duration_ns;
        const auto iso = *meta.primary_sensitivity_iso;
        if (!VrxMrPairAllowed(left, right, duration, iso, peer.duration_ns, peer.sensitivity_iso)) {
            // Receive returns the complete stereo lease on a transient failure.
            // Do not advance either eye's watermark or re-use a previous eye.
            if (++mr_pair_rejects_ == 1 || mr_pair_rejects_ % 60 == 0)
                __android_log_print(ANDROID_LOG_WARN, tag,
                    "MR pair rejected count=%llu frame=%d delta_ns=%llu exposure=%u/%d,%u/%d",
                    (unsigned long long)mr_pair_rejects_, pair.lease.native_frame,
                    (unsigned long long)(left > right ? left-right : right-left),
                    unsigned(duration), int(iso), unsigned(peer.duration_ns), int(peer.sensitivity_iso));
            return -EAGAIN;
        }
    }
    packet = ready;
    packet_id_ = ready.packet_id;
    return 0;
}

void MetaCameraFmqSource::Deliver(void* context, const MetaStereoLease& lease) noexcept {
    const auto& slot = *static_cast<CaptureSlot*>(context);
    slot.source->Receive(slot.index, lease);
}

bool MetaCameraFmqSource::TakeFrameSet(size_t stream, MetaCameraCapturedPair incoming,
        std::array<MetaCameraCapturedPair, 2>& pairs, uint64_t& delta) {
    auto& pending = slots_[stream].pending;
    const size_t held = config_.align_exposure_midpoints && config_.buffer_count > 2
        ? std::min(channel_->Outstanding(), size_t(config_.buffer_count - 2)) : 0;
    const size_t limit = config_.buffer_count - 1 - held;
    while (pending.size() >= limit) {
        if (config_.watch_iot_progress) ++drops_.unmatched;
        if (!DropOldest(stream)) continue;
        ReturnLease(stream, incoming.lease.buffer_id, incoming.lease.generation);
        return false;
    }
    pending.push_back(std::move(incoming));
    const size_t count = config_.streams.size();
    if (count == 2) {
        const auto& left = slots_[0].pending;
        const auto& right = slots_[1].pending;
        const bool shared_boot_clock = config_.streams[0].timestamp_source == QvrCameraTimestampSource::boottime &&
                                       config_.streams[1].timestamp_source == QvrCameraTimestampSource::boottime;
        const auto match_time = [&](const MetaCameraCapturedPair& pair) {
            if (config_.align_exposure_midpoints) return pair.timing.exposure_midpoint_native_ns;
            return shared_boot_clock ? pair.timing.exposure_start_native_ns : pair.capture_processing_ns;
        };
        for (;;) {
            if (left.empty() || right.empty()) return false;
            const uint64_t first = match_time(left.front());
            const uint64_t second = match_time(right.front());
            delta = first <= second ? second - first : first - second;
            if (delta < config_.max_start_delta_ns ||
                    (!config_.align_exposure_midpoints && delta == config_.max_start_delta_ns)) break;
            if (config_.watch_iot_progress) ++drops_.unmatched;
            if (DropOldest(first < second ? 0 : 1)) return false;
        }
    }
    for (size_t i = 0; i < count; ++i) {
        auto& queue = slots_[i].pending;
        pairs[i] = std::move(queue.front());
        queue.erase(queue.begin());
    }
    return true;
}

void MetaCameraFmqSource::Receive(size_t stream, const MetaStereoLease& lease) noexcept {
    // Serialize pairing and publishing. Return callbacks only touch the pool
    // locks, so the consumer can return a packet immediately after its write.
    std::lock_guard lock(publication_);
    if (!accepting_) {
        ReturnLease(stream, lease.buffer_id, lease.generation);
        return;
    }
    QvrCameraTiming timing{};
    uint64_t capture_processing_ns = 0;
    std::optional<uint64_t> secondary_capture_processing_ns;
    const auto timestamp_source = config_.streams[stream].timestamp_source;
    int decoded = DecodeQvrCameraTiming(lease.native_timestamp, lease.native_metadata, timing);
    if (!decoded) decoded = lease.native_clocks.status;
    if (!decoded && timestamp_source == QvrCameraTimestampSource::boottime) {
        const auto& clocks = lease.native_clocks;
        SensorClockOffset offset{};
        decoded = GetSensorClockOffset(clocks.read_end_monotonic_ns, clocks.read_end_boottime_ns,
                                      clocks.read_after_boottime_monotonic_ns, offset);
        if (!decoded) {
            const uint64_t previous_cutoff = boot_clock_.DiscardThrough();
            decoded = boot_clock_.Observe(clocks.read_end_boottime_ns,
                                         clocks.read_after_boottime_monotonic_ns, offset);
            if (!decoded && boot_clock_.DiscardThrough() != previous_cutoff) {
                // Pending frames may have been converted using the old clock offset.
                decoded = ClearPending();
            }
        }
    }
    const auto convert = [&](uint64_t capture_ns, QvrCameraTimestampSource source,
                             const QvrCameraClockSample& clocks, uint64_t& monotonic_ns) {
        if (source != QvrCameraTimestampSource::boottime)
            return QvrCaptureMonotonic(capture_ns, source, clocks, monotonic_ns);
        const int result = boot_clock_.ToMonotonic(capture_ns, monotonic_ns);
        if (result) return result;
        return monotonic_ns <= clocks.read_end_monotonic_ns ? 0 : -ESTALE;
    };
    if (!decoded) decoded = convert(timing.exposure_start_native_ns, timestamp_source,
                                    lease.native_clocks, capture_processing_ns);
    if (!decoded && lease.native_metadata.secondary_timestamp) {
        uint64_t capture_ns = 0;
        decoded = convert(*lease.native_metadata.secondary_timestamp, timestamp_source,
                          lease.native_clocks, capture_ns);
        if (!decoded) secondary_capture_processing_ns = capture_ns;
    }
    if (!decoded && config_.streams[stream].tracking_clock == MetaTrackingClock::host_monotonic &&
            !secondary_capture_processing_ns) {
        const int error = lease.native_metadata.secondary_timestamp_error;
        decoded = error ? error : -ENODATA;
    }
    if (decoded) {
        if (config_.watch_iot_progress) ++drops_.clock;
        if (decoded == -EAGAIN || decoded == -ESTALE) {
            __android_log_print(ANDROID_LOG_VERBOSE, tag, "dropped capture clock result=%d", decoded);
        } else {
            Fail(decoded);
        }
        ReturnLease(stream, lease.buffer_id, lease.generation);
        return;
    }
    std::array<MetaCameraCapturedPair, 2> pairs{};
    uint64_t delta = 0;
    if (!TakeFrameSet(stream, {lease, timing, capture_processing_ns, secondary_capture_processing_ns},
                      pairs, delta)) return;
    const size_t count = config_.streams.size();
    std::array<uint32_t, 2> ids{};
    std::array<uint64_t, 2> generations{};
    for (size_t i = 0; i < count; ++i) {
        ids[i] = pairs[i].lease.buffer_id;
        generations[i] = pairs[i].lease.generation;
    }
    const auto release = [ids, generations, count](MetaCameraFmqSource& source) {
        int result = 0;
        for (size_t i = 0; i < count; ++i) {
            const int released = source.ReturnLease(i, ids[i], generations[i]);
            if (!result) result = released;
        }
        return result;
    };
    bool committed = false;
    try {
        if (accepting_) {
            int result = 0;
            // Express all four exposure starts using the same current clock
            // interval, including frames held while waiting for their pair.
            for (size_t i = 0; i < count && !result; ++i) {
                auto& pair = pairs[i];
                const auto source = config_.streams[i].timestamp_source;
                if (source != QvrCameraTimestampSource::boottime) continue;
                const auto& clocks = pair.lease.native_clocks;
                result = convert(pair.timing.exposure_start_native_ns, source, clocks,
                                 pair.capture_processing_ns);
                if (!result && pair.secondary_capture_processing_ns) {
                    result = convert(*pair.lease.native_metadata.secondary_timestamp, source, clocks,
                                     *pair.secondary_capture_processing_ns);
                }
            }
            MetaQueuedFrameSet packet{};
            const auto frames = std::span<const MetaCameraCapturedPair>(pairs).first(count);
            if (!result) result = EncodeFrameSet(frames, packet);
            if (result == -ENOMSG) {
                // Different mux phase. Release both leases below without committing a packet.
                if (config_.watch_iot_progress) ++drops_.phase;
            } else if (result == -EAGAIN || result == -ESTALE) {
                if (config_.watch_iot_progress) ++drops_.rejected;
                __android_log_print(ANDROID_LOG_VERBOSE, tag, "dropped frame set result=%d", result);
            } else if (result) Fail(result);
            else {
                const auto publication = channel_->Publish(packet,
                    [weak = weak_from_this(), release] {
                        const auto owner = weak.lock();
                        return owner ? release(*owner) : -ESHUTDOWN;
                    }, shared_from_this());
                committed = publication.committed;
                if (!committed && config_.watch_iot_progress) ++drops_.queue;
                if (committed) {
                    if (config_.watch_iot_progress && !committed_since_start_)
                        __android_log_print(ANDROID_LOG_INFO, tag,
                            "iot first commit packet=%llu slot=%u",
                            static_cast<unsigned long long>(packet.packet_id), packet.slot_index);
                    if (config_.watch_iot_progress) drops_ = {};
                    ++committed_since_start_;
                    for (size_t i = 0; i < packet.frame_count; ++i) {
                        last_capture_tracking_ns_[i] = packet.frames[i].capture_tracking_ns;
                        last_capture_processing_ns_[i] = packet.frames[i].capture_processing_ns;
                    }
                }
                const bool sample = packet.packet_id <= 3 || packet.packet_id % 120 == 0;
                if (packet.frame_count == 2 && sample) {
                    __android_log_print(ANDROID_LOG_INFO, tag,
                        "stereo frame=%d exposure_ns=%u,%u processing_ns=%llu,%llu committed=%d",
                        pairs[0].lease.native_frame, pairs[0].timing.exposure_duration_ns,
                        pairs[0].lease.native_metadata.secondary_exposure->duration_ns,
                        static_cast<unsigned long long>(packet.frames[0].capture_processing_ns),
                        static_cast<unsigned long long>(packet.frames[1].capture_processing_ns),
                        static_cast<int>(committed));
                }
                __android_log_print(sample ? ANDROID_LOG_INFO : ANDROID_LOG_VERBOSE, tag,
                    "frames=%u native=%d,%d delta_ns=%llu packet=%llu type=%u result=%d committed=%d tracking_ns=%llu,%llu,%llu,%llu slot=%u tag=%u",
                    packet.frame_count, pairs[0].lease.native_frame, pairs[1].lease.native_frame,
                    static_cast<unsigned long long>(delta), static_cast<unsigned long long>(packet.packet_id),
                    packet.frame_type, publication.status, static_cast<int>(committed),
                    static_cast<unsigned long long>(packet.frames[0].capture_tracking_ns),
                    static_cast<unsigned long long>(packet.frames[1].capture_tracking_ns),
                    static_cast<unsigned long long>(packet.frames[2].capture_tracking_ns),
                    static_cast<unsigned long long>(packet.frames[3].capture_tracking_ns),
                    packet.slot_index, packet.frames[0].frame_tag);
                if (publication.status && publication.status != -EAGAIN &&
                        publication.status != -ESHUTDOWN) Fail(publication.status);
            }
        }
    } catch (const std::bad_alloc&) { Fail(-ENOMEM); }
    catch (...) { Fail(-EFAULT); }
    if (!committed) release(*this);
}

// A heartbeat, never a restart command. A dead producer cannot leave an
// actionable fault behind. No property calls in a capture callback.
void MetaCameraFmqSource::SignalIotStall(uint64_t now) {
    if (!now && !fault_since_ms_) return;
    if (now && last_signal_ms_ && now - last_signal_ms_ < 1000) return;
    const bool changed = !now || !fault_since_ms_;
    if (changed) fault_since_ms_ = now;
    last_signal_ms_ = now;
    char value[PROP_VALUE_MAX]{};
    if (now) std::snprintf(value, sizeof(value), "%llu:%llu",
        (unsigned long long)fault_since_ms_, (unsigned long long)now);
    const int rc = __system_property_set("sys.vrx.iot_stall", value);
    if (changed) __android_log_print(now ? ANDROID_LOG_WARN : ANDROID_LOG_INFO, tag,
        "iot first-frame stalled=%d signal=%d", int(now != 0), rc);
}

int MetaCameraFmqSource::DrainReturned() {
    const int result = channel_->DrainReturned();
    if (result < 0) {
        Fail(result);
        return result;
    }
    // The recycle worker belongs to the prepared FMQ, not a native capture
    // session. An SDK error must never disable returns on the next wake.
    // Only a real recycle failure above terminates this worker.
    std::lock_guard lock(control_);
    if (iot_start_failed_ && !disconnected_ && !channel_->Fault())
        SignalIotStall(IotClockMs());
    if (!accepting_ || disconnected_ || error_) return result;
    // The peer can still be releasing leases from before the restart.
    // Require both sustained publication and return progress. A successful
    // native Start or a single stale return must never rearm the budget.
    if (result > 0 && returned_since_start_ < stable_publications)
        returned_since_start_ += static_cast<unsigned>(result);
    int native = 0;
    for (const auto& slot : slots_)
        if (slot.capture && (native = slot.capture->LastError())) break;
    const uint64_t commits = committed_since_start_;
    const bool expired = config_.watch_iot_progress &&
        progress_.Expired(IotClockMs(), channel_->EmptyAndWritable(), commits);
    if (!expired && fault_since_ms_) SignalIotStall(0);
    if (!native && !expired) return result;
    if (commits >= stable_publications && returned_since_start_ >= stable_publications)
        capture_reopens_ = 0;
    if (!native && capture_reopens_ >= 2) {
        // Preserve the startup-only fault signal. A mid-session gap is
        // never evidence of an uninitialized service.
        if (!committed_since_start_) SignalIotStall(IotClockMs());
        return result;
    }
    std::lock_guard transition(tracking_transition);
    if (!accepting_ || disconnected_ || error_) return result;
    bool missing_first = false;
    {
        // A late commit wins. Close the publication gate before
        // joining readers, but never join them while holding publication_.
        std::lock_guard publication(publication_);
        if (!accepting_ || error_) return result;
        const bool idle = config_.watch_iot_progress && commits == committed_since_start_
            && channel_->EmptyAndWritable();
        missing_first = idle && !commits;
        if (!native && !idle) return result;
        if (idle && expired) {
            __android_log_print(ANDROID_LOG_WARN, tag,
                "iot publication stalled commits=%llu idle_ms=%llu clock=%llu unmatched=%llu phase=%llu rejected=%llu queue=%llu",
                (unsigned long long)commits, (unsigned long long)(progress_.last_ms - progress_.since_ms),
                (unsigned long long)drops_.clock, (unsigned long long)drops_.unmatched,
                (unsigned long long)drops_.phase, (unsigned long long)drops_.rejected,
                (unsigned long long)drops_.queue);
        }
        accepting_ = false;
    }
    const int stopped = StopLocked();
    int status = stopped ? stopped : native;
    if (!stopped && (!native || native == -EIO) && !channel_->Fault() && capture_reopens_ < 2) {
        ++capture_reopens_;
        status = StartLocked();
    }
    __android_log_print(status ? ANDROID_LOG_ERROR : ANDROID_LOG_WARN, tag,
        "native capture fault=%d reopen=%u result=%d retained=%zu missing_first=%d",
        native, capture_reopens_, status, channel_->Outstanding(), int(missing_first));
    if (status) {
        if (missing_first && !stopped && !channel_->Fault() &&
                (status == -EIO || IsTransientStartError(status))) {
            iot_start_failed_ = true;
            SignalIotStall(IotClockMs());
        }
        Fail(status);
    }
    return result;
}

int MetaCameraFmqSource::PeerDisconnected() {
    if (IsCaptureThread()) return -EDEADLK;
    std::lock_guard lock(control_);
    disconnected_ = true;
    int stopped;
    {
        std::lock_guard transition(tracking_transition);
        stopped = StopLocked();
    }
    const int released = channel_->PeerDisconnected();
    return stopped ? stopped : released;
}

int MetaCameraFmqSource::RebindChannel(std::shared_ptr<MetaCameraQueue> channel) {
    if (IsCaptureThread()) return -EDEADLK;
    std::lock_guard lock(control_);
    if (!channel) return -EINVAL;
    if (!disconnected_ || channel_->Outstanding()) return -EBUSY;
    channel_ = std::move(channel);
    error_ = 0;
    disconnected_ = false;
    return 0;
}

int MetaCameraFmqSource::SetNativeExposureAndGain(std::span<const QvrNativeExposureGain> settings,
                                                 int timeout_ms) {
    if (IsCaptureThread()) return -EDEADLK;
    if (static_cast<size_t>(settings.size()) != config_.streams.size() ||
            timeout_ms <= 0 || timeout_ms > 5000)
        return -EINVAL;
    std::lock_guard lock(control_);
    if (disconnected_ || !accepting_) return -ENOTCONN;
    for (size_t i = 0; i < config_.streams.size(); ++i) {
        const auto& requested = settings[i];
        const int result = slots_[i].capture->SetNativeExposureAndGain(
            requested.exposure, requested.gain, timeout_ms);
        if (result) {
            // A partial update is not a successful grouped control.
            Fail(result);
            std::lock_guard transition(tracking_transition);
            StopLocked();
            return result;
        }
    }
    return 0;
}

int MetaCameraFmqSource::Metadata(meta::CameraStreamMetadata& output) const {
    std::array<MetaCameraMetadataGroup, 4> groups;
    for (size_t i = 0; i < config_.streams.size(); ++i) {
        for (uint32_t eye = 0; eye < 2; ++eye) {
            groups[2 * i + eye] = {config_.streams[i].ers_camera_ids[eye], config_.stream_type,
                slots_[i].capture->SharedBuffers(eye), {}};
        }
    }
    return MakeMetaCameraStreamMetadata(std::span(groups).first(config_.CameraCount()), output);
}

int MetaCameraFmqSource::LastError() const {
    const auto read = [this] {
        const int error = error_.load();
        if (error) return error;
        for (const auto& slot : slots_) {
            if (!slot.capture) continue;
            const int native = slot.capture->LastError();
            if (native) return native;
        }
        return channel_->Fault();
    };
    if (IsCaptureThread()) return read();
    std::lock_guard lock(control_);
    return read();
}
} // namespace vrx
