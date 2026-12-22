#include "vrx_qvr_camera.h"

#include <dlfcn.h>
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

namespace vrx::qvr {
namespace {
uint64_t monotonic_ms() {
    timespec now{};
    if (clock_gettime(CLOCK_MONOTONIC, &now) != 0) return 0;
    return uint64_t(now.tv_sec) * 1000u + uint64_t(now.tv_nsec) / 1000000u;
}
}  // namespace

Camera::~Camera() {
    Stop();
    if (client_ && client_ops_ && client_ops_->destroy) client_ops_->destroy(client_);
    if (library_) dlclose(library_);
}

int Camera::Connect(const char* library) {
    if (client_) return -EALREADY;
    if (!library || !*library) return -EINVAL;
    void* loaded = dlopen(library, RTLD_NOW | RTLD_LOCAL);
    if (!loaded) {
        const char* error = dlerror();
        fprintf(stderr, "dlopen %s failed: %s\n", library, error ? error : "unknown");
        return -ENOENT;
    }
    using GetClient = const Interface<ClientOps>* (*)();
    using GetDevice = const Interface<DeviceOps>* (*)();
    auto get_client = reinterpret_cast<GetClient>(
        dlsym(loaded, "getQvrCameraClientInstance"));
    auto get_device = reinterpret_cast<GetDevice>(
        dlsym(loaded, "getQvrCameraDeviceInstance"));
    const auto* client_api = get_client ? get_client() : nullptr;
    const auto* device_api = get_device ? get_device() : nullptr;
    if (!client_api || client_api->version != kClientApiVersion || !client_api->ops ||
        !device_api || device_api->version != kDeviceApiVersion || !device_api->ops) {
        dlclose(loaded);
        return -EPROTONOSUPPORT;
    }
    const auto* c = client_api->ops;
    const auto* d = device_api->ops;
    if (!c->create || !c->destroy || !c->attach || !c->enumerate || !valid_device_ops(d)) {
        dlclose(loaded);
        return -EPROTONOSUPPORT;
    }
    void* client = c->create();
    if (!client) {
        dlclose(loaded);
        return -ENOTCONN;
    }
    library_ = loaded;
    client_ops_ = c;
    device_ops_ = d;
    client_ = client;
    return 0;
}

int Camera::List(CameraList& output) {
    output = {};
    if (!client_) return -ENOTCONN;
    if (device_) return -EBUSY;
    uint32_t available = 0;
    int status = client_ops_->enumerate(client_, 0, &available, nullptr);
    if (status || !available || available > kMaximumCameras) {
        return status ? status : (available ? -EOVERFLOW : -ENODEV);
    }
    NativeCameraProperties records[kMaximumCameras]{};
    uint32_t written = available;
    status = client_ops_->enumerate(client_, available, &written, records);
    if (status || !written || written > available) {
        return status ? status : (written ? -EOVERFLOW : -ENODEV);
    }
    for (uint32_t i = 0; i < written; ++i) {
        const auto* begin = records[i].name;
        const auto* end = static_cast<const char*>(memchr(begin, '\0', sizeof(records[i].name)));
        if (!end || end == begin) return -EPROTO;
        memcpy(output.names[i], begin, size_t(end - begin) + 1);
    }
    output.count = written;
    return 0;
}

int Camera::Start(const char* name) {
    if (!client_ || !name || !*name) return -EINVAL;
    if (device_) return -EBUSY;
    CameraList list;
    int status = List(list);
    if (status) return status;
    bool found = false;
    for (uint32_t i = 0; i < list.count; ++i) found |= strcmp(list.names[i], name) == 0;
    if (!found) return -ENODEV;
    void* attached = client_ops_->attach(client_, name);
    if (!attached) return -ENODEV;
    status = device_ops_->start(attached);
    if (status) {
        device_ops_->detach(attached);
        return status;
    }
    device_ = attached;
    last_frame_ = -1;
    return 0;
}

int Camera::CaptureStatus() {
    if (!device_) return -ENOTCONN;
    uint32_t state = 0;
    const int status = device_ops_->state(device_, &state);
    if (status) return status;
    switch (static_cast<CameraState>(state)) {
    case CameraState::started: return 0;
    case CameraState::initializing:
    case CameraState::ready:
    case CameraState::starting: return -EAGAIN;
    case CameraState::disconnected: return -ENOTCONN;
    case CameraState::stopping: return -ESHUTDOWN;
    case CameraState::error: return -EIO;
    default: return -EPROTO;
    }
}

int Camera::WaitForStart(int timeout_ms) {
    const uint64_t deadline = monotonic_ms() + uint64_t(timeout_ms);
    int status = CaptureStatus();
    while (status == -EAGAIN) {
        if (monotonic_ms() >= deadline) return -ETIMEDOUT;
        usleep(10000);
        status = CaptureStatus();
    }
    return status;
}

int Camera::Layout(char format[64], char arrangement[64]) {
    if (!device_) return -ENOTCONN;
    memset(format, 0, 64);
    memset(arrangement, 0, 64);
    const auto read = [this](const char* key, char* output) {
        uint32_t length = 64;
        char buffer[64]{};
        const int status = device_ops_->get_parameter(device_, key, &length, buffer);
        if (status) return status;
        if (!length || length > sizeof(buffer) || !memchr(buffer, '\0', sizeof(buffer)))
            return -EPROTO;
        memcpy(output, buffer, length);
        output[63] = '\0';
        return 0;
    };
    const int first = read("qvrcamdevice_frame_format", format);
    return first ? first : read("qvrcamdevice_image_arrangement", arrangement);
}

int Camera::Acquire(NativeFrame& frame, int32_t& number) {
    if (!device_) return -ENOTCONN;
    const int state = CaptureStatus();
    if (state) return state;
    int32_t current = -1;
    int status = device_ops_->current_frame(device_, &current);
    if (status) return status;
    if (current < 0 || current == last_frame_) return -EAGAIN;
    number = current;
    frame = {};
    status = device_ops_->get_frame(device_, &number, kNonblockingFrame,
                                    kAcceptNewerFrame, &frame);
    if (status) return status;
    if (frame.number != number || number < 0) {
        device_ops_->release_frame(device_, number);
        return -EPROTO;
    }
    return 0;
}

int Camera::Release(int32_t number) {
    if (!device_ || number < 0) return -EINVAL;
    const int status = device_ops_->release_frame(device_, number);
    if (!status) last_frame_ = number;
    return status;
}

int Camera::Stop() {
    if (!device_) return 0;
    const int stopped = device_ops_->stop(device_);
    device_ops_->detach(device_);
    device_ = nullptr;
    last_frame_ = -1;
    return stopped;
}
}  // namespace vrx::qvr
