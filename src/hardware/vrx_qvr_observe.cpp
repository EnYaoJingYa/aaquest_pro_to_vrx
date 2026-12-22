// Manual, read-only S1154 QVR camera observer. Not installed as a service.
#include "vrx_qvr.h"

#include <dlfcn.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

namespace {
using namespace vrx::qvr;

constexpr char kLibrary[] = "libqvrcamera_client.qti.so";
constexpr uint32_t kMaxCameras = 32;
constexpr int kWaitTimeoutMs = 2000;

uint64_t monotonic_ms() {
    timespec now{};
    if (clock_gettime(CLOCK_MONOTONIC, &now) != 0) return 0;
    return uint64_t(now.tv_sec) * 1000u + uint64_t(now.tv_nsec) / 1000000u;
}

struct Client {
    void* library = nullptr;
    const ClientOps* client_ops = nullptr;
    const DeviceOps* device_ops = nullptr;
    void* client = nullptr;
    void* device = nullptr;
    int32_t last_frame = -1;

    ~Client() {
        Stop();
        if (client && client_ops && client_ops->destroy) client_ops->destroy(client);
        if (library) dlclose(library);
    }

    int Connect(const char* path = kLibrary) {
        if (client) return -EALREADY;
        library = dlopen(path, RTLD_NOW | RTLD_LOCAL);
        if (!library) {
            const char* error = dlerror();
            fprintf(stderr, "dlopen %s failed: %s\n", path, error ? error : "unknown");
            return -ENOENT;
        }
        using GetClient = const Interface<ClientOps>* (*)();
        using GetDevice = const Interface<DeviceOps>* (*)();
        auto get_client = reinterpret_cast<GetClient>(
            dlsym(library, "getQvrCameraClientInstance"));
        auto get_device = reinterpret_cast<GetDevice>(
            dlsym(library, "getQvrCameraDeviceInstance"));
        const auto* client_api = get_client ? get_client() : nullptr;
        const auto* device_api = get_device ? get_device() : nullptr;
        if (!client_api || client_api->version != kClientApiVersion || !client_api->ops ||
            !device_api || device_api->version != kDeviceApiVersion || !device_api->ops) {
            fprintf(stderr, "QVR camera ABI version mismatch\n");
            return -EPROTONOSUPPORT;
        }
        const auto* c = client_api->ops;
        const auto* d = device_api->ops;
        if (!c->create || !c->destroy || !c->attach || !c->enumerate || !valid_device_ops(d)) {
            fprintf(stderr, "QVR camera ABI is missing required operations\n");
            return -EPROTONOSUPPORT;
        }
        client_ops = c;
        device_ops = d;
        client = c->create();
        if (!client) {
            fprintf(stderr, "QVR camera client creation failed\n");
            return -ENOTCONN;
        }
        return 0;
    }

    int List(char names[kMaxCameras][65], uint32_t& count) {
        count = 0;
        if (!client) return -ENOTCONN;
        if (device) return -EBUSY;
        uint32_t available = 0;
        int status = client_ops->enumerate(client, 0, &available, nullptr);
        if (status || !available || available > kMaxCameras) {
            return status ? status : (available ? -EOVERFLOW : -ENODEV);
        }
        NativeCameraProperties records[kMaxCameras]{};
        uint32_t written = available;
        status = client_ops->enumerate(client, available, &written, records);
        if (status || !written || written > available) {
            return status ? status : (written ? -EOVERFLOW : -ENODEV);
        }
        for (uint32_t i = 0; i < written; ++i) {
            const auto* begin = records[i].name;
            const auto* end = static_cast<const char*>(memchr(begin, '\0', sizeof(records[i].name)));
            if (!end || end == begin) return -EPROTO;
            memcpy(names[i], begin, size_t(end - begin) + 1);
        }
        count = written;
        return 0;
    }

