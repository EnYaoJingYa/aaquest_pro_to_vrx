#pragma once

#include "vrx_meta_fmq_signal.h"
#include <fmq/MessageQueue.h>

#include <array>
#include <functional>
#include <map>
#include <memory>
#include <mutex>

namespace vrx {

// Pinned v74 FrameSetStreamHandle and FrameSetCollator ABI. The service must
// supply a fully encoded original Frame; this channel does not invent sensor
// metadata, camera identities, timestamp conversion, or projection values.
struct alignas(8) MetaQueuedCameraFrame {
    uint32_t camera_id;
    uint32_t buffer_id;
    uint32_t stream_type;
    uint32_t frame_type;
    uint8_t mode_index;
    uint8_t slot_index;
    std::array<std::byte, 2> reserved18;
    uint32_t frame_tag;
    double exposure_seconds;
    double gain;
    double rolling_shutter_readout_seconds;
    uint64_t capture_tracking_ns;
    uint64_t capture_processing_ns;
    uint64_t arrival_processing_ns;
    uint64_t reserved72;
    std::array<std::byte, 8> illumination_metadata;
};
struct alignas(8) MetaQueuedFrameSet {
    uint64_t packet_id;
    uint32_t frame_type;
    uint8_t mode_index;
    uint8_t slot_index;
    uint16_t mode_sequence_id;
    std::array<MetaQueuedCameraFrame, 10> frames;
    uint8_t frame_count;
    std::array<std::byte, 7> padding;
};
struct MetaFrameSetRecycleInfo {
    uint64_t packet_id;
    uint32_t frame_type;
    uint32_t reserved;
};
static_assert(sizeof(MetaQueuedCameraFrame) == 88);
static_assert(offsetof(MetaQueuedCameraFrame, frame_type) == 12);
static_assert(offsetof(MetaQueuedCameraFrame, frame_tag) == 20);
static_assert(offsetof(MetaQueuedCameraFrame, exposure_seconds) == 24);
static_assert(offsetof(MetaQueuedCameraFrame, gain) == 32);
static_assert(offsetof(MetaQueuedCameraFrame, rolling_shutter_readout_seconds) == 40);
static_assert(offsetof(MetaQueuedCameraFrame, capture_tracking_ns) == 48);
static_assert(offsetof(MetaQueuedCameraFrame, capture_processing_ns) == 56);
static_assert(offsetof(MetaQueuedCameraFrame, arrival_processing_ns) == 64);
static_assert(offsetof(MetaQueuedFrameSet, mode_sequence_id) == 14);
static_assert(sizeof(MetaQueuedFrameSet) == 904);
static_assert(offsetof(MetaQueuedFrameSet, frames) == 16);
static_assert(offsetof(MetaQueuedFrameSet, frame_count) == 896);
static_assert(sizeof(MetaFrameSetRecycleInfo) == 16);

using MetaFrameSetQueue = ::android::hardware::MessageQueue<MetaQueuedFrameSet,
    ::android::hardware::kSynchronizedReadWrite>;
using MetaFrameSetRecycleQueue = ::android::hardware::MessageQueue<MetaFrameSetRecycleInfo,
    ::android::hardware::kSynchronizedReadWrite>;

// One stream/client only. The HIDL owner creates/exports the two descriptors
// and supplies the original notification configuration; existing counters
// must not be reset when mapping a descriptor from another process.
// The owner must keep this channel and its source alive until every lease is
// returned or PeerDisconnected has completed. Destruction is not a stop/return
// operation and deliberately never invokes pending release callbacks.
class MetaCameraQueue {
public:
    struct Publication {
        int status;
        // A committed record remains owned by the consumer even when wake
        // fails. The caller must never recycle/retry such a record itself.
        bool committed;
    };
    using Release = std::function<int()>;

    int Initialize(const MetaFrameSetQueue::Descriptor& frames,
                   const MetaFrameSetRecycleQueue::Descriptor& returns,
                   const meta::FmqConfig& publish_notification,
                   const meta::FmqConfig& recycle_notification);
    // Packet IDs must increase per type for the entire channel lifetime;
    // never reuse a transport ID after source reset or Stop/Start.
    Publication Publish(const MetaQueuedFrameSet& frame, Release release,
                        std::shared_ptr<void> retained_owner);
    // Nonblocking: call from the owning stream's return-event handler. A
    // successful read wakes the peer with the explicitly supplied read mask.
    int DrainReturned();
    int WaitReturned(int64_t timeout_ns);
    // Stop preserves all leases. Only the same FMQ owner may opt into a
    // bounded carry-over across a native camera restart.
    void Stop();
    int Start(size_t retained_limit = 0);
    // Call only after Binder death or the original consumer's acknowledged
    // stream teardown. Stop alone does not prove it no longer reads images.
    int PeerDisconnected();
    size_t Outstanding() const;
    bool EmptyAndWritable() const;
    int Fault() const;

private:
    using Key = std::pair<uint64_t, uint32_t>;
    struct Pending { Release release; std::shared_ptr<void> owner; };
    // All control calls must be serialized by the HIDL stream owner. Release
    // callbacks run outside mutex_ and may return pixels to the camera pool.
    mutable std::mutex mutex_;
    std::unique_ptr<MetaFrameSetQueue> frames_;
    std::unique_ptr<MetaFrameSetRecycleQueue> returns_;
    MetaFmqSignal signal_;
    MetaFmqSignal recycle_signal_;
    std::map<Key, Pending> pending_;
    std::map<uint32_t, uint64_t> last_ids_;
    int fault_ = 0;
    size_t releasing_ = 0;
    bool stopped_ = true;
    bool disconnected_ = false;
};
} // namespace vrx
