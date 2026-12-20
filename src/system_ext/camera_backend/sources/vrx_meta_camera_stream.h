#pragma once

#include "vrx_meta_image_buffer.h"

#include <atomic>
#include <condition_variable>
#include <deque>
#include <mutex>
#include <thread>

namespace vrx {

// Internal adapter delivery, NOT the unverified original CameraFrame ABI.
// Each eye must be returned once. Buffer ownership alone does not release its
// read lease; the pixels stay immutable until both eyes have been returned.
struct MetaStereoLease {
    uint32_t buffer_id;
    uint64_t generation;
    int32_t native_frame;
    uint64_t native_timestamp;
    std::array<MetaImageBufferRef, 2> buffers;
    QvrCameraMetadata native_metadata;
    QvrCameraClockSample native_clocks{};
};
using DeliverMetaStereo = void (*)(void*, const MetaStereoLease&) noexcept;

class MetaStereoFramePool {
public:
    static int Create(uint32_t width, uint32_t height, uint16_t format, uint32_t count,
                      std::unique_ptr<MetaStereoFramePool>& output);
    // Native input is copied while the QVR frame is acquired. No native pixels
    // escape this call. Callback runs without the pool mutex and may ReturnEye.
    int Publish(const QvrCameraFrame& frame, const QvrCameraLayout& layout,
                DeliverMetaStereo deliver, void* context);
    struct ColorLease { uint32_t id; uint64_t generation; };
    int WriteColor(const VrxYuv420 (&planes)[2], ColorLease& lease);
    int AcquireColor(std::array<const void*, 2>& windows, ColorLease& lease);
    int FinishColor(ColorLease lease, int status);
    int ReturnColor(ColorLease lease);
    int ReturnEye(uint32_t id, uint64_t generation, uint32_t eye);
    std::vector<MetaImageBufferRef> Buffers(uint32_t eye) const;
    std::vector<MetaImageBufferDescriptor> SharedBuffers(uint32_t eye) const;
    int ImageLayouts(std::array<MetaCameraImageLayout, 2>& output) const;
    size_t Outstanding() const;
    bool HasWritableSlot() const;
private:
    int Reserve(size_t& index, uint64_t& generation);
    int Finish(size_t index, int status);
    struct Slot {
        std::array<std::unique_ptr<MetaImageBuffer>, 2> images;
        uint64_t generation = 0;
        uint8_t pending_eyes = 0;
        bool writing = false;
    };
    MetaStereoFramePool() = default;
    mutable std::mutex mutex_;
    std::vector<Slot> slots_;
    uint64_t generation_ = 0;
    size_t next_ = 0;
    uint32_t width_ = 0;
    uint32_t height_ = 0;
};

// Service-owned continuous source for one enumerated Lenovo stereo stream.
// Start/Stop serialize source ownership. Returned Meta leases survive Stop;
// Start is strict unless the same FMQ owner reserves space for retained frames.
// Owner/context must outlive Stop, and must not be destroyed in its callback.
// The host still supplies physical camera binding, Meta clock/metadata and the
// original typed callback; this class does not register ICameraProvider.
class MetaStereoCapture {
public:
    explicit MetaStereoCapture(std::unique_ptr<MetaStereoFramePool> pool,
                               QvrCameraConnection connection = {});
    ~MetaStereoCapture();
    MetaStereoCapture(const MetaStereoCapture&) = delete;
    MetaStereoCapture& operator=(const MetaStereoCapture&) = delete;
    int Start(const std::string& native_name, DeliverMetaStereo deliver, void* context,
              size_t retained_limit = 0);
    int Stop();
    // Serialized on the acquisition thread. Timeout removes an unstarted
    // request; -EINPROGRESS means the native call was already executing and
    // its outcome must not be reported as either cancelled or applied.
    int SetNativeExposureAndGain(uint64_t exposure, int32_t gain, int timeout_ms = 1000);
    int ReadCalibration(QvrCameraCalibrationBatch& output, int timeout_ms = 1000);
    int ReturnEye(uint32_t id, uint64_t generation, uint32_t eye);
    std::vector<MetaImageBufferRef> Buffers(uint32_t eye) const;
    bool Running() const { return running_.load(std::memory_order_acquire); }
    bool IsCaptureThread() const noexcept;
    std::vector<MetaImageBufferDescriptor> SharedBuffers(uint32_t eye) const {
        return pool_ ? pool_->SharedBuffers(eye) : std::vector<MetaImageBufferDescriptor>{};
    }
    int LastError() const { return last_error_.load(std::memory_order_acquire); }
    uint64_t Backpressure() const { return backpressure_.load(std::memory_order_relaxed); }
private:
    static int Consume(void* context, const QvrCameraFrame& frame) noexcept;
    void Run() noexcept;
    struct Command;
    int Submit(const std::shared_ptr<Command>& command, int timeout_ms);
    bool ProcessCommands() noexcept;
    void CancelCommands(int error);
    std::unique_ptr<MetaStereoFramePool> pool_;
    std::unique_ptr<QvrCamera> camera_;
    QvrCameraConnection connection_;
    QvrCameraLayout layout_;
    std::string native_name_;
    DeliverMetaStereo deliver_ = nullptr;
    void* context_ = nullptr;
    std::mutex lifecycle_;
    std::mutex wait_mutex_;
    std::condition_variable wake_;
    std::mutex command_mutex_;
    std::deque<std::shared_ptr<Command>> commands_;
    uint64_t command_sequence_ = 0;
    std::atomic<bool> command_pending_{false};
    std::thread worker_;
    std::atomic<bool> stopping_{false};
    std::atomic<bool> running_{false};
    std::atomic<int> last_error_{0};
    std::atomic<uint64_t> backpressure_{0};
};
} // namespace vrx
