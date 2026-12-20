#include "vrx_meta_camera_queue.h"

#include <android/log.h>
#include <cerrno>
#include <new>

namespace vrx {
namespace {
constexpr char tag[] = "VrxMetaCameraQueue";

int ReleaseFrame(MetaCameraQueue::Release& release) noexcept {
    try { return release(); }
    catch (...) { return -EFAULT; }
}
} // namespace

int MetaCameraQueue::Initialize(const MetaFrameSetQueue::Descriptor& frames,
        const MetaFrameSetRecycleQueue::Descriptor& returns,
        const meta::FmqConfig& notification, const meta::FmqConfig& recycle_notification) {
    std::lock_guard lock(mutex_);
    if (frames_) return -EALREADY;
    if (!notification.read_notification || !recycle_notification.read_notification) return -EINVAL;
    auto frame_queue = std::make_unique<MetaFrameSetQueue>(frames, false);
    auto return_queue = std::make_unique<MetaFrameSetRecycleQueue>(returns, false);
    if (!frame_queue->isValid() || !return_queue->isValid() ||
            !frame_queue->getQuantumCount() ||
            return_queue->getQuantumCount() < frame_queue->getQuantumCount()) return -EINVAL;
    if (frame_queue->availableToRead() || return_queue->availableToRead()) return -EBUSY;
    // A consumer can retain a frame after reading it. Bound outstanding leases
    // by recycle capacity, not by forward-queue availableToWrite alone.
    const int result = signal_.Initialize(notification);
    if (result) return result;
    // Original CameraStream::prepareStream creates a SECOND EventFlag handle
    // for the recycle queue and returns its separate FmqConfig to the client.
    const int recycle_result = recycle_signal_.Initialize(recycle_notification);
    if (recycle_result) { signal_.Reset(); return recycle_result; }
    frames_ = std::move(frame_queue);
    returns_ = std::move(return_queue);
    stopped_ = false;
    __android_log_print(ANDROID_LOG_INFO, tag, "prepared frames=%zu returns=%zu",
                        frames_->getQuantumCount(), returns_->getQuantumCount());
    return 0;
}

MetaCameraQueue::Publication MetaCameraQueue::Publish(const MetaQueuedFrameSet& frame,
        Release release, std::shared_ptr<void> owner) {
    if (!release || !owner || !frame.frame_count || frame.frame_count > frame.frames.size() ||
            frame.frame_type <= 1) return {-EINVAL, false};
    bool any = false;
    for (size_t i = 0; i < frame.frame_count; ++i) {
        // Original returnFrameSetHal rejects INVALID(1) and skips
        // NOT_RECEIVED(0). Do not present either as a valid image.
        if (frame.frames[i].frame_type == 1) return {-EINVAL, false};
        any |= frame.frames[i].frame_type > 1;
    }
    if (!any) return {-ENODATA, false};
    std::lock_guard lock(mutex_);
    if (!frames_ || stopped_ || disconnected_) return {-ESHUTDOWN, false};
    if (fault_) return {fault_, false};
    if (pending_.size() >= returns_->getQuantumCount()) return {-EAGAIN, false};
    const Key key{frame.packet_id, frame.frame_type};
    if (pending_.count(key)) return {-EALREADY, false};
    auto previous = last_ids_.find(frame.frame_type);
    if (previous != last_ids_.end() && frame.packet_id <= previous->second)
        return {-ESTALE, false};
    // Allocate/retain before publishing: after write succeeds the original
    // consumer may immediately return the packet from another thread.
    bool new_type = false;
    try {
        // No allocation is permitted after committing the queue write: even
        // an allocation failure must not hide the fact the peer owns pixels.
        if (previous == last_ids_.end()) {
            previous = last_ids_.emplace(frame.frame_type, 0).first;
            new_type = true;
        }
        const auto [entry, inserted] = pending_.emplace(
            key, Pending{std::move(release), std::move(owner)});
        if (!inserted) return {-EALREADY, false};
        MetaQueuedFrameSet wire = frame;
        wire.padding.fill(std::byte{});
        for (size_t i = wire.frame_count; i < wire.frames.size(); ++i) wire.frames[i] = {};
        if (!frames_->write(&wire, 1)) {
            pending_.erase(entry);
            if (new_type) last_ids_.erase(previous);
            return {-EAGAIN, false};
        }
    } catch (const std::bad_alloc&) {
        if (new_type) last_ids_.erase(previous);
        return {-ENOMEM, false};
    }
    previous->second = frame.packet_id;
    const int result = signal_.Wake();
    if (result) {
        fault_ = result;
        stopped_ = true;
        __android_log_print(ANDROID_LOG_ERROR, tag,
            "publish committed, wake failed=%d packet=%llu type=%u; lease retained",
            result, static_cast<unsigned long long>(frame.packet_id), frame.frame_type);
    }
    return {result, true};
}

int MetaCameraQueue::DrainReturned() {
    int drained = 0;
    while (true) {
        Pending pending;
        int wake_result = 0;
        MetaFrameSetRecycleInfo info{};
        {
            std::lock_guard lock(mutex_);
            if (!returns_ || disconnected_) return drained ? drained : -ENOTCONN;
            if (!returns_->read(&info, 1)) return drained;
            wake_result = recycle_signal_.WakeRead();
            if (wake_result) { fault_ = wake_result; stopped_ = true; }
            const auto found = pending_.find(Key{info.packet_id, info.frame_type});
            if (info.reserved || found == pending_.end()) {
                // Never recycle another buffer to hide a stale, duplicate or
                // malformed acknowledgment. Leave all unmatched leases held.
                fault_ = -EPROTO;
                stopped_ = true;
                __android_log_print(ANDROID_LOG_ERROR, tag,
                    "invalid return packet=%llu type=%u reserved=%u outstanding=%zu",
                    static_cast<unsigned long long>(info.packet_id), info.frame_type,
                    info.reserved, pending_.size());
                return fault_;
            }
            pending = std::move(found->second);
            pending_.erase(found);
            ++releasing_;
        }
        const int released = ReleaseFrame(pending.release);
        const bool sample = info.packet_id <= 3 || info.packet_id % 120 == 0;
        __android_log_print(sample ? ANDROID_LOG_INFO : ANDROID_LOG_VERBOSE, tag,
            "recycle packet=%llu type=%u release=%d notification=%d",
            static_cast<unsigned long long>(info.packet_id), info.frame_type, released, wake_result);
        {
            std::lock_guard lock(mutex_);
            --releasing_;
            if (released) {
                fault_ = released;
                stopped_ = true;
                __android_log_print(ANDROID_LOG_ERROR, tag, "buffer return failed=%d", released);
                return released;
            }
        }
        if (wake_result) return wake_result;
        ++drained;
    }
}

void MetaCameraQueue::Stop() {
    std::lock_guard lock(mutex_);
    stopped_ = true;
}

int MetaCameraQueue::WaitReturned(int64_t timeout_ns) {
    {
        std::lock_guard lock(mutex_);
        if (!returns_ || disconnected_) return -ENOTCONN;
    }
    return recycle_signal_.WaitWrite(timeout_ns);
}

int MetaCameraQueue::Start(size_t retained_limit) {
    std::lock_guard lock(mutex_);
    if (!frames_ || disconnected_) return -ENOTCONN;
    if (fault_) return fault_;
    const size_t capacity = returns_->getQuantumCount();
    const size_t retained = pending_.size() + releasing_;
    // A v74 consumer can enter suspend while still owning every published
    // frame in the recycle queue. Those frames are legally returned after
    // resume, so occupancy may equal capacity. Do not release or erase them
    // here; Publish already applies backpressure until the consumer returns
    // at least one frame.
    if (retained > retained_limit || retained > capacity) return -EBUSY;
    if (retained) __android_log_print(ANDROID_LOG_INFO, tag,
        "resume preserving %zu frame sets pending=%zu releasing=%zu limit=%zu capacity=%zu",
        retained, pending_.size(), releasing_, retained_limit, capacity);
    stopped_ = false;
    return 0;
}

int MetaCameraQueue::PeerDisconnected() {
    std::map<Key, Pending> pending;
    {
        std::lock_guard lock(mutex_);
        if (disconnected_) return 0;
        disconnected_ = true;
        stopped_ = true;
        pending.swap(pending_);
    }
    int first_error = 0;
    for (auto& [key, lease] : pending) {
        const int result = ReleaseFrame(lease.release);
        if (!first_error && result) first_error = result;
    }
    __android_log_print(ANDROID_LOG_INFO, tag, "peer disconnected, released=%zu result=%d",
                        pending.size(), first_error);
    return first_error;
}

size_t MetaCameraQueue::Outstanding() const {
    std::lock_guard lock(mutex_);
    return pending_.size() + releasing_;
}

bool MetaCameraQueue::EmptyAndWritable() const {
    std::lock_guard lock(mutex_);
    return frames_ && returns_ && !stopped_ && !disconnected_ && !fault_ &&
           pending_.empty() && !releasing_ && frames_->availableToWrite() > 0;
}

int MetaCameraQueue::Fault() const {
    std::lock_guard lock(mutex_);
    return fault_;
}
} // namespace vrx