    int Start(const char* name) {
        if (!client || !name || !*name) return -EINVAL;
        if (device) return -EBUSY;
        char names[kMaxCameras][65]{};
        uint32_t count = 0;
        int status = List(names, count);
        if (status) return status;
        bool found = false;
        for (uint32_t i = 0; i < count; ++i) found |= strcmp(names[i], name) == 0;
        if (!found) return -ENODEV;
        void* attached = client_ops->attach(client, name);
        if (!attached) return -ENODEV;
        status = device_ops->start(attached);
        if (status) {
            device_ops->detach(attached);
            return status;
        }
        device = attached;
        return 0;
    }

    int ReadLayout(char format[64], char arrangement[64]) {
        if (!device) return -ENOTCONN;
        memset(format, 0, 64);
        memset(arrangement, 0, 64);
        const auto read = [this](const char* key, char* output) {
            uint32_t length = 64;
            char buffer[64]{};
            const int status = device_ops->get_parameter(device, key, &length, buffer);
            if (status) return status;
            if (!length || length > sizeof(buffer) ||
                !memchr(buffer, '\0', sizeof(buffer))) return -EPROTO;
            memcpy(output, buffer, length);
            output[63] = '\0';
            return 0;
        };
        const int first = read("qvrcamdevice_frame_format", format);
        return first ? first : read("qvrcamdevice_image_arrangement", arrangement);
    }

