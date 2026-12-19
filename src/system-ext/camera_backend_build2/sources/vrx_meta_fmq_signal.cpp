#include "vrx_meta_fmq_signal.h"

#include <cerrno>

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
