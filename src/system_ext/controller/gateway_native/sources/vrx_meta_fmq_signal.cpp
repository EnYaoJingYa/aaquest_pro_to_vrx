#include "vrx_meta_fmq_signal.h"

#include <cerrno>
#include <climits>
#include <linux/futex.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <unistd.h>

namespace vrx {
MetaFmqSignal::~MetaFmqSignal() { Reset(); }

int MetaFmqSignal::Initialize(const meta::FmqConfig& config) {
    if (event_) return -EALREADY;
    const auto handle = config.event_handle.getNativeHandle();
    if (!handle || handle->numFds < 1 || handle->numInts < 0 || handle->data[0] < 0 ||
            config.write_notification == 0) return -EINVAL;
    // hidl_handle copies/clones the native handle. Retain it until the EventFlag
    // mapping has been released, including when the incoming Binder parcel dies.
    backing_ = config.event_handle;
    const auto retained = backing_.getNativeHandle();
    if (!retained || retained->numFds < 1 || retained->data[0] < 0) {
        backing_ = {};
        return -ENOMEM;
    }
    const int result = ::android::hardware::EventFlag::createEventFlag(
        retained->data[0], 0, &event_);
    if (result != 0) {
        Reset();
        return result;
    }
    write_notification_ = config.write_notification;
    read_notification_ = config.read_notification;
    return 0;
}

int MetaFmqSignal::Wake() {
    return event_ ? event_->wake(write_notification_) : -ENOTCONN;
}

// The donor EventFlag::wake has already ORed in the write mask, even
// when its futex syscall fails. A second wake() elides the syscall then;
// clearing or re-publishing the word here could race a successful reader.
// Borrow the retained fd (offset zero as in Initialize) on this error path
// only. The caller holds the stream alive and serializes Push and teardown.
int MetaFmqSignal::RetryPendingWriteWake(const std::atomic<bool>& dead) {
    if (dead.load()) return -ECANCELED;
    const auto handle = backing_.getNativeHandle();
    if (!event_ || !write_notification_ || !handle || handle->numFds < 1 ||
            handle->data[0] < 0) return -ENOTCONN;
    constexpr auto size = sizeof(uint32_t);
    void* const view = mmap(nullptr, size, PROT_READ, MAP_SHARED, handle->data[0], 0);
    if (view == MAP_FAILED) return -errno;
    const auto word = static_cast<const uint32_t*>(view);
    const uint32_t pending = __atomic_load_n(word, __ATOMIC_ACQUIRE) & write_notification_;
    int status = 0;
    if (dead.load()) {
        status = -ECANCELED;
    } else if (pending && syscall(SYS_futex, view, FUTEX_WAKE_BITSET, INT_MAX,
                                  nullptr, nullptr, pending) < 0) {
        status = -errno;
    }
    // A zero waiter count is valid: a future reader will see the pending
    // bit. If a reader cleared it meanwhile we never restore a stale bit.
    if (munmap(view, size) != 0 && !status) status = -errno;
    return status;
}

int MetaFmqSignal::WakeRead() {
    if (!event_) return -ENOTCONN;
    return read_notification_ ? event_->wake(read_notification_) : -EINVAL;
}

int MetaFmqSignal::WaitWrite(int64_t timeout_ns) {
    if (!event_) return -ENOTCONN;
    if (timeout_ns <= 0) return -EINVAL;
    uint32_t state = 0;
    return event_->wait(write_notification_, &state, timeout_ns);
}

void MetaFmqSignal::Reset() {
    if (event_) ::android::hardware::EventFlag::deleteEventFlag(&event_);
    backing_ = {};
    write_notification_ = 0;
    read_notification_ = 0;
}
} // namespace vrx
