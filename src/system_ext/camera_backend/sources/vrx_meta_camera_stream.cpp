#include "vrx_meta_camera_stream.h"

#include <algorithm>
#include <android/log.h>
#include <cerrno>
#include <chrono>
#include <limits>
#include <new>
#include <system_error>

namespace vrx {
namespace {
thread_local MetaStereoCapture* active_capture = nullptr;

// A lease describes one sensor sample. Reject a partial native pair before
// reserving Quest buffers. Invalid destinations and consumer errors stay fatal.
constexpr bool CompleteY8Pair(uint32_t width, uint32_t height, uint64_t bytes,
                              uint32_t eye_width, uint32_t eye_height, bool horizontal) {
    return width && height && width == uint64_t{eye_width} * (horizontal ? 2 : 1)
        && height == uint64_t{eye_height} * (horizontal ? 1 : 2)
        && bytes == uint64_t{width} * height;
}
static_assert(CompleteY8Pair(1280, 480, 614400, 640, 480, true));
static_assert(CompleteY8Pair(640, 960, 614400, 640, 480, false));
static_assert(!CompleteY8Pair(640, 480, 307200, 640, 480, true));
static_assert(!CompleteY8Pair(1280, 480, 614399, 640, 480, true));

// A stalled SDK can also return the same frame number forever. Arm only
// after real delivery, with a separate first-frame budget. While the peer owns
// all slots, the timer is held at zero. Allow for a 333 ms mux handover.
constexpr bool StalledReader(bool armed, int status, long long gap_ms) {
    return status == -EAGAIN && gap_ms >= (armed ? 450 : 3000);
}
}

int MetaStereoFramePool::Create(uint32_t width, uint32_t height, uint16_t format, uint32_t count,
                               std::unique_ptr<MetaStereoFramePool>& output) {
    if (count < 2 || count > 32) return -EINVAL;
    try {
        auto candidate = std::unique_ptr<MetaStereoFramePool>(new MetaStereoFramePool);
        candidate->width_ = width;
        candidate->height_ = height;
        candidate->slots_.resize(count);
        for (uint32_t id = 0; id < count; ++id) {
            for (auto& image : candidate->slots_[id].images) {
                const int result = format == 3 ? MetaImageBuffer::CreateColor(id, width, height, image)
                                               : MetaImageBuffer::Create(id, width, height, format, image);
                if (result != 0) return result;
            }
        }
        output = std::move(candidate);
        return 0;
    } catch (const std::bad_alloc&) {
        return -ENOMEM;
    }
}

int MetaStereoFramePool::ImageLayouts(std::array<MetaCameraImageLayout, 2>& output) const {
    std::lock_guard lock(mutex_);
    if (slots_.empty()) return -ENODATA;
    std::array<MetaCameraImageLayout, 2> layouts{};
    for (uint32_t eye = 0; eye < layouts.size(); ++eye) {
        for (size_t slot = 0; slot < slots_.size(); ++slot) {
            const auto& image = slots_[slot].images[eye];
            if (!image) return -EPROTO;
            const MetaCameraImageLayout layout{
                image->Width(), image->Height(), image->Stride(), image->Format()};
            if (slot && layout != layouts[eye]) return -EPROTO;
            layouts[eye] = layout;
        }
    }
    output = layouts;
    return 0;
}

int MetaStereoFramePool::Publish(const QvrCameraFrame& frame, const QvrCameraLayout& layout,
                                DeliverMetaStereo deliver, void* context) {
    if (!deliver || frame.number < 0 || !frame.timestamp) return -EINVAL;
    if (layout.format == "y8" && (layout.arrangement == "horizontal" || layout.arrangement == "vertical") &&
            !CompleteY8Pair(frame.width, frame.height, frame.pixels.size(), width_, height_,
                            layout.arrangement == "horizontal")) {
        __android_log_print(ANDROID_LOG_WARN, "VrxMetaCameraSource",
            "incomplete stereo sample frame=%d shape=%ux%u bytes=%zu expected_eye=%ux%u arrangement=%s",
            frame.number, frame.width, frame.height, frame.pixels.size(), width_, height_, layout.arrangement.c_str());
        return -EBADMSG;
    }
    size_t index;
    uint64_t generation;
    const int reserved = Reserve(index, generation);
    if (reserved) return reserved;
    auto& slot = slots_[index];
    QvrCameraCalibration dimensions{};
    dimensions.width = width_;
    dimensions.height = height_;
    const int copied = CopyQvrToMetaStereo(frame, layout, dimensions, *slot.images[0], *slot.images[1]);
    const int status = Finish(index, copied);
    if (status) {
        __android_log_print(ANDROID_LOG_ERROR, "VrxMetaCameraSource",
            "stereo buffer copy failed frame=%d index=%zu status=%d", frame.number, index, status);
        return status;
    }
    const MetaStereoLease delivery{static_cast<uint32_t>(index), generation, frame.number,
        frame.timestamp, {slot.images[0]->Original(), slot.images[1]->Original()}, frame.metadata, frame.clocks};
    deliver(context, delivery);
    return 0;
}

int MetaStereoFramePool::Reserve(size_t& index, uint64_t& generation) {
    std::lock_guard lock(mutex_);
    index = next_;
    for (size_t visited = 0; visited < slots_.size(); ++visited) {
        if (!slots_[index].writing && !slots_[index].pending_eyes) break;
        index = (index + 1) % slots_.size();
    }
    auto& slot = slots_[index];
    if (slot.writing || slot.pending_eyes) return -ENOBUFS;
    if (generation_ == std::numeric_limits<uint64_t>::max()) return -EOVERFLOW;
    slot.writing = true;
    generation = ++generation_;
    slot.generation = generation;
    next_ = (index + 1) % slots_.size();
    return 0;
}

int MetaStereoFramePool::Finish(size_t index, int status) {
    std::lock_guard lock(mutex_);
    auto& slot = slots_[index];
    slot.writing = false;
    if (!status) slot.pending_eyes = 3;
    return status;
}

int MetaStereoFramePool::WriteColor(const VrxYuv420 (&planes)[2], ColorLease& lease) {
    size_t index;
    uint64_t generation;
    const int reserved = Reserve(index, generation);
    if (reserved) return reserved;
    auto& images = slots_[index].images;
    const VrxYuv420 dst[2]{images[0]->ColorPlanes(), images[1]->ColorPlanes()};
    const int status = Finish(index, CopyYuvStereoParallel(planes, dst));
    if (!status) lease = {static_cast<uint32_t>(index), generation};
    return status;
}

int MetaStereoFramePool::AcquireColor(std::array<const void*, 2>& windows,
                                      ColorLease& lease) {
    size_t index;
    uint64_t generation;
    const int reserved = Reserve(index, generation);
    if (reserved) return reserved;
    for (size_t eye = 0; eye < windows.size(); ++eye) {
        windows[eye] = slots_[index].images[eye]->NativeWindowBuffer();
        if (!windows[eye]) {
            std::lock_guard lock(mutex_);
            slots_[index].writing = false;
            return -EPROTO;
        }
    }
    lease = {static_cast<uint32_t>(index), generation};
    return 0;
}

int MetaStereoFramePool::FinishColor(ColorLease lease, int status) {
    std::lock_guard lock(mutex_);
    if (lease.id >= slots_.size() || !lease.generation) return -EINVAL;
    auto& slot = slots_[lease.id];
    if (slot.generation != lease.generation) return -ESTALE;
    if (!slot.writing) return -EALREADY;
    slot.writing = false;
    if (!status) slot.pending_eyes = 3;
    return status;
}

int MetaStereoFramePool::ReturnColor(ColorLease lease) {
    std::lock_guard lock(mutex_);
    if (lease.id >= slots_.size() || !lease.generation) return -EINVAL;
    auto& slot = slots_[lease.id];
    if (slot.generation != lease.generation) return -ESTALE;
    if (slot.writing) return -EBUSY;
    if (slot.pending_eyes != 3) return -EALREADY;
    slot.pending_eyes = 0;
    return 0;
}

int MetaStereoFramePool::ReturnEye(uint32_t id, uint64_t generation, uint32_t eye) {
    std::lock_guard lock(mutex_);
    if (id >= slots_.size() || eye > 1 || !generation) return -EINVAL;
    auto& slot = slots_[id];
    if (slot.generation != generation) return -ESTALE;
    if (slot.writing) return -EBUSY;
    const uint8_t mask = uint8_t{1} << eye;
    if (!(slot.pending_eyes & mask)) return -EALREADY;
    slot.pending_eyes &= ~mask;
    return 0;
}

std::vector<MetaImageBufferRef> MetaStereoFramePool::Buffers(uint32_t eye) const {
    if (eye > 1) return {};
    std::vector<MetaImageBufferRef> result;
    result.reserve(slots_.size());
    for (const auto& slot : slots_) result.push_back(slot.images[eye]->Original());
    return result;
}

bool MetaStereoFramePool::HasWritableSlot() const {
    std::lock_guard lock(mutex_);
    return std::any_of(slots_.begin(), slots_.end(),
        [](const Slot& slot) { return !slot.writing && !slot.pending_eyes; });
}

size_t MetaStereoFramePool::Outstanding() const {
    std::lock_guard lock(mutex_);
    return std::count_if(slots_.begin(), slots_.end(),
        [](const Slot& slot) { return slot.writing || slot.pending_eyes; });
}

std::vector<MetaImageBufferDescriptor> MetaStereoFramePool::SharedBuffers(uint32_t eye) const {
    if (eye > 1) return {};
    std::lock_guard lock(mutex_);
    std::vector<MetaImageBufferDescriptor> result;
    result.reserve(slots_.size());
    for (const auto& slot : slots_) {
        const auto& image = slot.images[eye];
        result.push_back({image->Original(), image->SharedMetadataHandle(), image->GraphicsHandle()});
    }
    return result;
}

MetaStereoCapture::MetaStereoCapture(std::unique_ptr<MetaStereoFramePool> pool, QvrCameraConnection connection)
    : pool_(std::move(pool)), connection_(std::move(connection)) {}
MetaStereoCapture::~MetaStereoCapture() { Stop(); }

struct MetaStereoCapture::Command {
    enum class Kind { exposure, calibration };
    explicit Command(Kind value) : kind(value) {}
    Kind kind;
    uint64_t sequence = 0;
    uint64_t exposure = 0;
    int32_t gain = 0;
    int result = -EINPROGRESS;
    bool executing = false;
    bool complete = false;
    std::condition_variable done;
    QvrCameraCalibrationBatch calibration{};
};

bool MetaStereoCapture::IsCaptureThread() const noexcept { return active_capture == this; }

int MetaStereoCapture::Submit(const std::shared_ptr<Command>& command, int timeout_ms) {
    if (active_capture == this) return -EDEADLK;
    if (timeout_ms <= 0 || timeout_ms > 5000) return -EINVAL;
    std::unique_lock lock(command_mutex_);
    if (!running_ || stopping_) return -ENOTCONN;
    if (commands_.size() >= 16) return -EBUSY;
    if (command_sequence_ == std::numeric_limits<uint64_t>::max()) return -EOVERFLOW;
    command->sequence = ++command_sequence_;
    try { commands_.push_back(command); }
    catch (const std::bad_alloc&) { return -ENOMEM; }
    command_pending_ = true;
    wake_.notify_one();
    if (command->done.wait_for(lock, std::chrono::milliseconds(timeout_ms),
                              [&] { return command->complete; })) return command->result;
    if (!command->executing) {
        // The worker takes/removes commands under this same lock. Erasure
        // proves this request cannot be executed after the timeout reply.
        const auto found = std::find(commands_.begin(), commands_.end(), command);
        if (found != commands_.end()) commands_.erase(found);
        command_pending_ = !commands_.empty();
        __android_log_print(ANDROID_LOG_ERROR, "VrxMetaCameraCapture",
            "command=%llu timed out cancelled_before_execution=1",
            static_cast<unsigned long long>(command->sequence));
        return -ETIMEDOUT;
    }
    __android_log_print(ANDROID_LOG_ERROR, "VrxMetaCameraCapture",
        "command=%llu timed out native_call_in_progress=1 outcome=unverified",
        static_cast<unsigned long long>(command->sequence));
    return -EINPROGRESS;
}

int MetaStereoCapture::SetNativeExposureAndGain(uint64_t exposure, int32_t gain, int timeout_ms) {
    try {
        auto command = std::make_shared<Command>(Command::Kind::exposure);
        command->exposure = exposure;
        command->gain = gain;
        return Submit(command, timeout_ms);
    } catch (const std::bad_alloc&) { return -ENOMEM; }
}

int MetaStereoCapture::ReadCalibration(QvrCameraCalibrationBatch& output, int timeout_ms) {
    try {
        auto command = std::make_shared<Command>(Command::Kind::calibration);
        const int result = Submit(command, timeout_ms);
        if (!result) output = std::move(command->calibration);
        return result;
    } catch (const std::bad_alloc&) { return -ENOMEM; }
}

bool MetaStereoCapture::ProcessCommands() noexcept {
    // Bound work per iteration so a busy control client cannot starve frames.
    for (unsigned handled = 0; handled < 8; ++handled) {
        std::shared_ptr<Command> command;
        {
            std::lock_guard lock(command_mutex_);
            if (stopping_ || commands_.empty()) return !stopping_;
            command = commands_.front();
            commands_.pop_front();
            command_pending_ = !commands_.empty();
            command->executing = true;
        }
        int result;
        try {
            result = command->kind == Command::Kind::exposure
                ? camera_->SetNativeExposureAndGain(command->exposure, command->gain)
                : camera_->ReadCalibration(command->calibration);
        } catch (const std::bad_alloc&) { result = -ENOMEM; }
        catch (...) { result = -EFAULT; }
        __android_log_print(result ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO, "VrxMetaCameraCapture",
            "stream=%s command=%llu operation=%s result=%d",
            native_name_.c_str(), static_cast<unsigned long long>(command->sequence),
            command->kind == Command::Kind::exposure ? "native_exposure_gain" : "read_calibration", result);
        const bool failed_control = result && command->kind == Command::Kind::exposure;
        if (failed_control) last_error_.store(result, std::memory_order_release);
        {
            std::lock_guard lock(command_mutex_);
            command->result = result;
            command->executing = false;
            command->complete = true;
            command->done.notify_all();
        }
        // Do not publish more images as though a rejected control succeeded.
        if (failed_control) return false;
    }
    return true;
}

void MetaStereoCapture::CancelCommands(int error) {
    std::lock_guard lock(command_mutex_);
    for (const auto& command : commands_) {
        command->result = error;
        command->complete = true;
        command->done.notify_all();
    }
    commands_.clear();
    command_pending_ = false;
}

int MetaStereoCapture::Start(const std::string& native_name, DeliverMetaStereo deliver, void* context,
                             size_t retained_limit) {
    if (active_capture == this) return -EDEADLK;
    std::lock_guard lock(lifecycle_);
    if (!pool_ || !deliver || native_name.empty()) return -EINVAL;
    if (worker_.joinable() || camera_) return -EALREADY;
    if (pool_->Outstanding() > retained_limit) return -EBUSY;
    try {
        auto camera = std::make_unique<QvrCamera>();
        int result = camera->Connect(connection_);
        if (result == 0) result = camera->Start(native_name);
        // The start request and the SDK capture-ready state are distinct.
        // Read the layout only after the native service has started the stream.
        if (result == 0) result = camera->WaitForStart();
        if (result == 0) result = camera->GetLayout(layout_);
        if (result == 0 && (layout_.format != "y8" ||
            (layout_.arrangement != "horizontal" && layout_.arrangement != "vertical"))) result = -ENOTSUP;
        if (result != 0) {
            // QvrCamera owns detach/client cleanup even when setup is partial.
            last_error_.store(result, std::memory_order_release);
            return result;
        }
        camera_ = std::move(camera);
        native_name_ = native_name;
        deliver_ = deliver;
        context_ = context;
        stopping_.store(false, std::memory_order_release);
        last_error_.store(0, std::memory_order_release);
        backpressure_.store(0, std::memory_order_relaxed);
        running_.store(true, std::memory_order_release);
        worker_ = std::thread(&MetaStereoCapture::Run, this);
        return 0;
    } catch (const std::system_error& failure) {
        const int error = failure.code().value();
        last_error_.store(error > 0 ? -error : -EIO, std::memory_order_release);
    } catch (const std::bad_alloc&) {
        last_error_.store(-ENOMEM, std::memory_order_release);
    }
    running_.store(false, std::memory_order_release);
    CancelCommands(LastError() ? LastError() : -ESHUTDOWN);
    camera_.reset();
    deliver_ = nullptr;
    context_ = nullptr;
    return LastError();
}

int MetaStereoCapture::Consume(void* context, const QvrCameraFrame& frame) noexcept {
    auto& capture = *static_cast<MetaStereoCapture*>(context);
    if (capture.stopping_.load(std::memory_order_acquire)) return -ESHUTDOWN;
    return capture.pool_->Publish(frame, capture.layout_, capture.deliver_, capture.context_);
}

void MetaStereoCapture::Run() noexcept {
    active_capture = this;
    bool source_ready = false;
    using Clock = std::chrono::steady_clock;
    auto last_progress = Clock::now();
    bool delivered = false;
    while (!stopping_.load(std::memory_order_acquire)) {
        // The SDK exposure setter requires an allocated native frame ring.
        // A successful real frame acquisition establishes it; merely calling
        // Start does not. Do not busy-spin control requests during startup.
        if (source_ready && (!ProcessCommands() || stopping_)) break;
        // Avoid holding a shared QVR lease when the peer owns every buffer.
        // Reserve still checks the slot under lock. Resume on the latest real
        // frame after a return, without advancing the sensor watermark.
        const bool writable = pool_->HasWritableSlot();
        int result = writable ? camera_->ReadLatest(Consume, this) : -ENOBUFS;
        const auto now = Clock::now();
        if (result == 0) delivered = true;
        if (result == 0 || result == -ENOBUFS) last_progress = now;
        if (StalledReader(delivered, result,
                std::chrono::duration_cast<std::chrono::milliseconds>(now - last_progress).count())) {
            __android_log_print(ANDROID_LOG_WARN, "VrxMetaCameraSource",
                "native tracking stage=%s stream=%s", delivered ? "no-progress" : "no-first-frame",
                native_name_.c_str());
            result = -EIO;
        }
        if (writable && (result == 0 || result == -ENOBUFS)) source_ready = true;
        if (result == -ENOBUFS) backpressure_.fetch_add(1, std::memory_order_relaxed);
        if (result != 0 && result != -EAGAIN && result != -ENOBUFS) {
            if (!stopping_.load(std::memory_order_acquire)) {
                __android_log_print(ANDROID_LOG_ERROR, "VrxMetaCameraSource",
                    "native read stopped stream=%s result=%d", native_name_.c_str(), result);
                last_error_.store(result, std::memory_order_release);
            }
            break;
        }
        std::unique_lock lock(wait_mutex_);
        wake_.wait_for(lock, std::chrono::milliseconds(2),
            [this, source_ready] {
                return stopping_.load(std::memory_order_acquire) || (source_ready && command_pending_.load());
            });
    }
    running_.store(false, std::memory_order_release);
    CancelCommands(LastError() ? LastError() : -ESHUTDOWN);
    active_capture = nullptr;
}

int MetaStereoCapture::Stop() {
    if (active_capture == this) {
        stopping_.store(true, std::memory_order_release);
        wake_.notify_all();
        return -EDEADLK; // Owner must join outside its own callback.
    }
    std::lock_guard lock(lifecycle_);
    stopping_.store(true, std::memory_order_release);
    wake_.notify_all();
    if (worker_.joinable()) worker_.join();
    CancelCommands(-ESHUTDOWN);
    const int stopped = camera_ ? camera_->Stop() : 0;
    camera_.reset();
    deliver_ = nullptr;
    context_ = nullptr;
    running_.store(false, std::memory_order_release);
    if (stopped != 0) last_error_.store(stopped, std::memory_order_release);
    return stopped;
}

int MetaStereoCapture::ReturnEye(uint32_t id, uint64_t generation, uint32_t eye) {
    return pool_ ? pool_->ReturnEye(id, generation, eye) : -EINVAL;
}

std::vector<MetaImageBufferRef> MetaStereoCapture::Buffers(uint32_t eye) const {
    return pool_ ? pool_->Buffers(eye) : std::vector<MetaImageBufferRef>{};
}
} // namespace vrx
