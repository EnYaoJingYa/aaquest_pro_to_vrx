#include "vrx_qvr_camera.h"
#include "vrx_sensor_time.h"

#include <algorithm>
#include <android/dlext.h>
#include <android/log.h>
#include <array>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <cstddef>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <dlfcn.h>
#include <limits>
#include <map>
#include <mutex>
#include <shared_mutex>
#include <new>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/system_properties.h>
#include <thread>
#include <time.h>
#include <unistd.h>
#include <utility>

namespace vrx {
namespace {

constexpr uint32_t client_api_version = 8;
constexpr uint32_t device_api_version = 9;
enum class CameraState : uint32_t {
    disconnected = 0,
    initializing = 1,
    ready = 2,
    starting = 3,
    started = 4,
    stopping = 5,
    error = 6,
};
constexpr int32_t nonblocking_frame = 1;
constexpr int32_t accept_newer_frame = 1;

// Lenovo 1154 releases shared tracking resources on a sibling Stop.
// The two native pairs may read concurrently, but never detach under a lease.
std::shared_mutex tracking_leases;
// S1154 can invalidate every live stereo reader at once during a mux change.
// Only classify a *native* tracking operation here. Never translate an
// invalid publish buffer, calibration, command or consumer argument.
constexpr int TrackingReadStatus(int raw, bool stereo) {
    return stereo && raw == -EINVAL ? -EIO : raw;
}

// S1154 GetCurrentFrameNumber (0x32f68..0x3300c) also returns -5
// when the ring entry contains frame number -1. No lease exists here.
// The reader deadlines still apply. Never use this for Acquire or Release.
constexpr int CurrentFrameStatus(int raw, int number) {
    return raw == -5 && number == -1 ? -EAGAIN : raw;
}

int NativeTrackingRead(int raw, bool stereo, const char* stage) {
    const int status = TrackingReadStatus(raw, stereo);
    if (status != raw || raw == -EIO || raw == -EINVAL) {
        __android_log_print(ANDROID_LOG_WARN, "VrxMetaCameraSource",
            "native tracking stage=%s raw=%d status=%d", stage, raw, status);
    }
    return status;
}

constexpr bool RetryDroppedFrame(int code, unsigned consecutive) {
    return code == -7 && consecutive < 15; // QVR_CAM_DROPPED_FRAMENUMBER
}
static_assert(RetryDroppedFrame(-7, 0) && RetryDroppedFrame(-7, 14));
static_assert(!RetryDroppedFrame(-7, 15) && !RetryDroppedFrame(-1, 0));

// The 1154 QVR service creates a default metadata ring for each physical
// camera at GetRingBufferId(camera, 0) = 0x32 + camera. Its stereo frame
// carries the two ring slots, and the child records carry reciprocal peers.
constexpr size_t tracking_frame_bytes = 0x208;
struct NativeTrackingRingDescriptor {
    int fd = -1;
    uint32_t size;
    uint32_t index_offset;
    uint32_t entries_offset;
    uint32_t stride;
    uint32_t count;
    uint32_t frame_type;
    uint32_t reserved;
};
static_assert(sizeof(NativeTrackingRingDescriptor) == 0x20);

template <typename T>
T ReadSharedFrameField(const std::byte* record, size_t offset) {
    return __atomic_load_n(reinterpret_cast<const T*>(record + offset), __ATOMIC_ACQUIRE);
}

struct TrackingChildFrame {
    int32_t slot;
    int32_t number;
    uint64_t timestamp;
    uint8_t pending;
    uint64_t exposure;
    int32_t iso;
    int32_t peer;
    int64_t sensor_skew;
    int64_t output_skew;
    bool operator==(const TrackingChildFrame&) const = default;
};

TrackingChildFrame ReadTrackingChild(const std::byte* record) {
    return {ReadSharedFrameField<int32_t>(record, 0),
            ReadSharedFrameField<int32_t>(record, 4),
            ReadSharedFrameField<uint64_t>(record, 0x10),
            ReadSharedFrameField<uint8_t>(record, 0x1c),
            ReadSharedFrameField<uint64_t>(record, 0x180),
            ReadSharedFrameField<int32_t>(record, 0x188),
            ReadSharedFrameField<int32_t>(record, 0x1a8),
            ReadSharedFrameField<int64_t>(record, 0x198),
            ReadSharedFrameField<int64_t>(record, 0x1a0)};
}

// Pinned SDK v9 GetFrameEx. Hardware records follow the 48-byte stride
// used by the Lenovo compositor, independent of the image descriptor.
struct Input {
    uint32_t type = 0x51544903;
    uint32_t reserved = 0;
    void* next = nullptr;
    int32_t number;
    int32_t block = nonblocking_frame;
    int32_t drop = accept_newer_frame;
    uint32_t reserved28 = 0;
};
struct List {
    uint32_t type = 0;
    uint32_t reserved = 0;
    void* next = nullptr;
    uint32_t capacity = 0;
    uint32_t count = 0;
    void* records = nullptr;
};
struct Output {
    uint32_t type = 0x51544904;
    uint32_t reserved = 0;
    void* next = nullptr;
    uint64_t flags = 0;
    int32_t number = -1;
    uint32_t reserved28 = 0;
    std::array<std::byte, 24> opaque32{};
    uint64_t timestamp = 0;
    uint32_t exposure = 0;
    int32_t iso = 0;
    int64_t sensor_skew = 0;
    int64_t output_skew = 0;
    std::array<std::byte, 24> opaque88{};
    uint32_t image_capacity = 1;
    uint32_t image_count = 0;
    void* images = nullptr;
    List hardware;
};
static_assert(sizeof(Input) == 32 && sizeof(List) == 32 && sizeof(Output) == 160);
static_assert(offsetof(Input, number) == 16 && offsetof(Input, block) == 20);
static_assert(offsetof(Output, number) == 24 && offsetof(Output, timestamp) == 56);
static_assert(offsetof(Output, exposure) == 64 && offsetof(Output, image_capacity) == 112);
static_assert(offsetof(Output, images) == 120 && offsetof(Output, hardware) == 128);
struct alignas(8) Image { std::array<std::byte, 64> bytes{}; };
struct Hardware {
    std::array<std::byte, 16> header{};
    uint64_t flags = 0;
    AHardwareBuffer* buffer = nullptr;
    uint64_t reserved32 = 0;
    const void* sdk_mapping = nullptr;
};
static_assert(sizeof(Hardware) == 48 && offsetof(Hardware, buffer) == 24);
static_assert(offsetof(Output, iso) == 68 && offsetof(Output, sensor_skew) == 72 &&
              offsetof(Output, output_skew) == 80);
constexpr std::array<uint32_t, 2> rgb_rings{0x34, 0x35};

template <class Acquire>
int MeasureFrameRead(QvrCameraClockSample& clocks, Acquire acquire) {
    clocks = {};
    const auto sample = [&clocks](clockid_t id, uint64_t& value) {
        const int status = ReadSensorClockNs(id, value);
        if (!clocks.status) clocks.status = status;
    };
    sample(CLOCK_MONOTONIC, clocks.read_begin_monotonic_ns);
    const int status = acquire();
    sample(CLOCK_MONOTONIC, clocks.read_end_monotonic_ns);
    sample(CLOCK_BOOTTIME, clocks.read_end_boottime_ns);
    sample(CLOCK_MONOTONIC, clocks.read_after_boottime_monotonic_ns);
    return status;
}


// EnumerateCameras validates the structure identifier and advances by 0x50.
// URI discovery is best-effort in this version of the stock client.
struct NativeCameraProperties {
    uint32_t type = 0x51544902;
    uint32_t padding = 0;
    void* next = nullptr;
    std::array<char, 64> name{};
};

static_assert(sizeof(NativeCameraProperties) == 0x50);
static_assert(offsetof(NativeCameraProperties, name) == 0x10);

// Lenovo 1154 libqvrcamera_client.qti.so, GetFrame at 0x34dc4. The stock
// qvrcameratest uses a 0x40-byte output record at 0x2f14.
struct NativeFrame {
    int32_t number;
    uint32_t reserved_before_timestamp;
    uint64_t timestamp;
    std::array<std::byte, 8> exposure_metadata;
    const uint8_t* pixels;
    uint32_t byte_count;
    uint32_t width;
    uint32_t height;
    std::array<std::byte, 20> format_metadata;
};

static_assert(sizeof(NativeFrame) == 0x40);
static_assert(offsetof(NativeFrame, timestamp) == 0x08);
static_assert(offsetof(NativeFrame, pixels) == 0x18);
static_assert(offsetof(NativeFrame, width) == 0x24);

template <typename Ops>
struct Interface {
    uint32_t version;
    const Ops* ops;
};

void* OpenSystemSdk(const std::string& path, std::string& error) {
    const size_t slash = path.rfind('/');
    if (path.empty() || path.front() != '/' || slash == 0 || slash == std::string::npos ||
        path.find("/../") != std::string::npos) {
        error = "An isolated SDK requires an absolute library path and parent directory";
        return nullptr;
    }
    // This is ROM platform code, not an APK NDK API. The reviewed Android 12
    // libdl_android exports these namespace operations. Fail if unavailable;
    // never replace isolation with a global libc++_shared preload.
    static void* linker = dlopen("/apex/com.android.runtime/lib64/bionic/libdl_android.so", RTLD_NOW | RTLD_LOCAL);
    if (!linker) { error = "Platform namespace API could not be loaded"; return nullptr; }
    using Create = android_namespace_t* (*)(const char*, const char*, const char*, uint64_t,
                                            const char*, android_namespace_t*);
    using Link = bool (*)(android_namespace_t*, android_namespace_t*, const char*);
    static auto create = reinterpret_cast<Create>(dlsym(linker, "android_create_namespace"));
    static auto link = reinterpret_cast<Link>(dlsym(linker, "android_link_namespaces"));
    if (!create || !link) { error = "Platform namespace operations are unavailable"; return nullptr; }
    const std::string directory = path.substr(0, slash);
    static std::mutex lock;
    static std::map<std::string, android_namespace_t*> namespaces;
    android_namespace_t* target;
    {
        std::lock_guard guard(lock);
        const auto found = namespaces.find(directory);
        if (found != namespaces.end()) target = found->second;
        else {
            // Namespace objects have process lifetime in Bionic. Reuse one per
            // source directory across capture restart, not one per frame/client.
            constexpr uint64_t isolated = 1;
            target = create("vrx-qxr-camera", directory.c_str(), directory.c_str(), isolated,
                              directory.c_str(), nullptr);
            if (!target || !link(target, nullptr,
                "libandroid.so:libbinder_ndk.so:liblog.so:libm.so:libdl.so:libc.so")) {
                const char* detail = dlerror();
                error = detail ? detail : "Could not link SDK namespace to platform C APIs";
                return nullptr;
            }
            namespaces.emplace(directory, target);
        }
    }
    android_dlextinfo ext{};
    ext.flags = ANDROID_DLEXT_USE_NAMESPACE;
    ext.library_namespace = target;
    void* library = android_dlopen_ext(path.c_str(), RTLD_NOW | RTLD_LOCAL, &ext);
    if (!library) {
        const char* detail = dlerror();
        error = detail ? detail : "Original SDK library could not be loaded";
    }
    return library;
}

}  // namespace

struct QvrCamera::ClientOps {
    void* (*create)();
    void (*destroy)(void*);
    uintptr_t reserved_callback;
    void* (*attach)(void*, const char*);
    std::array<uintptr_t, 7> reserved;
    int (*enumerate)(void*, uint32_t, uint32_t*, NativeCameraProperties*);
};

struct QvrCamera::DeviceOps {
    void (*detach)(void*);
    int (*state)(void*, uint32_t*);
    uintptr_t reserved_callback;
    int (*get_parameter)(void*, const char*, uint32_t*, char*);
    std::array<uintptr_t, 3> reserved_controls;
    int (*start)(void*);
    int (*stop)(void*);
    int (*current_frame)(void*, int32_t*);
    int (*set_exposure_gain)(void*, uint64_t, int32_t);
    int (*get_frame)(void*, int32_t*, int32_t, int32_t, NativeFrame*);
    int (*release_frame)(void*, int32_t);
    std::array<uintptr_t, 5> reserved_extensions;
    int (*get_properties)(void*, void*);
    std::array<uintptr_t, 3> reserved_after_properties;
    int (*get_frame_parameter)(void*, uint32_t*, uint32_t, uint8_t, void*);
    std::array<uintptr_t, 2> reserved_tail;
    int (*get_frame_ex)(void*, void*, void*);
};

// Original QXRCamClient_Create/AttachCamera allocate these wrappers with
// malloc. Their native objects have already been created; ops->create must
// not be called on them. See the pinned Lenovo 1154 SDK factory instructions.
struct QvrCamera::SdkHelper {
    const Interface<ClientOps>* parent;
    const void* api;
    void* native;
};

int DecodeQvrCameraTiming(uint64_t timestamp, const QvrCameraMetadata& metadata,
                          QvrCameraTiming& output) noexcept {
    uint32_t duration = 0;
    std::memcpy(&duration, metadata.exposure.data(), sizeof(duration));
    if (!timestamp || !duration) return -ENODATA;
    if (timestamp > std::numeric_limits<uint64_t>::max() - duration) return -EOVERFLOW;
    output = {timestamp, timestamp + (duration >> 1), timestamp + duration, duration};
    return 0;
}

int QvrCamera::SetNativeExposureAndGain(uint64_t exposure, int32_t gain) {
    static_assert(offsetof(DeviceOps, set_exposure_gain) == 0x50);
    if (!device_) return -ENOTCONN;
    // Only invoke the pinned system SDK entry. Do not assume a vendor library
    // with a matching version number has the same previously unused method.
    if (!sdk_device_ || !device_ops_->set_exposure_gain) return -ENOTSUP;
    const int result = device_ops_->set_exposure_gain(device_, exposure, gain);
    __android_log_print(result ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO, "VrxQvrCamera",
        "native exposure request raw_exposure=%llu raw_gain=%d result=%d applied_frame=unverified",
        static_cast<unsigned long long>(exposure), gain, result);
    return result;
}

int QvrCamera::ReadSecondaryExposure(int32_t number, QvrCameraExposure& output) {
    static_assert(offsetof(DeviceOps, get_frame_parameter) == 0xb0);
    if (!sdk_device_ || !device_ops_->get_frame_parameter) return -ENOTSUP;
    if (number < 0) return -EINVAL;
    uint32_t frame = static_cast<uint32_t>(number);
    QvrCameraExposure value{};
    // Original SDK GetFrameParamNum (0x28644), parameters 16/17, both
    // four-byte outputs. The calls require the same frame still acquired.
    const int duration_result = device_ops_->get_frame_parameter(
        device_, &frame, 16, sizeof(value.duration_ns), &value.duration_ns);
    const int gain_result = device_ops_->get_frame_parameter(
        device_, &frame, 17, sizeof(value.sensitivity_iso), &value.sensitivity_iso);
    const int result = duration_result ? duration_result : gain_result;
    __android_log_print(result ? ANDROID_LOG_ERROR : ANDROID_LOG_VERBOSE,
        "VrxQvrCamera",
        "secondary frame=%d exposure_result=%d iso_result=%d exposure_ns=%u iso=%d",
        number, duration_result, gain_result, value.duration_ns, value.sensitivity_iso);
    if (result) return result;
    if (frame != static_cast<uint32_t>(number)) return -EPROTO;
    if (!value.duration_ns || value.sensitivity_iso <= 0) return -ENODATA;
    output = value;
    return 0;
}

int QvrCamera::ReadPrimaryReadout(int32_t number, QvrCameraReadout& output) {
    if (!sdk_device_ || !device_ops_->get_frame_parameter) return -ENOTSUP;
    if (number < 0) return -EINVAL;
    uint32_t frame = static_cast<uint32_t>(number);
    QvrCameraReadout readout{};
    // SDK v9 GetFrameParamNum 0/1 read shared frame +0x198/+0x1a0.
    // The second value is the driver's skew for its output image height.
    int result = device_ops_->get_frame_parameter(
        device_, &frame, 0, sizeof(readout.sensor_skew_ns), &readout.sensor_skew_ns);
    if (!result) result = device_ops_->get_frame_parameter(
        device_, &frame, 1, sizeof(readout.output_skew_ns), &readout.output_skew_ns);
    if (result) return result;
    if (frame != static_cast<uint32_t>(number)) return -EPROTO;
    if (readout.sensor_skew_ns < 0 || readout.output_skew_ns < 0) return -ERANGE;
    output = readout;
    return 0;
}

int QvrCamera::MapTrackingRings() {
    if (!tracking_ring_ids_[0]) return -ENOTSUP;
    for (size_t eye = 0; eye < tracking_rings_.size(); ++eye) {
        auto& ring = tracking_rings_[eye];
        if (ring.mapping) continue;
        // QVRCameraClientImpl uses this same read-only descriptor request for
        // its default camera ring before InitSharedMem. Use the existing SDK
        // session, with the original service still issuing and checking FDs.
        using ReadDescriptor = int (*)(void*, uint32_t, NativeTrackingRingDescriptor*);
        const auto* vtable = *static_cast<const uintptr_t* const*>(client_);
        const auto read = reinterpret_cast<ReadDescriptor>(vtable[0xa0 / sizeof(uintptr_t)]);
        NativeTrackingRingDescriptor desc{};
        const int status = read(client_, tracking_ring_ids_[eye], &desc);
        if (status) {
            if (desc.fd >= 0) close(desc.fd);
            return status;
        }
        if (desc.fd < 0) return -ENODATA;
        void* mapping = MAP_FAILED;
        int map_error = -EPROTO;
        if (desc.stride == tracking_frame_bytes && desc.count &&
                desc.entries_offset % alignof(uint64_t) == 0 &&
                desc.entries_offset <= desc.size &&
                desc.count <= (desc.size - desc.entries_offset) / desc.stride) {
            struct stat info{};
            if (fstat(desc.fd, &info) == 0 && (!info.st_size || info.st_size >= desc.size)) {
                mapping = mmap(nullptr, desc.size, PROT_READ, MAP_SHARED, desc.fd, 0);
                if (mapping == MAP_FAILED) map_error = -errno;
            }
        }
        close(desc.fd);
        __android_log_print(mapping == MAP_FAILED ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO,
            "VrxQvrCamera", "tracking ring id=%u size=%u records=%u stride=%u offset=%u result=%d",
            tracking_ring_ids_[eye], desc.size, desc.count, desc.stride, desc.entries_offset,
            mapping == MAP_FAILED ? map_error : 0);
        if (mapping == MAP_FAILED) return map_error;
        ring = {mapping, desc.size, desc.entries_offset, desc.count};
    }
    return 0;
}

int QvrCamera::ReadTrackingPairTimestamp(int32_t number, uint64_t timestamp,
                                        const QvrCameraExposure& exposure, uint64_t& secondary,
                                        QvrColorPair* color) {
    const int mapped = MapTrackingRings();
    if (mapped) return mapped;

    // The acquired default-stream frame is the SDK's mode-0 record. Use
    // its actual frame slots, never the latest timestamps in the child rings.
    const auto* native = static_cast<const std::byte*>(device_);
    const std::byte* frames = nullptr;
    uint32_t count = 0;
    std::memcpy(&frames, native + 0x1e18, sizeof(frames));
    std::memcpy(&count, native + 0x31ac, sizeof(count));
    if (!frames || !count || number < 0) return -ENODATA;
    if (count > 16) return -EPROTO; // Original InitSharedMem's limit.
    const auto* parent = frames + (static_cast<uint32_t>(number) % count) * tracking_frame_bytes;
    if (ReadSharedFrameField<int32_t>(parent, 4) != number ||
            ReadSharedFrameField<uint64_t>(parent, 0x10) != timestamp ||
            ReadSharedFrameField<uint32_t>(parent, 0x34) != 2) return -ESTALE;
    const auto child_record = [parent, this](size_t eye) -> const std::byte* {
        const auto& ring = tracking_rings_[eye];
        const uint32_t slot = ReadSharedFrameField<uint32_t>(parent, 0x38 + eye * 4);
        if (slot >= ring.count) return nullptr;
        return static_cast<const std::byte*>(ring.mapping) + ring.entries_offset + slot * tracking_frame_bytes;
    };
    const auto* left = child_record(0);
    const auto* right = child_record(1);
    if (!left || !right) return -EPROTO;
    const auto primary = ReadTrackingChild(left);
    const auto other = ReadTrackingChild(right);
    if (primary.pending || other.pending || primary.number != number || other.number < 0 ||
            primary.slot != ReadSharedFrameField<int32_t>(parent, 0x38) ||
            other.slot != ReadSharedFrameField<int32_t>(parent, 0x3c) ||
            primary.peer != other.number || other.peer != primary.number ||
            primary.timestamp != timestamp || !other.timestamp ||
            other.exposure != exposure.duration_ns || other.iso != exposure.sensitivity_iso ||
            primary != ReadTrackingChild(left) || other != ReadTrackingChild(right)) return -ESTALE;
    if (color) {
        if (primary.exposure != color->exposures[0].duration_ns ||
                primary.iso != color->exposures[0].sensitivity_iso ||
                primary.sensor_skew != color->readouts[0].sensor_skew_ns ||
                primary.output_skew != color->readouts[0].output_skew_ns) return -ESTALE;
        color->readouts[1] = {other.sensor_skew, other.output_skew};
    }
    secondary = other.timestamp;
    return 0;
}

void QvrCamera::CloseTrackingRings() {
    for (auto& ring : tracking_rings_) {
        if (ring.mapping) munmap(ring.mapping, ring.size);
        ring = {};
    }
    tracking_ring_ids_ = {};
}

int QvrCamera::ReadSensorProperties(std::vector<QvrRawCameraSensorProperties>& output) {
    static_assert(offsetof(DeviceOps, get_properties) == 0x90);
    if (!sdk_device_ || !device_ops_->get_properties) return -ENOTSUP;
    // SDK wrapper 0x13a6c calls GetProperties(0x272cc) with flags=0. It copies
    // 0x98 bytes to the caller and returns a borrowed v1 sensor array. Only
    // invoke this reviewed entry for the pinned system SDK, never the vendor
    // client whose unused slots have not been checked.
    alignas(8) std::array<std::byte, 152> properties{};
    const int result = device_ops_->get_properties(device_, properties.data());
    if (result) return result;
    uint32_t count = 0;
    const std::byte* records = nullptr;
    std::memcpy(&count, properties.data() + 0x60, sizeof(count));
    std::memcpy(&records, properties.data() + 0x68, sizeof(records));
    if (!count || !records) return -ENODATA;
    if (count > 16) return -EPROTO;
    std::vector<QvrRawCameraSensorProperties> ready(count);
    for (size_t i = 0; i < count; ++i) {
        std::memcpy(ready[i].bytes.data(), records + i * 0x160, 0x160);
        // next is a process-local SDK pointer, not optical calibration. Never
        // retain or export that pointer in an owned calibration batch/log.
        std::fill_n(ready[i].bytes.data() + 8, 8, std::byte{0});
        if (__android_log_is_loggable(ANDROID_LOG_VERBOSE, "VrxQvrCamera", ANDROID_LOG_INFO)) {
            constexpr char digits[] = "0123456789abcdef";
            std::array<char, 705> hex{};
            for (size_t n = 0; n < ready[i].bytes.size(); ++n) {
                const unsigned value = std::to_integer<unsigned>(ready[i].bytes[n]);
                hex[n * 2] = digits[value >> 4];
                hex[n * 2 + 1] = digits[value & 15];
            }
            __android_log_print(ANDROID_LOG_VERBOSE, "VrxQvrCamera",
                "sensor_properties sensor=%zu bytes=352 raw=%s", i, hex.data());
        }
    }
    output = std::move(ready);
    return 0;
}

int QvrCaptureMonotonic(uint64_t captured_ns, QvrCameraTimestampSource source,
                        const QvrCameraClockSample& sample, uint64_t& output) noexcept {
    if (sample.status) return sample.status;
    if (!captured_ns || !sample.read_end_monotonic_ns) return -ENODATA;
    uint64_t converted = captured_ns;
    switch (source) {
    case QvrCameraTimestampSource::monotonic:
        break;
    case QvrCameraTimestampSource::boottime: {
        SensorClockOffset offset{};
        const int status = GetSensorClockOffset(sample.read_end_monotonic_ns, sample.read_end_boottime_ns,
                                                 sample.read_after_boottime_monotonic_ns, offset);
        if (status) return status;
        const int converted_status = offset.ToMonotonic(captured_ns, converted);
        if (converted_status) return converted_status;
        break;
    }
    default:
        return -ENODATA;
    }
    if (converted > sample.read_end_monotonic_ns) return -ESTALE;
    output = converted;
    return 0;
}

int QvrCamera::ReadCalibration(QvrCameraCalibrationBatch& output) {
    // SDK interface 0x4f4b0 -> ops 0x4f248+0xc8 -> 0x13ad4 ->
    // 0x215c8/0x215d0, in the pinned f35442aa... original library.
    static_assert(offsetof(DeviceOps, get_frame_ex) == 0xc8);
    if (!device_) return -ENOTCONN;
    if (!sdk_device_ || !device_ops_->get_frame_ex) return -ENOTSUP;
    size_t property_count = 0;
    int32_t queried_number = -1;
    uint32_t query_count = 0;
    uint32_t query_crops = 0;
    uint32_t query_images = 0;
    uint32_t query_hardware = 0;
    uint32_t fill_count = 0;
    uint32_t fill_crops = 0;
    uint32_t fill_images = 0;
    uint32_t fill_hardware = 0;
    uint32_t image_width = 0;
    uint32_t image_height = 0;
    const auto failed = [&](const char* stage, int status) {
        __android_log_print(
            ANDROID_LOG_WARN, "VrxQvrCamera",
            "calibration stage=%s result=%d properties=%zu queried=%d "
            "query=%u/%u images=%u hardware=%u fill=%u/%u images=%u "
            "hardware=%u image=%ux%u",
            stage, status, property_count, queried_number, query_count,
            query_crops, query_images, query_hardware, fill_count, fill_crops,
            fill_images, fill_hardware, image_width, image_height);
        return status;
    };

    int result = CaptureStatus();
    if (result) return failed("state", result);
    std::vector<QvrRawCameraSensorProperties> sensor_properties;
    result = ReadSensorProperties(sensor_properties);
    property_count = sensor_properties.size();
    if (result) return failed("properties", result);
    int32_t number = -1;
    result = device_ops_->current_frame(device_, &number);
    if (result) return failed("current-query", result);
    if (number < 0) return failed("no-query-frame", -EAGAIN);

    Input input{};
    Output frame{};
    Image image{};
    constexpr uint32_t capacity = 16;
    std::array<Hardware, capacity> hardware{};
    std::array<QvrRawCameraCalibration, capacity> sensors{};
    std::array<QvrCameraSensorCrop, capacity> sensor_crops{};
    List calibration;
    calibration.type = 0x5154490c;
    List crops;
    crops.type = 0x5154490d;
    calibration.next = &crops;
    QvrCameraClockSample clocks;
    const auto prepare = [&](uint32_t count, bool query) {
        frame = Output{};
        image = Image{};
        frame.next = &calibration;
        frame.images = &image;
        frame.hardware.capacity = capacity;
        frame.hardware.records = hardware.data();
        // GetFrameCalibrationInfo/GetFrameCropInfo write count only when
        // records==nullptr. In the fill call the known count is input state,
        // not an output the SDK promises to update.
        calibration.capacity = query ? 0 : count;
        calibration.count = query ? 0 : count;
        calibration.records = query ? nullptr : sensors.data();
        crops.capacity = query ? 0 : count;
        crops.count = query ? 0 : count;
        crops.records = query ? nullptr : sensor_crops.data();
    };
    const auto acquire = [&]() {
        input.number = number;
        const int status = MeasureFrameRead(clocks, [&] {
            return device_ops_->get_frame_ex(device_, &input, &frame);
        });
        // Original GetFrameEx releases the frame on errors; do not release it
        // again. On a successful response an invalid ID requires teardown.
        if (status) return status;
        if (frame.number < 0) {
            Stop();
            return -EPROTO;
        }
        return 0;
    };

    prepare(0, true);
    result = acquire();
    queried_number = frame.number;
    query_count = calibration.count;
    query_crops = crops.count;
    query_images = frame.image_count;
    query_hardware = frame.hardware.count;
    if (result) return failed("acquire-query", result);
    const uint32_t count = calibration.count;
    const uint32_t crop_count = crops.count;
    const int32_t query_frame = frame.number;
    result = device_ops_->release_frame(device_, frame.number);
    if (result) return failed("release-query", result);
    if (!count) return failed("empty-count", -ENODATA);
    if (count > capacity || crop_count != count ||
            sensor_properties.size() != count)
        return failed("query-count-mismatch", -EPROTO);
    result = device_ops_->current_frame(device_, &number);
    if (result) return failed("current-fill", result);
    if (number < 0) return failed("no-fill-frame", -EAGAIN);
    prepare(count, false);
    result = acquire();
    fill_count = calibration.count;
    fill_crops = crops.count;
    fill_images = frame.image_count;
    fill_hardware = frame.hardware.count;
    if (result) return failed("acquire-fill", result);
    QvrCameraCalibrationBatch ready{};
    ready.sensor_properties = std::move(sensor_properties);
    if (frame.image_count != 1 || calibration.count != count || crops.count != count ||
            frame.hardware.count > capacity)
        result = -EPROTO;
    else {
        try {
            // Original GetFrameEx writes native frame width/height into
            // image descriptor+0x20/+0x24. These are not calibration fields.
            std::memcpy(&image_width, image.bytes.data() + 0x20, sizeof(image_width));
            std::memcpy(&image_height, image.bytes.data() + 0x24, sizeof(image_height));
            ready.image_width = image_width;
            ready.image_height = image_height;
            // The Y8 composite pair publishes its packed image dimensions in
            // this descriptor. The native RGB pair returns two separately
            // described AHardwareBuffers in ReadColorPair, while GetFrameEx
            // leaves this composite descriptor empty. Preserve zero as
            // unknown for RGB and validate the real per-eye geometry from the
            // sensor properties and returned buffers instead.
            if (tracking_ring_ids_ != rgb_rings &&
                    (!ready.image_width || !ready.image_height)) {
                result = -EPROTO;
            }
            ready.frame_number = frame.number;
            ready.native_timestamp = frame.timestamp;
            ready.exposure_duration_ns = frame.exposure;
            // Original GetFrameEx copies GetFrame+0x34 into output+0x44.
            // The source is the actual frame's HAL3 ISO metadata, not the
            // most recently REQUESTED gain in the control ring.
            if (frame.iso > 0) ready.primary_sensitivity_iso = frame.iso;
            QvrCameraExposure secondary{};
            const int secondary_result = ReadSecondaryExposure(frame.number, secondary);
            if (!secondary_result) ready.secondary_exposure = secondary;
            else if (secondary_result != -ENODATA && secondary_result != -ENOTSUP)
                result = secondary_result;
            QvrCameraReadout readout{};
            const int readout_result = ReadPrimaryReadout(frame.number, readout);
            if (!readout_result) ready.primary_readout = readout;
            else if (!result && readout_result != -ENOTSUP) result = readout_result;
            ready.clocks = clocks;
            for (uint32_t i = 0; i < count; ++i) {
                int32_t width = 0, height = 0;
                std::memcpy(&width, sensors[i].bytes.data() + 8, sizeof(width));
                std::memcpy(&height, sensors[i].bytes.data() + 12, sizeof(height));
                const auto& crop = sensor_crops[i];
                // Reject unwritten tails if the sensor count changed between
                // query/fill, and reject missing native crop/binning metadata.
                if (width <= 0 || height <= 0 || !crop.bin_x || !crop.bin_y ||
                        uint64_t{crop.left} + crop.right >= crop.active_width ||
                        uint64_t{crop.top} + crop.bottom >= crop.active_height ||
                        (crop.active_width - crop.left - crop.right) / crop.bin_x == 0 ||
                        (crop.active_height - crop.top - crop.bottom) / crop.bin_y == 0) {
                    result = -EPROTO;
                    __android_log_print(
                        ANDROID_LOG_WARN, "VrxQvrCamera",
                        "calibration invalid-sensor=%u size=%dx%d crop=%u/%u/%u/%u "
                        "active=%ux%u bin=%u/%u result=%d",
                        i, width, height, crop.left, crop.right, crop.top,
                        crop.bottom, crop.active_width, crop.active_height,
                        crop.bin_x, crop.bin_y, result);
                }
            }
            ready.sensors.assign(sensors.begin(), sensors.begin() + count);
            ready.sensor_crops.assign(sensor_crops.begin(), sensor_crops.begin() + count);
        } catch (const std::bad_alloc&) { result = -ENOMEM; }
    }
    const int released = device_ops_->release_frame(device_, frame.number);
    if (released) return failed("release-fill", released);
    __android_log_print(result ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO, "VrxQvrCamera",
        "calibration query_frame=%d fill_frame=%d count=%u crops=%u result=%d",
        query_frame, frame.number, count, crop_count, result);
    if (result) return failed("validate-fill", result);
    output = std::move(ready);
    return 0;
}

bool QvrCamera::ValidDeviceOps(const DeviceOps* d) {
    return d && d->detach && d->state && d->get_parameter && d->start &&
        d->stop && d->current_frame && d->get_frame && d->release_frame;
}

QvrCamera::~QvrCamera() {
    Stop();
    if (client_) {
        client_ops_->destroy(client_);
    }
    std::free(sdk_client_);
    if (library_) {
        dlclose(library_);
    }
}

int QvrCamera::Connect() {
    return Connect(QvrCameraConnection{});
}

int QvrCamera::Connect(const QvrCameraConnection& connection) {
    library_error_.clear();
    static_assert(offsetof(Interface<ClientOps>, ops) == 0x08);
    static_assert(offsetof(ClientOps, attach) == 0x18);
    static_assert(offsetof(ClientOps, enumerate) == 0x58);
    static_assert(offsetof(DeviceOps, get_parameter) == 0x18);
    static_assert(offsetof(DeviceOps, start) == 0x38);
    static_assert(offsetof(DeviceOps, current_frame) == 0x48);
    static_assert(offsetof(DeviceOps, get_frame) == 0x58);
    static_assert(offsetof(DeviceOps, release_frame) == 0x60);
    if (client_) {
        return -EALREADY;
    }
    const bool sdk = connection.kind == QvrCameraClientKind::system_sdk;
    if ((!sdk && connection.kind != QvrCameraClientKind::vendor) ||
        connection.library.find('\0') != std::string::npos ||
        (bool(connection.java_vm) != bool(connection.java_context)) ||
        (!sdk && (connection.java_vm || connection.java_context || connection.isolated_sdk_namespace))) return -EINVAL;
    const char* name = connection.library.empty()
        ? (sdk ? "libqxrcamclient.so" : "libqvrcamera_client.qti.so") : connection.library.c_str();
    void* library = connection.isolated_sdk_namespace ? OpenSystemSdk(name, library_error_)
        : dlopen(name, RTLD_NOW | RTLD_LOCAL);
    if (!library) {
        if (library_error_.empty()) {
            const char* detail = dlerror();
            library_error_ = detail ? detail : "Camera client library could not be loaded";
        }
        return -ENOENT;
    }
    if (sdk) {
        using Create = SdkHelper* (*)(void*, void*, const char*);
        const auto create = reinterpret_cast<Create>(dlsym(library,
            "_Z19QXRCamClient_CreateP7_JavaVMP8_jobjectPKc"));
        const auto attach = reinterpret_cast<SdkHelper* (*)(SdkHelper*, const char*)>(dlsym(library,
            "_Z25QXRCamClient_AttachCameraP25qvrcamera_client_helper_tPKc"));
        if (!create || !attach) { dlclose(library); return -EPROTONOSUPPORT; }
        if (!connection.java_vm) {
            // The original null-JavaVM route waits on this native broker, NOT
            // directly on IQXRCamService. Avoid entering its unbounded wait
            // when the broker is absent. A found broker may still die/race.
            using Check = void* (*)(const char*);
            using Release = void (*)(void*);
            using Ping = int (*)(void*);
            const auto check = reinterpret_cast<Check>(dlsym(library, "AServiceManager_checkService"));
            const auto release = reinterpret_cast<Release>(dlsym(library, "AIBinder_decStrong"));
            const auto ping = reinterpret_cast<Ping>(dlsym(library, "AIBinder_ping"));
            if (!check || !release || !ping) { dlclose(library); return -ENOSYS; }
            void* broker = check("com.qualcomm.qti.xrbootstrap.XRBootStrapService");
            if (!broker) { dlclose(library); return -ENOTCONN; }
            // SDK fromBinder dereferences its result without a null check.
            // Do not enter that factory when Binder IPC is denied/dead, even
            // if service-manager lookup itself was permitted.
            const int reachable = ping(broker);
            release(broker);
            if (reachable != 0) { dlclose(library); return reachable; }
        }
        SdkHelper* helper = create(connection.java_vm, connection.java_context, "");
        if (!helper) { dlclose(library); return -ENOTCONN; }
        const auto* api = static_cast<const Interface<ClientOps>*>(helper->api);
        // The helper/first two ownership slots are the SDK ABI prefix; reject
        // unsupported operational versions before invoking their methods.
        if (!api || !api->ops || !api->ops->destroy || !helper->native) {
            std::free(helper);
            dlclose(library);
            return -EPROTO;
        }
        if (api->version != client_api_version || !api->ops->enumerate || !api->ops->attach) {
            api->ops->destroy(helper->native);
            std::free(helper);
            dlclose(library);
            return -EPROTONOSUPPORT;
        }
        library_ = library;
        client_ops_ = api->ops;
        client_ = helper->native;
        sdk_client_ = helper;
        sdk_attach_ = attach;
        return 0;
    }
    const auto get_client = reinterpret_cast<const Interface<ClientOps>* (*)()>(
        dlsym(library, "getQvrCameraClientInstance"));
    const auto get_device = reinterpret_cast<const Interface<DeviceOps>* (*)()>(
        dlsym(library, "getQvrCameraDeviceInstance"));
    const auto* client = get_client ? get_client() : nullptr;
    const auto* device = get_device ? get_device() : nullptr;
    if (!client || client->version != client_api_version || !client->ops ||
            !device || device->version != device_api_version || !device->ops) {
        dlclose(library);
        return -EPROTONOSUPPORT;
    }
    const auto& c = *client->ops;
    const auto& d = *device->ops;
    if (!c.create || !c.destroy || !c.attach || !c.enumerate || !ValidDeviceOps(&d)) {
        dlclose(library);
        return -EPROTONOSUPPORT;
    }
    client_ = c.create();
    if (!client_) {
        dlclose(library);
        return -ENOTCONN;
    }
    library_ = library;
    client_ops_ = &c;
    device_ops_ = &d;
    return 0;
}

int QvrCamera::ListCameras(std::vector<std::string>& names) {
    names.clear();
    if (!client_) {
        return -ENOTCONN;
    }
    if (device_) {
        return -EBUSY;
    }
    camera_names_.clear();
    uint32_t count = 0;
    int result = client_ops_->enumerate(client_, 0, &count, nullptr);
    if (result != 0) {
        return result;
    }
    if (count == 0 || count > 32) {
        return count == 0 ? -ENODEV : -EOVERFLOW;
    }
    std::vector<NativeCameraProperties> properties(count);
    result = client_ops_->enumerate(client_, count, &count, properties.data());
    if (result != 0) {
        return result;
    }
    if (count == 0 || count > properties.size()) {
        return count == 0 ? -ENODEV : -EOVERFLOW;
    }
    std::vector<std::string> found;
    for (uint32_t index = 0; index < count; ++index) {
        const auto& name = properties[index].name;
        const auto end = std::find(name.begin(), name.end(), '\0');
        if (end == name.begin() || end == name.end()) {
            return -EPROTO;
        }
        found.emplace_back(name.begin(), end);
    }
    camera_names_ = found;
    names = std::move(found);
    return 0;
}

int QvrCamera::Start(const std::string& camera_name) {
    if (!client_) {
        return -ENOTCONN;
    }
    if (device_) {
        return -EBUSY;
    }
    if (camera_name.empty() || camera_name.find('\0') != std::string::npos) {
        return -EINVAL;
    }
    if (camera_names_.empty()) {
        std::vector<std::string> names;
        const int result = ListCameras(names);
        if (result != 0) {
            return result;
        }
    }
    if (std::find(camera_names_.begin(), camera_names_.end(), camera_name) == camera_names_.end()) {
        return -ENODEV;
    }
    SdkHelper* sdk_device = nullptr;
    void* device = nullptr;
    if (sdk_client_) {
        sdk_device = sdk_attach_(sdk_client_, camera_name.c_str());
        if (!sdk_device) return -ENODEV;
        const auto* api = static_cast<const Interface<DeviceOps>*>(sdk_device->api);
        if (!api || !api->ops || !api->ops->detach || !sdk_device->native) {
            std::free(sdk_device);
            return -EPROTO;
        }
        if (api->version != device_api_version || !ValidDeviceOps(api->ops)) {
            api->ops->detach(sdk_device->native);
            std::free(sdk_device);
            return -EPROTONOSUPPORT;
        }
        device_ops_ = api->ops;
        device = sdk_device->native;
    } else {
        device = client_ops_->attach(client_, camera_name.c_str());
    }
    if (!device) {
        return -ENODEV;
    }
    const int result = device_ops_->start(device);
    if (result != 0) {
        device_ops_->detach(device);
        std::free(sdk_device);
        return result;
    }
    device_ = device;
    sdk_device_ = sdk_device;
    if (sdk_device_ && (camera_name == "tracking" || camera_name == "ctrl-tracking" || camera_name == "rgb")) {
        char fingerprint[PROP_VALUE_MAX]{};
        __system_property_get("ro.vendor.build.fingerprint", fingerprint);
        Dl_info image{};
        const auto* vtable = *static_cast<const uintptr_t* const*>(client_);
        if (std::string_view(fingerprint) == "Lenovo/kona:11/RKQ1.231213.001/1154:user/release-keys" &&
                dladdr(reinterpret_cast<const void*>(sdk_attach_), &image) && image.dli_fbase) {
            const auto base = reinterpret_cast<uintptr_t>(image.dli_fbase);
            // Match the reviewed native client vtable before using its
            // descriptor slot. The build additionally pins the complete SDK.
            if (reinterpret_cast<uintptr_t>(vtable) == base + 0x4da40 &&
                    vtable[0xa0 / sizeof(uintptr_t)] == base + 0x9640 &&
                    reinterpret_cast<uintptr_t>(device_ops_) == base + 0x4f248) {
                if (camera_name == "rgb") tracking_ring_ids_ = rgb_rings;
                else if (camera_name == "tracking") tracking_ring_ids_ = {0x33, 0x37};
                else tracking_ring_ids_ = {0x32, 0x36};
            }
        }
    }
    return 0;
}

int QvrCamera::GetLayout(QvrCameraLayout& layout) const {
    layout = {};
    if (!device_) {
        return -ENOTCONN;
    }
    const auto read = [this](const char* parameter, std::string& result) {
        std::array<char, 64> buffer{};
        uint32_t length = buffer.size();
        const int status = device_ops_->get_parameter(device_, parameter, &length, buffer.data());
        if (status != 0) {
            return status;
        }
        const auto end = std::find(buffer.begin(), buffer.end(), '\0');
        if (length > buffer.size() || end == buffer.begin() || end == buffer.end()) {
            return -EPROTO;
        }
        result.assign(buffer.begin(), end);
        return 0;
    };
    QvrCameraLayout current;
    int result = read("qvrcamdevice_frame_format", current.format);
    if (result == 0) {
        result = read("qvrcamdevice_image_arrangement", current.arrangement);
    }
    if (result == 0) {
        layout = std::move(current);
    }
    return result;
}

int QvrCamera::GetStreamFrameRate(uint32_t& frames_per_second) {
    if (!device_) return -ENOTCONN;
    // The legacy default stream does not initialize the CreateStream rate
    // fields. Measure the active rate from verified sensor timestamps and
    // native frame counters on the exact stream the adapter will consume.
    if (!sdk_device_ || !tracking_ring_ids_[0] || tracking_ring_ids_ == rgb_rings) return -ENOTSUP;
    struct Observation {
        int32_t number = -1;
        uint64_t capture_ns = 0;
    };
    constexpr auto capture = +[](void* destination, const QvrCameraFrame& frame) noexcept -> int {
        QvrCameraTiming timing{};
        const int result = DecodeQvrCameraTiming(frame.timestamp, frame.metadata, timing);
        if (!result) {
            *static_cast<Observation*>(destination) = {frame.number, timing.exposure_midpoint_native_ns};
        }
        return result;
    };
    // Trinity's tracking camera profile supports 60..90 fps. The native
    // stereo scheduler alternates short/long intervals in observed captures.
    // Compare three non-overlapping even-frame windows to reject a stream
    // that is changing rate instead of reporting one transient interval.
    constexpr int min_rate = 60;
    constexpr int max_rate = 90;
    constexpr int window_frames = 12;
    constexpr double max_rate_error = 0.25;
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(2);
    Observation begin;
    Observation previous;
    int accepted_rate = 0;
    int windows = 0;
    while (std::chrono::steady_clock::now() < deadline && windows < 3) {
        Observation current;
        const int result = ReadLatest(capture, &current);
        if (result == -EAGAIN) {
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
            continue;
        }
        if (result) return result;
        if (current.number < 0 || (previous.number >= 0 &&
                (current.number <= previous.number || current.capture_ns <= previous.capture_ns)))
            return -EPROTO;
        previous = current;
        if (begin.number < 0) {
            begin = current;
            continue;
        }
        const int32_t span = current.number - begin.number;
        if (span < window_frames || span % 2) continue;
        const double rate = 1e9 * span / static_cast<double>(current.capture_ns - begin.capture_ns);
        if (rate < min_rate - max_rate_error || rate > max_rate + max_rate_error)
            return -ERANGE;
        const int nominal = static_cast<int>(std::round(rate));
        __android_log_print(ANDROID_LOG_INFO, "VrxQvrCamera",
            "native capture fps=%.6f frames=%d exposure_midpoint_delta_ns=%llu",
            rate, span, static_cast<unsigned long long>(current.capture_ns - begin.capture_ns));
        if (std::abs(rate - nominal) > max_rate_error || (windows && nominal != accepted_rate))
            return -ENODATA;
        accepted_rate = nominal;
        begin = current;
        ++windows;
    }
    if (windows != 3) return -ETIMEDOUT;
    frames_per_second = static_cast<uint32_t>(accepted_rate);
    return 0;
}

int SplitQvrCameraY8(const QvrCameraFrame& frame, const QvrCameraLayout& layout,
                     const QvrCameraCalibration& sensor, std::array<QvrCameraPlane, 2>& planes) {
    planes = {};
    if (layout.format != "y8" || (layout.arrangement != "horizontal" && layout.arrangement != "vertical")) {
        return -ENOTSUP;
    }
    const bool horizontal = layout.arrangement == "horizontal";
    const size_t width = sensor.width;
    const size_t height = sensor.height;
    if (!width || !height || frame.width != uint64_t{width} * (horizontal ? 2 : 1) ||
            frame.height != uint64_t{height} * (horizontal ? 1 : 2)) {
        return -EINVAL;
    }
    const size_t stride = frame.width;
    if (frame.height > std::numeric_limits<size_t>::max() / stride || frame.pixels.size() <= 0 ||
            static_cast<size_t>(frame.pixels.size()) != stride * frame.height) {
        return -ENOTSUP;
    }
    const size_t extent = (height - 1) * stride + width;
    const size_t offset = horizontal ? width : height * stride;
    planes = {{{frame.pixels.first(extent), frame.width}, {frame.pixels.subspan(offset, extent), frame.width}}};
    return 0;
}

int CopyQvrCameraY8(const QvrCameraFrame& frame, const QvrCameraLayout& layout,
                    const QvrCameraCalibration& sensor, std::span<uint8_t> first,
                    std::span<uint8_t> second) {
    std::array<QvrCameraPlane, 2> planes;
    const int status = SplitQvrCameraY8(frame, layout, sensor, planes);
    if (status != 0) {
        return status;
    }
    const size_t width = sensor.width;
    const size_t height = sensor.height;
    if (height > std::numeric_limits<size_t>::max() / width || first.size() <= 0 || second.size() <= 0 ||
            static_cast<size_t>(first.size()) != width * height || static_cast<size_t>(second.size()) != width * height) {
        return -EINVAL;
    }
    const auto overlaps = [](const uint8_t* a, size_t a_size, const uint8_t* b, size_t b_size) {
        const auto left = reinterpret_cast<uintptr_t>(a);
        const auto right = reinterpret_cast<uintptr_t>(b);
        return left <= right ? right - left < a_size : left - right < b_size;
    };
    if (overlaps(first.data(), first.size(), second.data(), second.size()) ||
        overlaps(first.data(), first.size(), frame.pixels.data(), frame.pixels.size()) ||
        overlaps(second.data(), second.size(), frame.pixels.data(), frame.pixels.size())) return -EINVAL;
    for (size_t row = 0; row < height; ++row) {
        std::copy_n(planes[0].pixels.data() + row * planes[0].stride, width, first.data() + row * width);
        std::copy_n(planes[1].pixels.data() + row * planes[1].stride, width, second.data() + row * width);
    }
    return 0;
}

int QvrCamera::CaptureStatus() const {
    if (!device_) return -ENOTCONN;
    uint32_t state = 0;
    const int state_result = device_ops_->state(device_, &state);
    if (state_result != 0) {
        return state_result;
    }
    switch (static_cast<CameraState>(state)) {
    case CameraState::started:
        return 0;
    case CameraState::initializing:
    case CameraState::ready:
    case CameraState::starting:
        return -EAGAIN;
    case CameraState::disconnected:
        return -ENOTCONN;
    case CameraState::stopping:
        return -ESHUTDOWN;
    case CameraState::error:
        return -EIO;
    default:
        return -EPROTO;
    }
}

int QvrCamera::WaitForStart() const {
    return WaitForStart(std::chrono::steady_clock::now() + std::chrono::seconds(2));
}

int QvrCamera::WaitForStart(std::chrono::steady_clock::time_point deadline) const {
    int result = CaptureStatus();
    while (result == -EAGAIN) {
        const auto now = std::chrono::steady_clock::now();
        if (now >= deadline) return -ETIMEDOUT;
        std::this_thread::sleep_until(std::min(deadline, now + std::chrono::milliseconds(10)));
        result = CaptureStatus();
    }
    return result;
}

int QvrCamera::ReadColorPair(ConsumeQvrColorPair consume, void* context) {
    if (!consume) return -EINVAL;
    if (!device_) return -ENOTCONN;
    if (!sdk_device_ || tracking_ring_ids_ != rgb_rings || !device_ops_->get_frame_ex)
        return -ENOTSUP;
    int status = CaptureStatus();
    if (status) return status;
    Input input{};
    input.number = -1;
    status = device_ops_->current_frame(device_, &input.number);
    if (status) return CurrentFrameStatus(status, input.number);
    if (input.number <= last_frame_) return -EAGAIN;
    const int32_t requested = input.number;
    Output frame{};
    Image image{};
    std::array<Hardware, 2> records{};
    frame.images = &image;
    frame.hardware.capacity = records.size();
    frame.hardware.records = records.data();
    QvrColorPair pair{};
    status = MeasureFrameRead(pair.clocks, [&] {
        return device_ops_->get_frame_ex(device_, &input, &frame);
    });
    // GetFrameEx releases internally on acquisition failure.
    if (status) return status;
    if (frame.number < 0) { Stop(); return -EPROTO; }
    const auto deliver = [&]() -> int {
        if (pair.clocks.status) return pair.clocks.status;
        if (frame.number < requested) return -ESTALE;
        if (!frame.timestamp || !frame.exposure || frame.iso <= 0) return -ENODATA;
        if (frame.image_count != 1 || frame.hardware.count != records.size() ||
                frame.hardware.records != records.data() || frame.images != &image) return -EPROTO;
        for (size_t i = 0; i < records.size(); ++i) {
            const auto& record = records[i];
            if ((record.flags != 1 && record.flags != 3) || !record.buffer || !record.sdk_mapping)
                return -EPROTO;
            pair.buffers[i] = record.buffer;
            pair.sdk_mappings[i] = record.sdk_mapping;
        }
        if (pair.buffers[0] == pair.buffers[1]) return -EPROTO;
        pair.number = frame.number;
        pair.timestamps[0] = frame.timestamp;
        pair.exposures[0] = {frame.exposure, frame.iso};
        pair.readouts[0] = {frame.sensor_skew, frame.output_skew};
        int result = ReadSecondaryExposure(frame.number, pair.exposures[1]);
        if (!result) {
            result = ReadTrackingPairTimestamp(frame.number, frame.timestamp,
                pair.exposures[1], pair.timestamps[1], &pair);
            if (result) {
                __android_log_print(ANDROID_LOG_ERROR, "VrxQvrCamera",
                    "color pair frame=%d stage=timing result=%d", frame.number,
                    result);
            }
        } else {
            __android_log_print(ANDROID_LOG_ERROR, "VrxQvrCamera",
                "color pair frame=%d stage=secondary result=%d", frame.number,
                result);
        }
        const int consumed = result ? result : consume(context, pair);
        if (result) return result;
        return consumed;
    };
    status = deliver();
    const int released = device_ops_->release_frame(device_, frame.number);
    if ((status && status != -EAGAIN) || released) {
        __android_log_print(ANDROID_LOG_ERROR, "VrxQvrCamera",
            "color pair frame=%d consume=%d release=%d last=%d", frame.number,
            status, released, last_frame_);
    }
    if (released) {
        color_release_failed_ = true;
        Stop();
        return released;
    }
    last_frame_ = std::max(last_frame_, frame.number);
    return status;
}

namespace {
// Bounded short-exposure components, in per-eye sensor pixels. A reflection
// can be bright too. Only offline stereo/rig checks may associate a marker.
struct ShortExposureSpots {
    struct Spot {
        unsigned left, right, top, bottom, sx, sy, count;
    };
    std::array<Spot, 48> spots;
    unsigned used = 0;
    bool overflow = false;

