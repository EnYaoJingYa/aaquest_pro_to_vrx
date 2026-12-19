#pragma once

#include <array>
#include <atomic>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <memory>

namespace vrx {

// MonoCameraOculus -> original CameraBase::onNewFrame -> CameraSystem.
// The counter at +16 is NOT a second timestamp. The original producer checks
// it against the preceding counter + 1, and passes +32 / 1000 to Syncboss.
struct MetaCameraFrame {
    uint32_t buffer_id;
    uint32_t stream_type;
    uint32_t reserved8;
    uint32_t logical_camera_id;
    uint64_t frame_sequence;
    int32_t field24;
    uint32_t reserved28;
    uint64_t timestamp_ns;
    uint64_t reserved40;
};
static_assert(sizeof(MetaCameraFrame) == 48 && alignof(MetaCameraFrame) == 8);
static_assert(offsetof(MetaCameraFrame, logical_camera_id) == 12);
static_assert(offsetof(MetaCameraFrame, frame_sequence) == 16);
static_assert(offsetof(MetaCameraFrame, timestamp_ns) == 32);

// Writable feedback from the original consumer, initially two zero words in
// the original mono producer. Physical exposure/gain semantics are not assumed.
struct MetaCameraFrameFeedback { std::array<double, 2> fields{}; };
static_assert(sizeof(MetaCameraFrameFeedback) == 16);
using MetaCameraFrameCallback = std::function<void(const MetaCameraFrame&, MetaCameraFrameFeedback&)>;

// Caller must supply the verified Meta-domain timestamp. No source clock is
// assumed merely because its number looks like nanoseconds. Mono's original
// constant fields are retained; no other stream format is advertised here.
int EncodeMetaMonoFrame(uint32_t buffer_id, uint32_t logical_camera_id,
                       uint64_t sequence, uint64_t meta_timestamp_ns,
                       MetaCameraFrame& output) noexcept;

// Verified prefix only. This is NOT a complete CameraBase object and must not
// be returned by the manager, used for StartCamera, or given a fake vtable.
// A full CameraBase adapter may put this prefix at offset zero. The original
// service installs the frame callback at +0x30 AFTER manager construction.
struct alignas(16) MetaCameraCallbackPrefix {
    const void* virtual_table = nullptr;
    std::atomic<uint8_t> started{0};
    std::array<std::byte, 7> gap9{};
    std::atomic<int64_t> start_time_ns{0};
    std::atomic<uint32_t> requested{0};
    std::atomic<uint32_t> delivered{0};
    std::atomic<uint32_t> returned{0};
    uint32_t gap24 = 0;
    uint32_t logical_camera_id = 0;
    uint32_t gap2c = 0;
    MetaCameraFrameCallback callback;
};
static_assert(offsetof(MetaCameraCallbackPrefix, delivered) == 0x1c);
static_assert(offsetof(MetaCameraCallbackPrefix, callback) == 0x30);
static_assert(sizeof(MetaCameraFrameCallback) == 48);
static_assert(sizeof(MetaCameraCallbackPrefix) == 0x60);

class OriginalMetaFrameDispatcher {
public:
    // Loads the original module from the host's actual linker namespace.
    // Callback objects must be installed/replaced while capture is stopped.
    static int Load(std::unique_ptr<OriginalMetaFrameDispatcher>& output);
    ~OriginalMetaFrameDispatcher();
    OriginalMetaFrameDispatcher(const OriginalMetaFrameDispatcher&) = delete;
    OriginalMetaFrameDispatcher& operator=(const OriginalMetaFrameDispatcher&) = delete;
    int Dispatch(MetaCameraCallbackPrefix& camera, const MetaCameraFrame& frame,
                 MetaCameraFrameFeedback& feedback) const;
private:
    OriginalMetaFrameDispatcher() = default;
    void* library_ = nullptr;
    void (*on_frame_)(void*, const MetaCameraFrame&, MetaCameraFrameFeedback&) = nullptr;
};

struct MetaStereoLease;
struct MetaCameraFrameStamp { uint64_t frame_sequence; uint64_t timestamp_ns; };
// Connect the real pool delivery to the original per-camera notification path.
// The host supplies verified sequence/clock mapping and retains the pool lease
// until the original consumer's return path returns BOTH eyes. This call never
// releases pixels merely because a frame callback has returned.
// entered_eyes is conservative if a callback throws; a caller must not recycle
// an eye that may have reached a consumer. Prefixes/context outlive capture.
int DispatchMetaStereoFrames(const OriginalMetaFrameDispatcher& dispatcher,
    const MetaStereoLease& lease, const std::array<MetaCameraCallbackPrefix*, 2>& cameras,
    const MetaCameraFrameStamp& mapped_stamp, std::array<MetaCameraFrameFeedback, 2>& feedback,
    uint8_t& entered_eyes);
} // namespace vrx