    int CaptureStatus() {
        if (!device) return -ENOTCONN;
        uint32_t state = 0;
        const int status = device_ops->state(device, &state);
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

    int WaitForStart(int timeout_ms) {
        const uint64_t deadline = monotonic_ms() + uint64_t(timeout_ms);
        int status = CaptureStatus();
        while (status == -EAGAIN) {
            if (monotonic_ms() >= deadline) return -ETIMEDOUT;
            usleep(10000);
            status = CaptureStatus();
        }
        return status;
    }

    // Returns 0 with an acquired frame that the caller must release with
    // release(number). Returns -EAGAIN when no newer frame is available.
    int Acquire(NativeFrame& frame, int32_t& number) {
        if (!device) return -ENOTCONN;
        const int state = CaptureStatus();
        if (state) return state;
        int32_t current = -1;
        int status = device_ops->current_frame(device, &current);
        if (status) return status;
        if (current < 0 || current == last_frame) return -EAGAIN;
        number = current;
        frame = {};
        status = device_ops->get_frame(device, &number, kNonblockingFrame,
                                      kAcceptNewerFrame, &frame);
        if (status) return status;
        if (frame.number != number || number < 0) {
            device_ops->release_frame(device, number);
            return -EPROTO;
        }
        return 0;
    }

    int Release(int32_t number) {
        if (!device || number < 0) return -EINVAL;
        const int status = device_ops->release_frame(device, number);
        if (!status) last_frame = number;
        return status;
    }

    int Stop() {
        if (!device) return 0;
        const int stopped = device_ops->stop(device);
        device_ops->detach(device);
        device = nullptr;
        last_frame = -1;
        return stopped;
    }
};

void Usage(const char* program) {
    fprintf(stderr,
            "usage: %s [--list] [--camera NAME] [--frames N] [--timeout-ms N]\n"
            "\n"
            "Without --camera, lists the QVR camera names and exits.\n"
            "With --camera, captures read-only frames and prints timing metadata.\n",
            program);
}

}  // namespace

int main(int argc, char** argv) {
    const char* camera = nullptr;
    uint32_t wanted_frames = 20;
    uint32_t timeout_ms = 3000;
    bool list_only = false;
    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "--help") == 0) {
            Usage(argv[0]);
            return 0;
        }
        if (strcmp(argv[i], "--list") == 0) {
            list_only = true;
            continue;
        }
        if (strcmp(argv[i], "--camera") == 0 && i + 1 < argc) {
            camera = argv[++i];
            continue;
        }
        if (strcmp(argv[i], "--frames") == 0 && i + 1 < argc) {
            const unsigned long value = strtoul(argv[++i], nullptr, 10);
            if (!value || value > 10000) {
                Usage(argv[0]);
                return 2;
            }
            wanted_frames = static_cast<uint32_t>(value);
            continue;
        }
        if (strcmp(argv[i], "--timeout-ms") == 0 && i + 1 < argc) {
            const unsigned long value = strtoul(argv[++i], nullptr, 10);
            if (!value || value > 60000) {
                Usage(argv[0]);
                return 2;
            }
            timeout_ms = static_cast<uint32_t>(value);
            continue;
        }
        Usage(argv[0]);
        return 2;
    }

    Client client;
    int status = client.Connect();
    if (status) {
        fprintf(stderr, "QVR connect failed: %d\n", status);
        return 3;
    }
    char names[kMaxCameras][65]{};
    uint32_t count = 0;
    status = client.List(names, count);
    if (status) {
        fprintf(stderr, "QVR enumerate failed: %d\n", status);
        return 4;
    }
    printf("QVR cameras: %u\n", count);
    for (uint32_t i = 0; i < count; ++i) printf("  %s\n", names[i]);
    if (list_only || !camera) return 0;

    status = client.Start(camera);
    if (status) {
        fprintf(stderr, "QVR start %s failed: %d\n", camera, status);
        return 5;
    }
    status = client.WaitForStart(kWaitTimeoutMs);
    if (status) {
        fprintf(stderr, "QVR wait %s failed: %d\n", camera, status);
        return 6;
    }
    char format[64]{};
    char arrangement[64]{};
    status = client.ReadLayout(format, arrangement);
    printf("camera=%s layout_format=%s arrangement=%s layout_status=%d\n",
           camera, status ? "unknown" : format, status ? "unknown" : arrangement, status);

    uint32_t acquired = 0;
    uint32_t valid = 0;
    uint32_t malformed = 0;
    uint64_t first_number = 0;
    uint64_t last_number = 0;
    uint64_t min_duration = UINT64_MAX;
    uint64_t max_duration = 0;
    const uint64_t deadline = monotonic_ms() + timeout_ms;
    while (acquired < wanted_frames && monotonic_ms() < deadline) {
        NativeFrame frame{};
        int32_t number = -1;
        status = client.Acquire(frame, number);
        if (status == -EAGAIN) {
            usleep(1000);
            continue;
        }
        if (status) {
            fprintf(stderr, "QVR acquire failed: %d\n", status);
            client.Stop();
            return 7;
        }
        ++acquired;
        Timing timing{};
        const int timing_status = decode_timing(frame.timestamp, frame.exposure_metadata, &timing);
        const bool shape_ok = frame.width && frame.height &&
            uint64_t(frame.width) * frame.height == frame.byte_count &&
            frame.pixels != nullptr && frame.byte_count != 0;
        if (!timing_status && shape_ok) {
            ++valid;
            if (!first_number) first_number = uint64_t(number);
            last_number = uint64_t(number);
            if (timing.duration_ns < min_duration) min_duration = timing.duration_ns;
            if (timing.duration_ns > max_duration) max_duration = timing.duration_ns;
        } else {
            ++malformed;
        }
        if (acquired <= 8 || !timing_status || !shape_ok) {
            printf("frame=%d ts=%llu exposure_ns=%u midpoint_ns=%llu "
                   "size=%ux%u bytes=%u shape_ok=%d timing_status=%d\n",
                   number, static_cast<unsigned long long>(frame.timestamp),
                   timing.duration_ns, static_cast<unsigned long long>(timing.midpoint_ns),
                   frame.width, frame.height, frame.byte_count,
                   int(shape_ok), timing_status);
        }
        const int release = client.Release(number);
        if (release) {
            fprintf(stderr, "QVR release frame %d failed: %d\n", number, release);
            client.Stop();
            return 8;
        }
    }
    const int stopped = client.Stop();
    printf("summary camera=%s acquired=%u valid=%u malformed=%u "
           "first=%llu last=%llu exposure_min_ns=%llu exposure_max_ns=%llu stop=%d\n",
           camera, acquired, valid, malformed,
           static_cast<unsigned long long>(first_number),
           static_cast<unsigned long long>(last_number),
           valid ? static_cast<unsigned long long>(min_duration) : 0ull,
           valid ? static_cast<unsigned long long>(max_duration) : 0ull,
           stopped);
    if (!valid) return 9;
    return stopped ? 10 : 0;
}
