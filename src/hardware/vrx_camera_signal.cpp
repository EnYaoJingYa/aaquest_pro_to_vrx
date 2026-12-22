#include "vrx_camera_signal.h"

#include <cerrno>
#include <cutils/ashmem.h>
#include <cutils/native_handle.h>
#include <sys/mman.h>
#include <unistd.h>

namespace vrx {
using vendor::oculus::hardware::sensors::V1_0::FmqConfig;

CameraWakeSignal::~CameraWakeSignal() { Reset(); }

bool CameraWakeSignal::Attach(const FmqConfig& config) {
    if (event_) return false;
    const auto* handle = config.event_handle.getNativeHandle();
    if (!handle || handle->numFds < 1 || handle->numInts < 0 || handle->data[0] < 0 ||
        !config.write_notification) {
        return false;
    }
    backing_ = config.event_handle;
    const auto* retained = backing_.getNativeHandle();
    if (!retained || retained->numFds < 1 || retained->data[0] < 0) {
        backing_ = {};
        return false;
    }
    if (android::hardware::EventFlag::createEventFlag(
            retained->data[0], 0, &event_) != 0 ||
        !event_) {
        Reset();
        return false;
    }
    write_mask_ = config.write_notification;
    return true;
}

int CameraWakeSignal::Wake() {
    return event_ ? event_->wake(write_mask_) : -ENOTCONN;
}

void CameraWakeSignal::Reset() {
    if (event_) android::hardware::EventFlag::deleteEventFlag(&event_);
    backing_ = {};
    write_mask_ = 0;
}

int MakeCameraRecycleSignal(FmqConfig& output) {
    constexpr size_t kSize = 4096;
    const int fd = ashmem_create_region("vrx-camera-recycle-event", kSize);
    if (fd < 0) return -errno;
    void* mapping = mmap(nullptr, kSize, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (mapping == MAP_FAILED) {
        const int error = -errno;
        close(fd);
        return error;
    }
    __atomic_store_n(static_cast<uint32_t*>(mapping), 0, __ATOMIC_RELEASE);
    if (munmap(mapping, kSize) != 0) {
        const int error = -errno;
        close(fd);
        return error;
    }
    native_handle_t* handle = native_handle_create(1, 0);
    if (!handle) {
        close(fd);
        return -ENOMEM;
    }
    handle->data[0] = fd;
    FmqConfig ready{};
    ready.event_handle.setTo(handle, true);
    // Original CameraStream::prepareStream constants at v74 RVA 0x2d838.
    ready.read_notification = 2;
    ready.write_notification = 1;
    output = ready;
    return 0;
}
}  // namespace vrx
