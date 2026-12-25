#include "vrx_qvr_camera.h"

#include <array>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <limits>
#include <pthread.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

namespace vrx::qvr {
namespace {
// S1154 releases shared tracking resources on a sibling stop. Read and map
// operations share the lease; stopping either native pair is exclusive.
pthread_rwlock_t tracking_leases = PTHREAD_RWLOCK_INITIALIZER;

struct ReadLock {
    ReadLock() { pthread_rwlock_rdlock(&tracking_leases); }
    ~ReadLock() { pthread_rwlock_unlock(&tracking_leases); }
    ReadLock(const ReadLock&) = delete;
    ReadLock& operator=(const ReadLock&) = delete;
};

struct WriteLock {
    WriteLock() { pthread_rwlock_wrlock(&tracking_leases); }
    ~WriteLock() { pthread_rwlock_unlock(&tracking_leases); }
    WriteLock(const WriteLock&) = delete;
    WriteLock& operator=(const WriteLock&) = delete;
};

struct MutexLock {
    explicit MutexLock(pthread_mutex_t& mutex) : mutex_(mutex) { pthread_mutex_lock(&mutex_); }
    ~MutexLock() { pthread_mutex_unlock(&mutex_); }
    MutexLock(const MutexLock&) = delete;
    MutexLock& operator=(const MutexLock&) = delete;

private:
    pthread_mutex_t& mutex_;
};

uint64_t monotonic_ms() {
    timespec now{};
    if (clock_gettime(CLOCK_MONOTONIC, &now) != 0) return 0;
    return uint64_t(now.tv_sec) * 1000u + uint64_t(now.tv_nsec) / 1000000u;
}

int ReadClock(clockid_t id, uint64_t& value) {
    timespec now{};
    if (clock_gettime(id, &now) != 0) return -errno;
    value = uint64_t(now.tv_sec) * 1000000000u + uint64_t(now.tv_nsec);
    return 0;
}

template <class T>
T AtomicLoad(const std::byte* address) {
    return __atomic_load_n(reinterpret_cast<const T*>(address), __ATOMIC_ACQUIRE);
}

TrackingChildFrame ReadChild(const std::byte* record) {
    return {
        AtomicLoad<int32_t>(record + 0x000),
        AtomicLoad<int32_t>(record + 0x004),
        AtomicLoad<uint64_t>(record + 0x010),
        AtomicLoad<uint8_t>(record + 0x01c),
        AtomicLoad<uint64_t>(record + 0x180),
        AtomicLoad<int32_t>(record + 0x188),
        AtomicLoad<int32_t>(record + 0x1a8),
        AtomicLoad<int64_t>(record + 0x198),
        AtomicLoad<int64_t>(record + 0x1a0),
    };
}

int TrackingReadStatus(int raw, bool stereo) {
    return stereo && raw == -EINVAL ? -EIO : raw;
}
}  // namespace

Camera::~Camera() {
    Stop();
    if (client_ && client_ops_ && client_ops_->destroy) client_ops_->destroy(client_);
    if (library_) dlclose(library_);
    pthread_mutex_destroy(&io_mutex_);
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
    WriteLock leases;
    // The pinned S1154 qvrcameratest attaches a named camera directly. The
    // camera client has no live enumeration context before the first attach;
    // calling EnumerateCameras here makes qvrd_vndr log "unknown command 0".
    // AttachCamera performs the authoritative name lookup in qvrd_vndr and
    // returns NULL when the requested camera does not exist.
    void* attached = client_ops_->attach(client_, name);
    if (!attached) return -ENODEV;
    int status = device_ops_->start(attached);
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
    int status = 0;
    while (true) {
        {
            ReadLock leases;
            status = CaptureStatus();
        }
        if (status != -EAGAIN) return status;
        if (monotonic_ms() >= deadline) return -ETIMEDOUT;
        usleep(10000);
    }
}

int Camera::Layout(char format[64], char arrangement[64]) {
    if (!device_) return -ENOTCONN;
    ReadLock leases;
    MutexLock io(io_mutex_);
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
    ReadLock leases;
    MutexLock io(io_mutex_);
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

int Camera::MapTrackingRings() {
    if (ring_count_ != 2 || !client_ || !device_) return -ENOTSUP;
    for (size_t eye = 0; eye < 2; ++eye) {
        auto& ring = rings_[eye];
        if (ring.mapping) continue;
        // QVRCameraClientImpl inherits QVRClientImpl at offset zero. The
        // pinned vendor client exposes the ring-layout slot at vtable+0xa0.
        constexpr char symbol[] =
            "_ZN13QVRClientImpl30GetRingBufferLayoutFromServiceE15qvr_ring_buf_id"
            "P29qvrservice_ring_buffer_desc_t";
        void* target = dlsym(library_, symbol);
        if (!target) return -EPROTONOSUPPORT;
        const auto* vtable = *static_cast<const uintptr_t* const*>(client_);
        if (!vtable || vtable[0xa0 / sizeof(uintptr_t)] !=
                            reinterpret_cast<uintptr_t>(target)) {
            return -EPROTONOSUPPORT;
        }
        using ReadRingLayout = int (*)(void*, uint32_t, RingDescriptor*);
        const auto read = reinterpret_cast<ReadRingLayout>(target);
        RingDescriptor desc{};
        desc.fd = -1;
        int status = read(client_, ring_ids_[eye], &desc);
        if (status) {
            if (desc.fd >= 0) close(desc.fd);
            return status;
        }
        if (desc.fd < 0) return -ENODATA;
        void* mapping = MAP_FAILED;
        int map_error = -EPROTO;
        if (desc.stride == kTrackingFrameBytes && desc.count && desc.count <= kTrackingRingCountLimit &&
            desc.entries_offset % alignof(uint64_t) == 0 &&
            desc.entries_offset <= desc.size &&
            desc.count <= (desc.size - desc.entries_offset) / desc.stride) {
            struct stat info {};
            if (fstat(desc.fd, &info) == 0 && (!info.st_size || info.st_size >= desc.size)) {
                mapping = mmap(nullptr, desc.size, PROT_READ, MAP_SHARED, desc.fd, 0);
                if (mapping == MAP_FAILED) map_error = -errno;
            }
        }
        close(desc.fd);
        if (mapping == MAP_FAILED) return map_error;
        ring = {mapping, desc.size, desc.entries_offset, desc.count};
    }
    return 0;
}

void Camera::CloseTrackingRings() {
    for (auto& ring : rings_) {
        if (ring.mapping) munmap(ring.mapping, ring.size);
        ring = {};
    }
    ring_count_ = 0;
    ring_ids_[0] = ring_ids_[1] = 0;
}

int Camera::OpenTrackingRings(const char* stream_name) {
    if (!device_ || !stream_name) return -EINVAL;
    if (ring_count_) return -EALREADY;
    if (strcmp(stream_name, "tracking") == 0) {
        ring_ids_[0] = 0x33;
        ring_ids_[1] = 0x37;
    } else if (strcmp(stream_name, "ctrl-tracking") == 0) {
        ring_ids_[0] = 0x32;
        ring_ids_[1] = 0x36;
    } else if (strcmp(stream_name, "rgb") == 0) {
        ring_ids_[0] = 0x34;
        ring_ids_[1] = 0x35;
    } else {
        return -ENOTSUP;
    }
    ring_count_ = 2;
    ReadLock leases;
    MutexLock io(io_mutex_);
    const int status = MapTrackingRings();
    if (status) CloseTrackingRings();
    return status;
}

int Camera::ReadDetailed(ConsumeDetailedFrame consume, void* context) {
    if (!device_ || !consume) return -EINVAL;
    if (ring_count_ != 2) return -ENOTSUP;
    ReadLock leases;
    MutexLock io(io_mutex_);
    int status = CaptureStatus();
    if (status) return TrackingReadStatus(status, true);
    int32_t current = -1;
    status = device_ops_->current_frame(device_, &current);
    if (status == -5 && current == -1) return -EAGAIN;
    if (status) return TrackingReadStatus(status, true);
    if (current < 0 || current == last_frame_) return -EAGAIN;

    FrameDetails details{};
    NativeFrame native{};
    int32_t number = current;
    ReadClock(CLOCK_MONOTONIC, details.monotonic_before_ns);
    const int acquired =
        device_ops_->get_frame(device_, &number, kNonblockingFrame, kAcceptNewerFrame, &native);
    ReadClock(CLOCK_MONOTONIC, details.monotonic_after_ns);
    ReadClock(CLOCK_BOOTTIME, details.boottime_after_ns);
    ReadClock(CLOCK_MONOTONIC, details.monotonic_after_boottime_ns);
    if (acquired) return TrackingReadStatus(acquired, true);

    const auto reject = [this, number](int error) {
        const int released = device_ops_->release_frame(device_, number);
        if (!released) last_frame_ = number;
        return released ? released : error;
    };
    if (native.number != number || number < 0 || !native.timestamp || !native.pixels ||
        !native.byte_count || !native.width || !native.height) {
        return reject(-EPROTO);
    }
    Timing timing{};
    status = decode_timing(native.timestamp, native.exposure_metadata, &timing);
    if (status) return reject(status);
    const int32_t primary_iso = decode_primary_iso(native);
    if (primary_iso <= 0) return reject(-ENODATA);

    // S1154 QVRCameraDeviceClient keeps the mode-0 parent record array at
    // +0x1e18 and its count at +0x31ac in the pinned vendor client.
    const auto* object = static_cast<const std::byte*>(device_);
    const std::byte* frames = nullptr;
    uint32_t frame_count = 0;
    memcpy(&frames, object + 0x1e18, sizeof(frames));
    memcpy(&frame_count, object + 0x31ac, sizeof(frame_count));
    if (!frames || !frame_count || frame_count > kTrackingRingCountLimit) return reject(-ENODATA);
    const std::byte* parent =
        frames + (static_cast<uint32_t>(number) % frame_count) * kTrackingFrameBytes;
    if (AtomicLoad<int32_t>(parent + 0x04) != number ||
        AtomicLoad<uint64_t>(parent + 0x10) != native.timestamp ||
        AtomicLoad<uint32_t>(parent + 0x34) != 2) {
        return reject(-ESTALE);
    }
    const uint32_t first_slot = AtomicLoad<uint32_t>(parent + 0x38);
    const uint32_t second_slot = AtomicLoad<uint32_t>(parent + 0x3c);
    if (first_slot >= rings_[0].count || second_slot >= rings_[1].count) return reject(-EPROTO);
    const std::byte* first_record =
        static_cast<const std::byte*>(rings_[0].mapping) + rings_[0].entries_offset +
        first_slot * kTrackingFrameBytes;
    const std::byte* second_record =
        static_cast<const std::byte*>(rings_[1].mapping) + rings_[1].entries_offset +
        second_slot * kTrackingFrameBytes;
    const TrackingChildFrame primary = ReadChild(first_record);
    const TrackingChildFrame secondary = ReadChild(second_record);
    if (primary.pending || secondary.pending || primary.number != number || secondary.number < 0 ||
        primary.slot != static_cast<int32_t>(first_slot) ||
        secondary.slot != static_cast<int32_t>(second_slot) ||
        primary.peer != secondary.number || secondary.peer != primary.number ||
        primary.timestamp != native.timestamp || !secondary.timestamp ||
        primary.exposure_ns != timing.duration_ns || primary.iso != primary_iso ||
        !secondary.exposure_ns ||
        secondary.exposure_ns > std::numeric_limits<uint32_t>::max() ||
        secondary.iso <= 0 ||
        !(primary == ReadChild(first_record)) || !(secondary == ReadChild(second_record))) {
        return reject(-ESTALE);
    }

    details.number = number;
    details.timestamp_ns = native.timestamp;
    details.width = native.width;
    details.height = native.height;
    details.byte_count = native.byte_count;
    details.pixels = native.pixels;
    details.exposure_duration_ns = timing.duration_ns;
    details.primary_iso = primary_iso;
    details.secondary_timestamp_ns = secondary.timestamp;
    details.secondary_exposure_ns = secondary.exposure_ns;
    details.secondary_iso = secondary.iso;
    // Match the original GetFrameParamNum(0/1) readout path. A missing
    // extension is tolerated as no readout, while a reported nonzero skew is
    // rejected by the consumer for the OV7251 global shutter.
    if (device_ops_->get_frame_parameter) {
        uint32_t frame = static_cast<uint32_t>(number);
        int64_t sensor_skew = 0;
        int64_t output_skew = 0;
        int readout = device_ops_->get_frame_parameter(
            device_, &frame, 0, sizeof(sensor_skew), &sensor_skew);
        if (!readout) {
            readout = device_ops_->get_frame_parameter(
                device_, &frame, 1, sizeof(output_skew), &output_skew);
        }
        if (!readout) {
            if (frame != static_cast<uint32_t>(number)) return reject(-EPROTO);
            if (sensor_skew < 0 || output_skew < 0) return reject(-ERANGE);
            details.primary_sensor_skew_ns = sensor_skew;
            details.primary_output_skew_ns = output_skew;
        } else if (readout != -ENOTSUP && readout != -ENODATA) {
            return reject(readout);
        }
    }
    details.secondary_sensor_skew_ns = secondary.sensor_skew_ns;
    details.secondary_output_skew_ns = secondary.output_skew_ns;

    const int consumed = consume(context, native, details);
    const int released = device_ops_->release_frame(device_, number);
    if (!released) last_frame_ = number;
    return released ? released : consumed;
}

int Camera::SetExposureAndGain(uint64_t exposure_ns, int32_t sensitivity_iso) {
    if (!device_) return -ENOTCONN;
    if (!device_ops_->set_exposure_gain) return -ENOTSUP;
    if (!exposure_ns || sensitivity_iso <= 0) return -EINVAL;
    ReadLock leases;
    MutexLock io(io_mutex_);
    return device_ops_->set_exposure_gain(device_, exposure_ns, sensitivity_iso);
}

int Camera::Release(int32_t number) {
    if (!device_ || number < 0) return -EINVAL;
    ReadLock leases;
    MutexLock io(io_mutex_);
    const int status = device_ops_->release_frame(device_, number);
    if (!status) last_frame_ = number;
    return status;
}

int Camera::Stop() {
    if (!device_) return 0;
    WriteLock leases;
    MutexLock io(io_mutex_);
    CloseTrackingRings();
    const int stopped = device_ops_->stop(device_);
    device_ops_->detach(device_);
    device_ = nullptr;
    last_frame_ = -1;
    return stopped;
}
}  // namespace vrx::qvr