    void Add(unsigned x, unsigned y) {
        if (overflow) return;
        for (unsigned i = used; i > 0; --i) {
            auto& s = spots[i-1];
            if (s.bottom + 1 < y || x + 1 < s.left || x > s.right + 1) continue;
            s.left = std::min(s.left, x);
            s.right = std::max(s.right, x);
            s.bottom = y;
            s.sx += x;
            s.sy += y;
            ++s.count;
            return;
        }
        if (used == spots.size()) { overflow = true; return; }
        spots[used++] = {x, x, y, y, x, y, 1};
    }

    void Format(char (&buffer)[768]) const {
        size_t pos = 0;
        if (!overflow) for (unsigned i = 0; i < used; ++i) {
            const auto& s = spots[i];
            if (s.count < 3 || s.count > 180 || s.right-s.left > 15 || s.bottom-s.top > 15)
                continue;
            const int n = std::snprintf(buffer+pos, sizeof(buffer)-pos, "%s%u,%u",
                pos ? ";" : "", (10*s.sx+s.count/2)/s.count, (10*s.sy+s.count/2)/s.count);
            if (n <= 0 || size_t(n) >= sizeof(buffer)-pos) { pos = 0; break; }
            pos += size_t(n);
        }
        if (!pos) { buffer[0] = '-'; buffer[1] = 0; }
    }
};

struct TrackingLightStats {
    unsigned peaks[2]{}, bright[2]{}, maximum[2]{};
    uint32_t duration = 0;
    int32_t sensitivity = 0;
    ShortExposureSpots dots[2];
    uint64_t mid = 0, peer = 0;

