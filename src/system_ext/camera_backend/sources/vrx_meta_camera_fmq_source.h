#pragma once

#include "vrx_meta_camera_metadata.h"
#include "vrx_meta_camera_queue.h"
#include "vrx_meta_camera_stream.h"
#include "vrx_sensor_time.h"

namespace vrx {
struct MetaCameraGlobalShutter {
    double unity_gain_iso;
};

enum class MetaTrackingClock { platform_mapping, host_monotonic };

struct MetaCameraNativeStream {
    std::string native_stream;
    // Explicit ERS identities, or left empty for the built-in VRX 1154 iot binding.
    std::array<uint32_t, 2> ers_camera_ids{};
    QvrCameraTimestampSource timestamp_source = QvrCameraTimestampSource::unknown;
    // Set only when both installed sensors in this pair are confirmed global
    // shutter with the same gain calibration. A driver's zero alone does not
    // establish this.
    std::optional<MetaCameraGlobalShutter> global_shutter = std::nullopt;
    MetaTrackingClock tracking_clock = MetaTrackingClock::platform_mapping;
    // Per-lens device-minus-camera alignment for physical host timestamps.
    // Apply after matching raw exposures and before publishing camera times.
    std::array<int64_t, 2> host_capture_alignment_ns{};
};

struct QvrNativeExposureGain { uint64_t exposure; int32_t gain; };

struct MetaCameraCapturedPair {
    MetaStereoLease lease;
    QvrCameraTiming timing;
    uint64_t capture_processing_ns;
    std::optional<uint64_t> secondary_capture_processing_ns = std::nullopt;
};

struct MetaCameraFrameMapping {
    // For platform_mapping only. In host_monotonic mode the source uses its
    // own measured and paired timestamps, independent of the mux callback.
    uint64_t capture_tracking_ns = 0;
    // Used when the adapter has no independent capture timestamp from the
    // physical lens. The platform binding must establish the offset.
    std::optional<int64_t> shutter_offset_from_pair_ns;
    // Per-camera ISO at unit gain. Zero means no calibrated conversion.
    double unity_gain_iso = 0;
    // A verified global shutter has a zero readout interval. An unset
    // value means the shutter characteristics were not established.
    std::optional<double> readout_seconds;
};

struct MetaCameraFrameSetMapping {
    uint32_t frame_type = 0;
    uint8_t mode_index = 0xff;
    uint8_t slot_index = 0xff;
    uint16_t mode_sequence_id = 0;
    uint32_t frame_tag = 0;
    std::array<MetaCameraFrameMapping, 4> cameras;
    // Internal mapping for the two global shutter MR lenses only.
    bool mr_exposure_center = false;
};

struct MetaCameraFmqSourceConfig {
    std::vector<MetaCameraNativeStream> streams;
    // Pairing window for two streams. The default compares exposure starts.
    uint64_t max_start_delta_ns = 0;
    uint32_t stream_type;
    uint32_t width;
    uint32_t height;
    uint16_t format;
    uint32_t buffer_count;
    QvrCameraConnection connection;
    // Resolve the active original mux slot and calibrated hardware clocks,
    // gain and shutter properties. The endpoint writes the FMQ bytes itself.
    std::function<int(std::span<const MetaCameraCapturedPair>, MetaCameraFrameSetMapping&)> map_frame;
    // VRX 1154 configures its native stereo peer matcher to align mid-exposure
    // in the shared camera clock. Pair and publish at that same phase.
    bool align_exposure_midpoints = false;
    bool watch_iot_progress = false;
    size_t CameraCount() const { return 2 * streams.size(); }
};

// The SDK may supply both stereo readers continuously without a single
// publishable IOT frame set. Measure only time with a free, healthy FMQ.
struct IotPublicationProgress {
    uint64_t since_ms = 0, last_ms = 0, observed = 0;
    bool Expired(uint64_t now, bool writable, uint64_t commits) {
        if (!writable || !now) {
            since_ms = last_ms = 0;
            return false;
        }
        // ReturnFrames normally polls every 20 ms. A long scheduling gap
        // cannot prove that the channel stayed empty throughout that gap.
        if (!last_ms || now < last_ms || now - last_ms > (commits ? 200u : 1000u)
                || commits != observed) since_ms = now;
        observed = commits;
        last_ms = now;
        return now - since_ms >= (commits ? 450u : 3000u);
    }
};

// Continuous Lenovo acquisition -> original Meta image buffers -> FMQ ->
// original recycle acknowledgments. Own this object for the complete HIDL
// stream lifetime, including Stop and outstanding returns. It is not itself
// an ICameraProvider registration or a source of physical calibration.
class MetaCameraFmqSource : public std::enable_shared_from_this<MetaCameraFmqSource> {
public:
    static int Create(MetaCameraFmqSourceConfig config, std::shared_ptr<MetaCameraQueue> channel,
                      std::shared_ptr<MetaCameraFmqSource>& output);
    ~MetaCameraFmqSource();
    int Start();
    int Stop();
    int DrainReturned();
    // Only after actual consumer death/acknowledged teardown, not ordinary Stop.
    int PeerDisconnected();
    // After the owner has joined its old return worker and completed actual
    // peer teardown, attach a fresh transport without changing image handles.
    int RebindChannel(std::shared_ptr<MetaCameraQueue> channel);
    int SetNativeExposureAndGain(std::span<const QvrNativeExposureGain> settings,
                                int timeout_ms = 1000);
    int Metadata(meta::CameraStreamMetadata& output) const;
    // Immutable allocation results, including real allocator row padding.
    std::span<const MetaCameraImageLayout> ImageLayouts() const {
        return std::span(layouts_).first(config_.CameraCount());
    }
    int LastError() const;
private:
    MetaCameraFmqSource() = default;
    static void Deliver(void* context, const MetaStereoLease& lease) noexcept;
    void Receive(size_t stream, const MetaStereoLease& lease) noexcept;
    int ReturnLease(size_t stream, uint32_t id, uint64_t generation);
    int DropOldest(size_t stream);
    int ClearPending();
    bool TakeFrameSet(size_t stream, MetaCameraCapturedPair incoming,
                      std::array<MetaCameraCapturedPair, 2>& pairs, uint64_t& delta);
    int EncodeFrameSet(std::span<const MetaCameraCapturedPair> frames, MetaQueuedFrameSet& packet);
    bool IsCaptureThread() const noexcept;
    void Fail(int error) noexcept;
    int StartLocked();
    int StopLocked();
    void SignalIotStall(uint64_t now);
    IotPublicationProgress progress_{}; // control_ and the existing return worker
    uint64_t fault_since_ms_ = 0, last_signal_ms_ = 0;
    bool iot_start_failed_ = false;
    unsigned capture_reopens_ = 0;
    unsigned returned_since_start_ = 0;  // guarded by control_
    std::atomic<uint64_t> committed_since_start_{0};
    // Count drops between complete IOT packets. Only read under publication_.
    struct IotDrops {
        uint64_t clock = 0, unmatched = 0, phase = 0, rejected = 0, queue = 0;
    } drops_{};
    struct CaptureSlot {
        MetaCameraFmqSource* source = nullptr;
        size_t index = 0;
        std::unique_ptr<MetaStereoCapture> capture;
        std::vector<MetaCameraCapturedPair> pending;
    };
    MetaCameraFmqSourceConfig config_;
    std::array<MetaCameraImageLayout, 4> layouts_{};
    std::array<CaptureSlot, 2> slots_;
    std::shared_ptr<MetaCameraQueue> channel_;
    std::atomic<int> error_{0};
    std::atomic<bool> disconnected_{false};
    std::atomic<bool> accepting_{false};
    uint64_t packet_id_ = 0;
    uint64_t tracking_skew_rejects_ = 0;
    uint64_t mr_pair_rejects_ = 0;
    std::array<uint64_t, 4> last_capture_tracking_ns_{};
    std::array<uint64_t, 4> last_capture_processing_ns_{};
    SensorBootClock boot_clock_;
    std::mutex publication_;
    mutable std::mutex control_;
};
} // namespace vrx