    void Observe(const QvrCameraFrame& frame, bool front) {
        if (frame.width != 1280 || frame.height != 480 || frame.pixels.size() != 1280 * 480 ||
                !frame.metadata.primary_sensitivity_iso) return;
        QvrCameraTiming timing{};
        if (DecodeQvrCameraTiming(frame.timestamp, frame.metadata, timing)) return;
        duration = timing.exposure_duration_ns;
        sensitivity = *frame.metadata.primary_sensitivity_iso;
        if (front && duration <= 500000 && sensitivity <= 150) {
            constexpr auto clock = QvrCameraTimestampSource::boottime;
            QvrCaptureMonotonic(timing.exposure_midpoint_native_ns, clock, frame.clocks, mid);
            if (frame.metadata.secondary_timestamp && frame.metadata.secondary_exposure) {
                QvrCaptureMonotonic(*frame.metadata.secondary_timestamp +
                    frame.metadata.secondary_exposure->duration_ns / 2, clock, frame.clocks, peer);
            }
        }
        constexpr int stride = 1280, delta = 5;
        for (int eye = 0; eye < 2; ++eye) {
            for (int y = delta; y < 480 - delta; ++y) {
                const auto* row = frame.pixels.data() + y * stride + eye * 640;
                for (int x = delta; x < 640 - delta; ++x) {
                    const int v = row[x];
                    if (unsigned(v) > maximum[eye]) maximum[eye] = v;
                    if (v < 128) continue;
                    ++bright[eye];
                    if (mid) dots[eye].Add(unsigned(x), unsigned(y));
                    if (v > row[x-1] && v >= row[x+1] && v > row[x-stride] && v >= row[x+stride] &&
                            v - row[x-delta] >= 64 && v - row[x+delta] >= 64 &&
                            v - row[x-delta*stride] >= 64 && v - row[x+delta*stride] >= 64)
                        ++peaks[eye];
                }
            }
        }
    }
};
}

int QvrCamera::ReadLatest(ConsumeQvrCameraFrame consume, void* context) {
    if (tracking_ring_ids_ == rgb_rings) return -ENOTSUP;
    if (!device_) return -ENOTCONN;
    if (!consume) return -EINVAL;
    std::shared_lock lease(tracking_leases, std::defer_lock);
    if (tracking_ring_ids_[0]) lease.lock();
    const bool stereo = tracking_ring_ids_[0] != 0;
    const int status = CaptureStatus();
    if (status) return NativeTrackingRead(status, stereo, "state");
    // Descriptor IPC can wait on another client's teardown. Finish both
    // mappings before selecting a frame or acquiring any native pixels.
    if (tracking_ring_ids_[0]) {
        const int mapped = MapTrackingRings();
        if (mapped) return NativeTrackingRead(mapped, stereo, "rings");
    }
    int32_t number = -1;
    const int latest = device_ops_->current_frame(device_, &number);
    if (stereo && CurrentFrameStatus(latest, number) == -EAGAIN) return -EAGAIN;
    if (latest != 0 || number < 0 || number == last_frame_) {
        return latest != 0 ? NativeTrackingRead(latest, stereo, "current") : -EAGAIN;
    }
    NativeFrame native{};
    QvrCameraClockSample clocks;
    const auto read_clock = [&clocks](clockid_t id, uint64_t& output) {
        const int status = ReadSensorClockNs(id, output);
        if (!clocks.status) clocks.status = status;
    };
    read_clock(CLOCK_MONOTONIC, clocks.read_begin_monotonic_ns);
    const int acquired = device_ops_->get_frame(device_, &number, nonblocking_frame, accept_newer_frame, &native);
    read_clock(CLOCK_MONOTONIC, clocks.read_end_monotonic_ns);
    read_clock(CLOCK_BOOTTIME, clocks.read_end_boottime_ns);
    read_clock(CLOCK_MONOTONIC, clocks.read_after_boottime_monotonic_ns);
    if (acquired != 0) {
        if (tracking_ring_ids_[0] && RetryDroppedFrame(acquired, dropped_frames_)) {
            ++dropped_frames_;
            last_frame_ = number;
            __android_log_print(ANDROID_LOG_WARN, "VrxQvrCamera",
                "skip unusable frame=%d consecutive=%u", number, dropped_frames_);
            return -EAGAIN;
        }
        return NativeTrackingRead(acquired, stereo, "acquire");
    }
    dropped_frames_ = 0;
    int result = -ENODATA;
    TrackingLightStats light{};
    bool incomplete_pair = false;
    if (native.number == number && number != last_frame_ && native.timestamp && native.pixels &&
            native.byte_count && native.width && native.height) {
        QvrCameraMetadata metadata{
            native.reserved_before_timestamp, native.exposure_metadata, native.format_metadata, {}, {}};
        int secondary_result = -ENOTSUP;
        int readout_result = -ENOTSUP;
        if (sdk_device_) {
            // Reviewed SDK 0x22d1c copies shared frame+0x188 to native+0x34,
            // i.e. format_metadata+8. Do not apply this extra field contract
            // to the separately implemented vendor client without evidence.
            int32_t sensitivity = 0;
            std::memcpy(&sensitivity, native.format_metadata.data() + 8, sizeof(sensitivity));
            if (sensitivity > 0) metadata.primary_sensitivity_iso = sensitivity;
            QvrCameraExposure secondary{};
            secondary_result = ReadSecondaryExposure(number, secondary);
            if (!secondary_result) {
                metadata.secondary_exposure = secondary;
                if (tracking_ring_ids_[0]) {
                    uint64_t secondary_time = 0;
                    const int timing = ReadTrackingPairTimestamp(number, native.timestamp, secondary, secondary_time);
                    if (!timing) metadata.secondary_timestamp = secondary_time;
                    metadata.secondary_timestamp_error = timing;
                    __android_log_print(ANDROID_LOG_VERBOSE, "VrxQvrCamera",
                        "tracking child frame=%d primary_ns=%llu secondary_ns=%llu result=%d", number,
                        static_cast<unsigned long long>(native.timestamp),
                        static_cast<unsigned long long>(secondary_time), timing);
                }
            }
            QvrCameraReadout readout{};
            readout_result = ReadPrimaryReadout(number, readout);
            if (!readout_result) metadata.primary_readout = readout;
        }
        const QvrCameraFrame frame{number, native.timestamp, native.width, native.height,
                                   {native.pixels, native.byte_count}, metadata, clocks};
        if (secondary_result && secondary_result != -ENODATA && secondary_result != -ENOTSUP)
            result = NativeTrackingRead(secondary_result, stereo, "exposure");
        else if (readout_result && readout_result != -ENOTSUP)
            result = NativeTrackingRead(readout_result, stereo, "readout");
        else {
            result = consume(context, frame);
            incomplete_pair = stereo && result == -EBADMSG;
            if (result && result != -ENOBUFS && result != -ESHUTDOWN && !incomplete_pair)
                __android_log_print(ANDROID_LOG_ERROR, "VrxMetaCameraSource",
                    "stereo consumer failed ring=%u frame=%d status=%d", tracking_ring_ids_[0], number, result);
            if (!result && stereo && number % 30 < 2 &&
                    __android_log_is_loggable(ANDROID_LOG_DEBUG, "VrxCompat", ANDROID_LOG_INFO))
                light.Observe(frame, tracking_ring_ids_[0] == 0x33);
        }
    }
    const int released = device_ops_->release_frame(device_, number);
    if (released != 0) {
        return NativeTrackingRead(released, stereo, "release");
    }
    if (incomplete_pair) {
        // Only advance after the SDK accepted the return. No image, IMU
        // timestamp or progress is published for this frame. The reader's
        // no-progress deadline still applies to repeated damaged frames.
        last_frame_ = number;
        return -EAGAIN;
    }
    if (light.mid) {
        char a[768], b[768];
        light.dots[0].Format(a);
        light.dots[1].Format(b);
        __android_log_print(ANDROID_LOG_INFO, "VrxCompat",
            "VrxCompat spots frame=%d mid=%llu peer=%llu a10=%s b10=%s",
            number, static_cast<unsigned long long>(light.mid),
            static_cast<unsigned long long>(light.peer), a, b);
    }
    if (light.duration)
        __android_log_print(ANDROID_LOG_INFO, "VrxCompat",
            "VrxCompat light stream=%s frame=%d exposure_ns=%u iso=%d max=%u,%u bright=%u,%u peaks=%u,%u",
            tracking_ring_ids_[0] == 0x33 ? "tracking" : "ctrl-tracking", number, light.duration,
            light.sensitivity, light.maximum[0], light.maximum[1], light.bright[0], light.bright[1],
            light.peaks[0], light.peaks[1]);
    if (result == 0) {
        last_frame_ = number;
    }
    return result;
}

int QvrCamera::Stop() {
    std::unique_lock detach(tracking_leases, std::defer_lock);
    // RGB owns rings 0x34/35, separate from both tracking pairs. Its
    // long SDK stop must not block all tracking readers. Keep sibling
    // tracking detaches exclusive, and serialize RGB against those detaches.
    std::shared_lock rgb_stop(tracking_leases, std::defer_lock);
    if (tracking_ring_ids_ == rgb_rings) rgb_stop.lock();
    else if (tracking_ring_ids_[0]) detach.lock();
    dropped_frames_ = 0;
    CloseTrackingRings();
    if (!device_) {
        return 0;
    }
    const int result = device_ops_->stop(device_);
    device_ops_->detach(device_);
    std::free(sdk_device_);
    sdk_device_ = nullptr;
    device_ = nullptr;
    last_frame_ = -1;
    if (result) {
        __android_log_print(
            ANDROID_LOG_WARN, "VrxQvrCamera",
            "native stop raw_result=%d client_detach=complete device_release=complete",
            result);
    }
    return result;
}

}  // namespace vrx
