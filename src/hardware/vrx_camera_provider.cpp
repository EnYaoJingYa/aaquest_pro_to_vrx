#include "vrx_camera_provider.h"

#include "vrx_camera_buffer.h"
#include "vrx_camera_factory_data.h"
#include "vrx_camera_limits.h"
#include "vrx_camera_signal.h"
#include "vrx_qvr_camera.h"

#include <android/log.h>
#include <cutils/ashmem.h>
#include <cutils/native_handle.h>
#include <fcntl.h>
#include <fmq/MessageQueue.h>
#include <hidl/HidlTransportSupport.h>
#include <hwbinder/IPCThreadState.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

#include <algorithm>
#include <array>
#include <atomic>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <cstring>
#include <deque>
#include <iomanip>
#include <limits>
#include <list>
#include <locale>
#include <map>
#include <memory>
#include <mutex>
#include <new>
#include <sstream>
#include <string>
#include <string_view>
#include <thread>
#include <utility>
#include <vector>

namespace vrx {
namespace {
namespace sensors = ::vendor::oculus::hardware::sensors::V1_0;
using ::android::hardware::hidl_handle;
using ::android::hardware::hidl_string;
using ::android::hardware::hidl_vec;
using ::android::hardware::kSynchronizedReadWrite;
using ::android::hardware::MessageQueue;
using ::android::hardware::Return;
using ::android::hardware::hidl_death_recipient;
using ::android::hardware::interfacesEqual;
using ::android::hardware::IPCThreadState;
using ::android::sp;
using ::android::wp;

constexpr char kTag[] = "VrxCameraProvider";
constexpr char kQvrLibrary[] =
    "/system_ext/lib64/vrx_camera/libqvrcamera_client.qti.so";
constexpr uint32_t kEyeWidth = 640;
constexpr uint32_t kEyeHeight = 480;
constexpr uint32_t kBuffersPerCamera = 8;
constexpr uint32_t kFrameTypeWorld = 10;
constexpr uint32_t kStreamType = 0;
constexpr double kUnityGainIso = 100.0;
constexpr uint64_t kMaxExposureSpreadNs = 1'000'000;
constexpr uint64_t kMaxTrackingSpreadNs = 100'000;
constexpr uint64_t kMaxMonochromeSpreadNs = 20'000;
constexpr uint64_t kNoPublicationTimeoutMs = 3000;
constexpr uint64_t kFirstFrameTimeoutMs = 3000;
constexpr uint64_t kClockBracketMaxNs = 50'000;
constexpr std::array<const char*, 8> kPurposes{
    "iot", "hand", "object", "iobt", "mr_monochrome", "active_slots",
    "constellation", "ambient_controller"};
constexpr std::array<uint8_t, 4> kFrameTags{1, 0, 1, 0};

using FrameQueue = MessageQueue<sensors::FrameSet, kSynchronizedReadWrite>;
using RecycleQueue =
    MessageQueue<sensors::FrameSetRecycleInfo, kSynchronizedReadWrite>;

uint64_t MonotonicMs() {
    timespec now{};
    if (clock_gettime(CLOCK_MONOTONIC, &now) != 0) return 0;
    return static_cast<uint64_t>(now.tv_sec) * 1000u +
           static_cast<uint64_t>(now.tv_nsec) / 1000000u;
}

uint8_t SlotMask(std::string_view purpose) {
    if (purpose == "constellation") return 0x0a;
    if (purpose == "object" || purpose == "ambient_controller") return 0x05;
    if (purpose == "iot" || purpose == "hand" || purpose == "iobt" ||
        purpose == "mr_monochrome") {
        return 0x05;
    }
    if (purpose == "active_slots") return 0x0f;
    return 0;
}

bool IsKnownPurpose(std::string_view value) {
    return std::find_if(kPurposes.begin(), kPurposes.end(), [value](const char* item) {
               return std::string_view(item) == value;
           }) != kPurposes.end();
}

std::string_view View(const hidl_string& value) {
    return {value.c_str(), value.size()};
}

bool IsFixedPulse(uint32_t duration_ns, int32_t iso) {
    // Lenovo 1154 trinity.txt: auto,300000:100, quantized to 16 lines and ISO 98.
    return duration_ns == 309344 && iso == 98;
}

struct SensorClockOffset {
    uint64_t lower_ns = 0;
    uint64_t upper_ns = 0;

    int ToMonotonic(uint64_t capture_boottime_ns, uint64_t& output) const {
        const uint64_t offset = lower_ns + (upper_ns - lower_ns) / 2;
        if (capture_boottime_ns <= offset) return -ESTALE;
        output = capture_boottime_ns - offset;
        return 0;
    }
};

int ComputeClockOffset(uint64_t before_monotonic, uint64_t boottime_after,
                       uint64_t after_monotonic, SensorClockOffset& output) {
    if (!before_monotonic || boottime_after < before_monotonic ||
        after_monotonic < before_monotonic) {
        return -ENODATA;
    }
    if (after_monotonic - before_monotonic > kClockBracketMaxNs) return -EAGAIN;
    output.lower_ns =
        boottime_after > after_monotonic ? boottime_after - after_monotonic : 0;
    output.upper_ns = boottime_after - before_monotonic;
    return 0;
}

class SensorBootClock {
public:
    int Observe(uint64_t boottime, uint64_t after_monotonic,
                const SensorClockOffset& offset) {
        if (has_epoch_) {
            const uint64_t lower = std::max(epoch_.lower_ns, offset.lower_ns);
            const uint64_t upper = std::min(epoch_.upper_ns, offset.upper_ns);
            if (after_monotonic <= last_observation_ns_) {
                return lower <= upper ? 0 : -ESTALE;
            }
            if (lower <= upper) {
                epoch_ = {lower, upper};
                last_observation_ns_ = after_monotonic;
                return 0;
            }
            if (offset.upper_ns < epoch_.lower_ns) return -ESTALE;
            discard_through_ns_ = boottime;
        }
        epoch_ = offset;
        has_epoch_ = true;
        last_observation_ns_ = after_monotonic;
        return 0;
    }

    int ToMonotonic(uint64_t capture_boottime, uint64_t& output) const {
        if (!has_epoch_) return -ENODATA;
        if (capture_boottime <= discard_through_ns_) return -ESTALE;
        return epoch_.ToMonotonic(capture_boottime, output);
    }

    uint64_t DiscardThrough() const { return discard_through_ns_; }

private:
    bool has_epoch_ = false;
    SensorClockOffset epoch_{};
    uint64_t last_observation_ns_ = 0;
    uint64_t discard_through_ns_ = 0;
};

int AlignCaptureTime(uint64_t capture, uint64_t arrival, int64_t offset,
                     uint64_t& aligned) {
    if (!capture || !arrival) return -ENODATA;
    if (capture > arrival) return -ESTALE;
    if (offset >= 0) {
        const uint64_t advance = static_cast<uint64_t>(offset);
        if (advance > arrival - capture) return -ESTALE;
        aligned = capture + advance;
    } else {
        const uint64_t delay = static_cast<uint64_t>(-(offset + 1)) + 1;
        if (delay >= capture) return -ESTALE;
        aligned = capture - delay;
    }
    return 0;
}

bool ExposureCenter(uint64_t aligned_start, uint64_t duration_ns,
                    uint64_t arrival, uint64_t& midpoint) {
    if (!aligned_start || !duration_ns || aligned_start > arrival ||
        duration_ns / 2 > arrival - aligned_start) {
        return false;
    }
    midpoint = aligned_start + duration_ns / 2;
    return true;
}

int CloneHandle(const native_handle* source, hidl_handle& output) {
    if (!source || source->version != sizeof(native_handle_t) ||
        source->numFds <= 0 || source->numInts < 0 ||
        source->numFds > 1024 || source->numInts > 4096) {
        return -EINVAL;
    }
    errno = 0;
    native_handle_t* copy = native_handle_clone(source);
    if (!copy) return errno ? -errno : -ENOMEM;
    for (int i = 0; i < copy->numFds; ++i) {
        const int flags = fcntl(copy->data[i], F_GETFD);
        if (flags < 0 ||
            fcntl(copy->data[i], F_SETFD, flags | FD_CLOEXEC) < 0) {
            const int error = errno ? -errno : -EIO;
            native_handle_close(copy);
            native_handle_delete(copy);
            return error;
        }
    }
    output.setTo(copy, true);
    return 0;
}

int TextRegion(const char* name, std::string_view text, int& fd_out) {
    if (text.size() >= static_cast<size_t>(std::numeric_limits<int>::max())) {
        return -EOVERFLOW;
    }
    if (text.find('\0') != std::string_view::npos) return -EINVAL;
    const size_t length = text.size() + 1;
    const int fd = ashmem_create_region(name, length);
    if (fd < 0) return -errno;
    void* mapping = mmap(nullptr, length, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (mapping == MAP_FAILED) {
        const int error = -errno;
        close(fd);
        return error;
    }
    if (!text.empty()) memcpy(mapping, text.data(), text.size());
    static_cast<char*>(mapping)[text.size()] = '\0';
    if (munmap(mapping, length) != 0) {
        const int error = -errno;
        close(fd);
        return error;
    }
    if (ashmem_set_prot_region(fd, PROT_READ) != 0) {
        const int error = -errno;
        close(fd);
        return error;
    }
    fd_out = fd;
    return 0;
}

int MakeCalibrationHandle(std::string_view factory, std::string_view online,
                          hidl_handle& output) {
    if (factory.empty()) return -ENODATA;
    int fds[2] = {-1, -1};
    int result = TextRegion("vrx-camera-factory", factory, fds[0]);
    if (!result) result = TextRegion("vrx-camera-online", online, fds[1]);
    if (result) {
        if (fds[0] >= 0) close(fds[0]);
        if (fds[1] >= 0) close(fds[1]);
        return result;
    }
    native_handle_t* handle = native_handle_create(2, 0);
    if (!handle) {
        close(fds[0]);
        close(fds[1]);
        return -ENOMEM;
    }
    handle->data[0] = fds[0];
    handle->data[1] = fds[1];
    hidl_handle ready;
    ready.setTo(handle, true);
    output = ready;
    return 0;
}

void JsonString(std::ostringstream& out, std::string_view value) {
    out << '"';
    for (const unsigned char ch : value) {
        switch (ch) {
        case '"': out << "\\\""; break;
        case '\\': out << "\\\\"; break;
        case '\b': out << "\\b"; break;
        case '\f': out << "\\f"; break;
        case '\n': out << "\\n"; break;
        case '\r': out << "\\r"; break;
        case '\t': out << "\\t"; break;
        default:
            if (ch < 0x20) {
                out << "\\u" << std::hex << std::setw(4) << std::setfill('0')
                    << static_cast<unsigned>(ch) << std::dec;
            } else {
                out << static_cast<char>(ch);
            }
            break;
        }
    }
    out << '"';
}

struct PairLimits {
    double min_exposure_s = 0;
    double max_exposure_s = 0;
    double min_gain = 0;
    double max_gain = 0;
};

struct WorldMux {
    struct Observer {
        sp<sensors::IFrameConfigCallback> callback;
        sensors::MuxState initial{};
    };

    std::mutex mutex;
    std::atomic<uint32_t> active{0};
    std::array<std::weak_ptr<Observer>, 32> observers{};

    static const char* ModeName(uint8_t index) {
        return index ? "handsAndControllers" : "handTracking";
    }

    static void Describe(sensors::MuxState& state, uint32_t word) {
        state.mode_index = static_cast<uint8_t>(word);
        state.mode_sequence_id = static_cast<uint16_t>(word >> 8);
        state.mode.name = ModeName(state.mode_index);
    }
};

struct Platform {
    std::shared_ptr<WorldMux> mux = std::make_shared<WorldMux>();
    std::mutex limits_mutex;
    bool limits_loaded = false;
    int limits_status = 0;
    CameraHardwareLimits limits[4]{};
    std::mutex calibration_mutex;
    std::string calibration_json;

    int EnsureLimits() {
        std::lock_guard lock(limits_mutex);
        if (limits_loaded) return limits_status;
        limits_status = ReadTrackingCameraHardwareLimits(limits);
        if (!limits_status) {
            constexpr uint64_t period =
                1000000000ull / camera_factory::kFrameRateHz;
            for (size_t pair = 0; pair < 2; ++pair) {
                const auto& left = limits[2 * pair];
                const auto& right = limits[2 * pair + 1];
                const uint64_t min_e = std::max(left.min_exposure_ns, right.min_exposure_ns);
                uint64_t max_e = std::min(left.max_exposure_ns, right.max_exposure_ns);
                max_e = std::min(max_e, period);
                const uint32_t min_i = std::max(left.min_iso, right.min_iso);
                const uint32_t max_i = std::min(left.max_iso, right.max_iso);
                if (min_e > max_e || min_i == 0 || min_i > max_i) {
                    limits_status = -ERANGE;
                    break;
                }
            }
        }
        if (!limits_status) {
            __android_log_print(
                ANDROID_LOG_INFO, kTag,
                "tracking camera limits loaded exposure_ns=%llu..%llu/%llu..%llu "
                "iso=%u..%u/%u..%u",
                static_cast<unsigned long long>(limits[0].min_exposure_ns),
                static_cast<unsigned long long>(limits[0].max_exposure_ns),
                static_cast<unsigned long long>(limits[2].min_exposure_ns),
                static_cast<unsigned long long>(limits[2].max_exposure_ns),
                limits[0].min_iso, limits[0].max_iso, limits[2].min_iso,
                limits[2].max_iso);
        } else {
            __android_log_print(ANDROID_LOG_ERROR, kTag,
                                "tracking camera characteristics result=%d",
                                limits_status);
        }
        // Do not cache a transient failure: ICameraProvider may register
        // before the board's late_start Camera2 provider is available.
        limits_loaded = limits_status == 0;
        return limits_status;
    }

    PairLimits PairRange(size_t pair) const {
        PairLimits out{};
        const auto& left = limits[2 * pair];
        const auto& right = limits[2 * pair + 1];
        const uint64_t period = 1000000000ull / camera_factory::kFrameRateHz;
        const uint64_t min_e = std::max(left.min_exposure_ns, right.min_exposure_ns);
        const uint64_t max_e =
            std::min({left.max_exposure_ns, right.max_exposure_ns, period});
        const uint32_t min_i = std::max(left.min_iso, right.min_iso);
        const uint32_t max_i = std::min(left.max_iso, right.max_iso);
        out.min_exposure_s = static_cast<double>(min_e) * 1e-9;
        out.max_exposure_s = static_cast<double>(max_e) * 1e-9;
        out.min_gain = static_cast<double>(min_i) / kUnityGainIso;
        out.max_gain = static_cast<double>(max_i) / kUnityGainIso;
        return out;
    }

    int EnsureCalibration() {
        const int limits_result = EnsureLimits();
        if (limits_result) return limits_result;
        std::lock_guard lock(calibration_mutex);
        if (!calibration_json.empty()) return 0;
        std::ostringstream json;
        json.imbue(std::locale::classic());
        json << std::setprecision(std::numeric_limits<double>::max_digits10);
        json << R"({"FileFormat":{"Version":3,"Timestamp":)";
        JsonString(json, camera_factory::kCalibrationTimestamp);
        json << R"(,"UnixTime":)" << camera_factory::kCalibrationUnixTime
             << R"(,"Tags":[]},"CalibrationSource":"Factory","Serial":)";
        JsonString(json, camera_factory::kDeviceSerial);
        json << R"(,"DeviceClassInfo":{"DeviceClass":"FromFile","BuildVersion":"1154"})"
             << R"(,"AlgorithmName":"FISHEYE_4_PARAMETERS_to_KannalaBrandtK3")"
             << R"(,"AlgorithmVersion":"8")"
             << R"(,"OriginSpecification":{"Type":"CentralPupilFrameXRightYUpZBackward",)"
             << R"("ChildLabel":"VRX-nominal-CPF"},"CameraCalibrations":[)";
        const auto write_transform = [&json](const auto& lens) {
            json << R"({"Translation":[)" << lens.t[0] << ',' << lens.t[1]
                 << ',' << lens.t[2] << R"(],"UnitQuaternion":[)" << lens.q[3]
                 << ",[" << lens.q[0] << ',' << lens.q[1] << ',' << lens.q[2]
                 << "]]}";
        };
        const auto write_projection = [&json](const auto& lens) {
            json << R"({"Name":"KannalaBrandtK3","Params":[)"
                 << lens.focal_x << ',' << lens.focal_y << ',' << lens.center_x << ','
                 << lens.center_y << ',' << lens.radial[0] << ',' << lens.radial[1]
                 << ',' << lens.radial[2] << ',' << lens.radial[3] << "]}";
        };
        for (size_t i = 0; i < 4; ++i) {
            const auto& lens = camera_factory::kLenses[i];
            if (i) json << ',';
            json << R"({"Label":)";
            JsonString(json, lens.label);
            json << R"(,"SerialNumber":"","T_Device_Camera":)";
            write_transform(lens);
            json << R"(,"Projection":)";
            write_projection(lens);
            json << R"(,"TimeOffsetSec_Device_Camera":0.0})";
        }
        for (size_t i = 0; i < 2; ++i) {
            const auto& lens = camera_factory::kColorLenses[i];
            json << R"(,{"Label":)";
            JsonString(json, lens.label);
            json << R"(,"SerialNumber":"","T_Device_Camera":)";
            write_transform(lens);
            json << R"(,"Projection":)";
            write_projection(lens);
            json << R"(,"TimeOffsetSec_Device_Camera":0.0})";
        }
        json << R"(],"Config":{"Version":3,"DeviceClassInfo":{"DeviceClass":"FromFile",)"
             << R"("BuildVersion":"1154"},"ConfigCad":{"OriginSpecification":)"
             << R"({"Type":"CentralPupilFrameXRightYUpZBackward","ChildLabel":"VRX-nominal-CPF"},)"
             << R"("CameraCad":{)";
        for (size_t i = 0; i < 4; ++i) {
            const auto& lens = camera_factory::kLenses[i];
            if (i) json << ',';
            JsonString(json, lens.label);
            json << ":{\"T_Device_Camera\":";
            write_transform(lens);
            json << '}';
        }
        for (size_t i = 0; i < 2; ++i) {
            const auto& lens = camera_factory::kColorLenses[i];
            json << ',';
            JsonString(json, lens.label);
            json << ":{\"T_Device_Camera\":";
            write_transform(lens);
            json << '}';
        }
        json << R"(}},"SensorConfigs":{"CameraConfigs":{)";
        for (size_t i = 0; i < 4; ++i) {
            const auto& lens = camera_factory::kLenses[i];
            if (i) json << ',';
            JsonString(json, lens.label);
            json << R"(:{"StreamId":)" << i
                 << R"(,"Function":["InsideOutTracking"],"SensorAndLens":{)"
                 << R"("LensModelName":"liteon_ov7251","SensorModelName":"ov7251",)"
                 << R"("Shutter":{"Type":"Global"},"Resolution":{"Width":)"
                 << lens.width << R"(,"Height":)" << lens.height
                 << R"(},"ShotNoise":0.0,"ReadNoise":0.0,"PixelSizeMillimeter":)"
                 << limits[i].pixel_mm << R"(,"AveragePixelsPerRadian":)"
                 << (lens.focal_x + lens.focal_y) / 2.0
                 << R"(,"BitDepth":8,"DefaultProjection":)";
            write_projection(lens);
            json << "}}";
        }
        for (size_t i = 0; i < 2; ++i) {
            const auto& lens = camera_factory::kColorLenses[i];
            json << ',';
            JsonString(json, lens.label);
            json << R"(:{"StreamId":)" << (i + 4)
                 << R"(,"Function":["Rgb"],"SensorAndLens":{)"
                 << R"("LensModelName":"cmk_s5kjd1sp_xr","SensorModelName":"s5kjd1sp",)"
                 << R"("Shutter":{"Type":"Rolling","ReadOutTimeSec":)"
                 << static_cast<double>(lens.readout_ns) * 1e-9 << "}"
                 << R"(,"Resolution":{"Width":)" << lens.width
                 << R"(,"Height":)" << lens.height
                 << R"(},"ShotNoise":)" << lens.shot_noise
                 << R"(,"ReadNoise":)" << lens.read_noise
                 << R"(,"PixelSizeMillimeter":)" << lens.pixel_mm
                 << R"(,"AveragePixelsPerRadian":)"
                 << (lens.focal_x + lens.focal_y) / 2.0
                 << R"(,"BitDepth":8,"DefaultProjection":)";
            write_projection(lens);
            json << "}}";
        }
        json << "}}}";
        json << '}';
        std::string ready = json.str();
        if (!json || ready.empty()) return -EIO;
        calibration_json = std::move(ready);
        return 0;
    }
};

}  // namespace

class CameraStream;

namespace {

class CameraStream final : public sensors::ICameraStream {
public:
    CameraStream(std::shared_ptr<Platform> platform, std::string purpose,
                 bool monochrome);
    ~CameraStream() override;

    Return<void> getMetadata(MetadataCallback callback) override;
    Return<sensors::Result> writeSessionOcalData(
        const hidl_string&, const hidl_vec<uint8_t>&) override;
    Return<void> prepareStream(const sp<sensors::ISensorClient>& client,
                               const sensors::CameraFrameDescriptor& frames,
                               const sensors::FmqConfig& notification,
                               PrepareCallback callback) override;
    Return<void> getConfiguration(const sp<sensors::ISensorClient>& client,
                                  ConfigurationCallback callback) override;
    Return<void> setConfigUpdateHandling(
        const sp<sensors::ISensorClient>& client,
        const sp<sensors::IFrameConfigCallback>& handler,
        ConfigUpdateCallback callback) override;
    Return<sensors::Result> streamControl(
        const sp<sensors::ISensorClient>& client,
        sensors::StreamCommand command) override;
    Return<sensors::Result> startOverridingExposureSettings(
        const sp<sensors::ISensorClient>&) override;
    Return<sensors::Result> stopOverridingExposureSettings(
        const sp<sensors::ISensorClient>&) override;
    Return<void> setExposureGain(
        const sp<sensors::ISensorClient>& client,
        const sensors::ExposureGainSettings& settings) override;
    Return<void> setPhaseOffset(uint64_t phase) override;
    Return<sensors::Result> setCameraSyncMode(sensors::CameraSyncMode) override;
    Return<sensors::Result> setResolution(
        const hidl_vec<sensors::Resolution>&) override;

private:
    enum class SlotState { free, writing, pending, published };
    struct Slot {
        std::array<std::unique_ptr<CameraImageBuffer>, 2> eyes;
        uint64_t generation = 0;
        SlotState state = SlotState::free;
    };
    struct Prepared {
        uint32_t slot = 0;
        uint64_t generation = 0;
        uint32_t native_number = 0;
        std::array<sensors::Frame, 2> frames{};
        std::array<uint64_t, 2> native_midpoint_ns{};
        std::array<uint64_t, 2> monotonic_midpoint_ns{};
        std::array<uint32_t, 2> duration_ns{};
        std::array<int32_t, 2> iso{};
        bool fixed_pulse = false;
    };
    struct Source {
        const char* name = nullptr;
        uint32_t first_camera_id = 0;
        uint32_t pair_index = 0;
        std::unique_ptr<qvr::Camera> camera;
        std::thread thread;
        std::atomic<bool> stop{false};
        std::array<Slot, kBuffersPerCamera> slots;
        std::deque<Prepared> pending;
        std::array<int64_t, 2> alignment_ns{};
        bool horizontal = true;
        SensorBootClock clock;
    };
    struct PublishedLease {
        uint32_t source = 0;
        uint32_t slot = 0;
        uint64_t generation = 0;
    };
    struct Death final : hidl_death_recipient {
        explicit Death(wp<CameraStream> value) : owner(std::move(value)) {}
        wp<CameraStream> owner;
        void serviceDied(uint64_t cookie, const wp<IBase>&) override {
            if (auto stream = owner.promote()) stream->OnClientDied(cookie);
        }
    };
    struct CaptureArgument {
        CameraStream* stream;
        size_t source;
    };

    bool Owns(const sp<sensors::ISensorClient>& client) const;
    int EnsureBuffersLocked();
    int ConfigureSource(size_t index);
    int StartCaptureLocked();
    void StopCaptureLocked(bool detach_client);
    void CaptureLoop(size_t index);
    int Consume(size_t source_index, const qvr::NativeFrame& native,
                const qvr::FrameDetails& details) noexcept;
    static int ConsumeCallback(void* context, const qvr::NativeFrame& native,
                               const qvr::FrameDetails& details) noexcept;
    bool HasFreeSlotLocked(size_t source) const;
    size_t ReserveSlotLocked(size_t source, uint64_t& generation);
    void DropSlotLocked(size_t source, size_t slot, uint64_t generation);
    void ClearPendingLocked();
    void DrainReturnsLocked();
    void PublishReadyLocked();
    void TryPublishLocked(std::array<Prepared, 2>& prepared, size_t count);
    int BuildConfigurationLocked(sensors::CameraStreamConfiguration& output);
    int BuildMuxStateLocked(sensors::MuxState& output);
    void OnClientDied(uint64_t cookie);
    void RetireLocked(bool force_release);
    void Log(const char* method, int result) const;
    static Return<sensors::Result> Unsupported(const char* method);

    std::shared_ptr<Platform> platform_;
    const std::string purpose_;
    const uint8_t slot_mask_;
    const bool monochrome_;
    const size_t source_count_;
    std::array<Source, 2> sources_;

    std::mutex control_;
    std::mutex state_;
    bool buffers_ready_ = false;
    bool prepared_ = false;
    bool capture_started_ = false;
    std::atomic<bool> session_failed_{false};
    std::atomic<int> session_error_{0};
    std::atomic<int> queue_fault_{0};
    uint64_t session_started_ms_ = 0;
    std::atomic<uint64_t> last_publication_ms_{0};
    uint64_t next_generation_ = 0;
    uint64_t next_packet_id_ = 0;
    std::array<uint64_t, 4> last_capture_ns_{};
    std::map<std::pair<uint64_t, uint32_t>, std::array<PublishedLease, 2>>
        published_;
    std::unique_ptr<FrameQueue> frames_;
    std::unique_ptr<RecycleQueue> returns_;
    CameraWakeSignal wake_;
    sensors::FmqConfig recycle_signal_{};
    sp<sensors::ISensorClient> client_;
    sp<hidl_death_recipient> death_;
    pid_t owner_pid_ = -1;
    uid_t owner_uid_ = static_cast<uid_t>(-1);
    uint64_t owner_generation_ = 0;
    sp<sensors::IFrameConfigCallback> config_callback_;
    std::shared_ptr<WorldMux::Observer> config_observer_;
    uint64_t dropped_ = 0;
};

CameraStream::CameraStream(std::shared_ptr<Platform> platform,
                           std::string purpose, bool monochrome)
    : platform_(std::move(platform)),
      purpose_(std::move(purpose)),
      slot_mask_(SlotMask(purpose_)),
      monochrome_(monochrome),
      source_count_(monochrome ? 1 : 2) {
    sources_[0].name = "tracking";
    sources_[0].first_camera_id = 0;
    sources_[0].pair_index = 0;
    sources_[0].alignment_ns = {camera_factory::kLenses[0].alignment_ns,
                                camera_factory::kLenses[1].alignment_ns};
    sources_[1].name = "ctrl-tracking";
    sources_[1].first_camera_id = 2;
    sources_[1].pair_index = 1;
    sources_[1].alignment_ns = {camera_factory::kLenses[2].alignment_ns,
                                camera_factory::kLenses[3].alignment_ns};
}

CameraStream::~CameraStream() {
    std::lock_guard lock(control_);
    StopCaptureLocked(true);
    RetireLocked(true);
}

void CameraStream::Log(const char* method, int result) const {
    const auto* caller = IPCThreadState::self();
    __android_log_print(result ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO, kTag,
                        "%s purpose=%s pid=%d uid=%d result=%d", method,
                        purpose_.c_str(), caller ? caller->getCallingPid() : -1,
                        caller ? caller->getCallingUid() : 0, result);
}

Return<sensors::Result> CameraStream::Unsupported(const char* method) {
    __android_log_print(ANDROID_LOG_WARN, kTag, "%s unsupported", method);
    return sensors::Result::error;
}

bool CameraStream::Owns(const sp<sensors::ISensorClient>& client) const {
    const auto* caller = IPCThreadState::self();
    return prepared_ && client && client_ && interfacesEqual(client_, client) &&
           caller && caller->getCallingPid() == owner_pid_ &&
           caller->getCallingUid() == owner_uid_;
}

int CameraStream::EnsureBuffersLocked() {
    if (buffers_ready_) return 0;
    for (size_t source = 0; source < source_count_; ++source) {
        for (size_t slot = 0; slot < kBuffersPerCamera; ++slot) {
            for (size_t eye = 0; eye < 2; ++eye) {
                CameraImageBuffer* buffer = nullptr;
                const int created = CameraImageBuffer::Create(
                    static_cast<uint32_t>(slot), kEyeWidth, kEyeHeight, 1, buffer);
                if (created) {
                    __android_log_print(ANDROID_LOG_ERROR, kTag,
                                        "image buffer source=%zu slot=%zu eye=%zu result=%d",
                                        source, slot, eye, created);
                    return created;
                }
                sources_[source].slots[slot].eyes[eye].reset(buffer);
                sources_[source].slots[slot].state = SlotState::free;
            }
        }
    }
    buffers_ready_ = true;
    return 0;
}

Return<void> CameraStream::getMetadata(MetadataCallback callback) {
    std::lock_guard lock(control_);
    int result = 0;
    sensors::CameraStreamMetadata metadata{};
    try {
        result = EnsureBuffersLocked();
        metadata.cameras.resize(source_count_ * 2);
        for (size_t source = 0; source < source_count_ && !result; ++source) {
            for (size_t eye = 0; eye < 2 && !result; ++eye) {
                auto& camera = metadata.cameras[source * 2 + eye];
                camera.camera_id = sources_[source].first_camera_id + eye;
                camera.stream_type = kStreamType;
                camera.image_buffers.resize(kBuffersPerCamera);
                for (size_t slot = 0; slot < kBuffersPerCamera && !result; ++slot) {
                    const auto& buffer = *sources_[source].slots[slot].eyes[eye];
                    result = CloneHandle(buffer.MetadataHandle(),
                                         camera.image_buffers[slot].metadata);
                    if (!result) {
                        result = CloneHandle(buffer.GraphicsHandle(),
                                             camera.image_buffers[slot].graphics);
                    }
                }
            }
        }
        if (result) metadata = {};
    } catch (const std::bad_alloc&) {
        result = -ENOMEM;
        metadata = {};
    } catch (...) {
        result = -EFAULT;
        metadata = {};
    }
    Log("getMetadata", result);
    callback(result ? sensors::Result::error : sensors::Result::success, metadata);
    return {};
}

Return<void> CameraStream::prepareStream(
    const sp<sensors::ISensorClient>& client,
    const sensors::CameraFrameDescriptor& descriptor,
    const sensors::FmqConfig& notification, PrepareCallback callback) {
    sensors::CameraRecycleDescriptor recycle_desc{};
    sensors::FmqConfig recycle_config{};
    int result = 0;
    {
        std::lock_guard lock(control_);
        if (!client) {
            result = -EINVAL;
        } else if (prepared_ || client_) {
            result = -EBUSY;
        } else if (!wake_.Attach(notification)) {
            result = -EINVAL;
        } else {
            try {
                std::unique_ptr<FrameQueue> frames =
                    std::make_unique<FrameQueue>(descriptor, false);
                if (!frames->isValid() || !frames->getQuantumCount() ||
                    frames->getQuantumCount() > 1024 || frames->availableToRead()) {
                    result = -EINVAL;
                } else {
                    const size_t capacity =
                        std::max(frames->getQuantumCount(),
                                 static_cast<size_t>(kBuffersPerCamera));
                    std::unique_ptr<RecycleQueue> returns =
                        std::make_unique<RecycleQueue>(capacity, false);
                    if (!returns->isValid() ||
                        returns->getQuantumCount() < frames->getQuantumCount() ||
                        returns->availableToRead()) {
                        result = -EINVAL;
                    } else if ((result = MakeCameraRecycleSignal(recycle_config)) != 0) {
                        // Error already contains the negative errno.
                    } else {
                        frames_ = std::move(frames);
                        returns_ = std::move(returns);
                        recycle_signal_ = std::move(recycle_config);
                        recycle_desc = *returns_->getDesc();
                        client_ = client;
                        owner_pid_ = IPCThreadState::self()->getCallingPid();
                        owner_uid_ = IPCThreadState::self()->getCallingUid();
                        owner_generation_ = ++next_generation_;
                        death_ = new Death(wp<CameraStream>(this));
                        auto linked = client_->linkToDeath(death_, owner_generation_);
                        if (!linked.isOk() || !static_cast<bool>(linked)) {
                            result = -ENOTCONN;
                        } else {
                            prepared_ = true;
                        }
                    }
                }
            } catch (const std::bad_alloc&) {
                result = -ENOMEM;
            } catch (...) {
                result = -EFAULT;
            }
            if (result) {
                frames_.reset();
                returns_.reset();
                recycle_config = {};
                wake_.Reset();
                if (death_ && client_) {
                    auto ignored = client_->unlinkToDeath(death_);
                    (void)ignored;
                }
                death_.clear();
                client_.clear();
                owner_pid_ = -1;
                owner_uid_ = static_cast<uid_t>(-1);
            }
        }
    }
    Log("prepareStream", result);
    sensors::CameraRecycleDescriptor empty_desc;
    sensors::FmqConfig empty_signal{};
    callback(result ? sensors::Result::error : sensors::Result::success,
             result ? empty_desc : recycle_desc,
             result ? empty_signal : recycle_signal_);
    return {};
}

int CameraStream::BuildConfigurationLocked(
    sensors::CameraStreamConfiguration& output) {
    if (!slot_mask_) return -ENOTSUP;
    int result = EnsureBuffersLocked();
    if (!result) result = platform_->EnsureLimits();
    if (result) return result;
    sensors::CameraStreamConfiguration ready{};
    ready.cameras.resize(source_count_ * 2);
    ready.frame_rate_hz = camera_factory::kFrameRateHz;
    for (size_t source = 0; source < source_count_; ++source) {
        const PairLimits range = platform_->PairRange(source);
        if (!(range.min_exposure_s >= 0 && range.min_exposure_s <= range.max_exposure_s &&
              range.max_exposure_s > 0 &&
              range.min_gain > 0 && range.min_gain <= range.max_gain)) {
            return -ERANGE;
        }
        for (size_t eye = 0; eye < 2; ++eye) {
            const size_t index = source * 2 + eye;
            const auto& buffer = *sources_[source].slots[0].eyes[eye];
            auto& camera = ready.cameras[index];
            camera.camera_id = static_cast<uint32_t>(index);
            camera.stream_type = kStreamType;
            camera.width = kEyeWidth;
            camera.height = kEyeHeight;
            camera.stride = buffer.Stride();
            camera.format = 1;
            camera.orientation = camera_factory::kOrientations[index];
            camera.exposure_range = {range.min_exposure_s, range.max_exposure_s, 0};
            camera.gain_range = {range.min_gain, range.max_gain, 0};
            camera.scale = 1.0;
            camera.tail[0] = std::byte{1};
        }
    }
    output = std::move(ready);
    return 0;
}

int CameraStream::BuildMuxStateLocked(sensors::MuxState& output) {
    sensors::CameraStreamConfiguration configuration{};
    int result = BuildConfigurationLocked(configuration);
    if (result) return result;
    sensors::MuxState state{};
    const uint32_t word = platform_->mux->active.load(std::memory_order_acquire);
    state.mode_index = static_cast<uint8_t>(word);
    state.mode_sequence_id = static_cast<uint16_t>(word >> 8);
    state.cycle_rate_hz = configuration.frame_rate_hz / 4.0;
    state.mode.name = WorldMux::ModeName(state.mode_index);
    state.mode.configuration = "default";
    state.mode.illuminations.resize(1);
    state.mode.illuminations[0].field0 = "constellation_led";
    state.mode.illuminations[0].field16 = {1, 3};
    state.mode.purposes.resize(kPurposes.size());
    for (size_t i = 0; i < kPurposes.size(); ++i) {
        state.mode.purposes[i].name = kPurposes[i];
        const uint8_t mask = SlotMask(kPurposes[i]);
        if (!mask) return -EPROTO;
        std::vector<uint8_t> slots;
        for (uint8_t slot = 0; slot < 4; ++slot) {
            if (mask & (1u << slot)) slots.push_back(slot);
        }
        state.mode.purposes[i].slots = hidl_vec<uint8_t>(slots);
    }
    state.cameras = std::move(configuration.cameras);
    output = std::move(state);
    return 0;
}

Return<void> CameraStream::getConfiguration(
    const sp<sensors::ISensorClient>& client,
    ConfigurationCallback callback) {
    sensors::CameraStreamConfiguration configuration{};
    int result;
    {
        std::lock_guard lock(control_);
        if (!Owns(client)) {
            result = -EACCES;
        } else {
            try {
                result = BuildConfigurationLocked(configuration);
            } catch (const std::bad_alloc&) {
                result = -ENOMEM;
            } catch (...) {
                result = -EFAULT;
            }
            if (result) configuration = {};
        }
    }
    Log("getConfiguration", result);
    callback(result == -EACCES ? sensors::Result::invalid_client
                              : (result ? sensors::Result::error
                                        : sensors::Result::success),
             configuration);
    return {};
}

Return<void> CameraStream::setConfigUpdateHandling(
    const sp<sensors::ISensorClient>& client,
    const sp<sensors::IFrameConfigCallback>& handler,
    ConfigUpdateCallback callback) {
    sensors::MuxState state{};
    int result;
    {
        std::lock_guard lock(control_);
        if (!Owns(client)) {
            result = -EACCES;
        } else if (!handler) {
            result = -EINVAL;
        } else if (capture_started_) {
            result = -EBUSY;
        } else {
            try {
                result = BuildMuxStateLocked(state);
            } catch (const std::bad_alloc&) {
                result = -ENOMEM;
            } catch (...) {
                result = -EFAULT;
            }
            if (!result) {
                config_callback_ = handler;
                auto observer = std::make_shared<WorldMux::Observer>();
                observer->callback = handler;
                observer->initial = state;
                {
                    std::lock_guard mux_lock(platform_->mux->mutex);
                    bool stored = false;
                    for (auto& slot : platform_->mux->observers) {
                        if (slot.expired()) {
                            slot = observer;
                            stored = true;
                            break;
                        }
                    }
                    if (!stored) result = -ENOSPC;
                }
                if (!result) config_observer_ = std::move(observer);
                if (result) config_callback_.clear();
            }
        }
    }
    Log("setConfigUpdateHandling", result);
    callback(result == -EACCES ? sensors::Result::invalid_client
                              : (result ? sensors::Result::error
                                        : sensors::Result::success),
             result ? sensors::MuxState{} : state);
    return {};
}

int CameraStream::ConfigureSource(size_t index) {
    auto& source = sources_[index];
    // qvrd_vndr and trackingservice share the late_start class. ICameraProvider
    // registers early, then waits briefly here for the QVR socket instead of
    // making the first tracking start fail on init ordering.
    const uint64_t deadline = MonotonicMs() + 3000;
    unsigned attempt = 0;
    for (;;) {
        ++attempt;
        auto camera = std::make_unique<qvr::Camera>();
        int result = camera->Connect(kQvrLibrary);
        if (!result) result = camera->Start(source.name);
        if (!result) result = camera->WaitForStart(2000);
        char format[64]{};
        char arrangement[64]{};
        if (!result) result = camera->Layout(format, arrangement);
        if (!result &&
            (std::strcmp(format, "y8") != 0 ||
             (std::strcmp(arrangement, "horizontal") != 0 &&
              std::strcmp(arrangement, "vertical") != 0))) {
            result = -ENOTSUP;
        }
        if (!result) result = camera->OpenTrackingRings(source.name);
        if (!result) {
            source.horizontal = std::strcmp(arrangement, "horizontal") == 0;
            source.camera = std::move(camera);
            __android_log_print(ANDROID_LOG_INFO, kTag,
                                "configured source=%s format=%s arrangement=%s attempt=%u",
                                source.name, format, arrangement, attempt);
            return 0;
        }
        const bool retryable =
            result == -ENOENT || result == -ENOTCONN || result == -ENODEV ||
            result == -EAGAIN || result == -EBUSY;
        if (!retryable || MonotonicMs() >= deadline) {
            __android_log_print(ANDROID_LOG_ERROR, kTag,
                                "configure source=%s format=%s arrangement=%s "
                                "result=%d attempt=%u",
                                source.name, format, arrangement, result, attempt);
            return result;
        }
        usleep(50000);
    }
}

bool CameraStream::HasFreeSlotLocked(size_t source) const {
    for (const auto& slot : sources_[source].slots) {
        if (slot.state == SlotState::free) return true;
    }
    return false;
}

size_t CameraStream::ReserveSlotLocked(size_t source, uint64_t& generation) {
    auto& slots = sources_[source].slots;
    for (size_t i = 0; i < slots.size(); ++i) {
        if (slots[i].state == SlotState::free) {
            slots[i].state = SlotState::writing;
            if (++next_generation_ == 0) ++next_generation_;
            slots[i].generation = next_generation_;
            generation = slots[i].generation;
            return i;
        }
    }
    return slots.size();
}

void CameraStream::DropSlotLocked(size_t source, size_t slot,
                                  uint64_t generation) {
    auto& entry = sources_[source].slots[slot];
    if (entry.generation == generation) {
        entry.state = SlotState::free;
    }
}

void CameraStream::ClearPendingLocked() {
    for (size_t source = 0; source < source_count_; ++source) {
        auto& pending = sources_[source].pending;
        while (!pending.empty()) {
            const auto& item = pending.front();
            DropSlotLocked(source, item.slot, item.generation);
            pending.pop_front();
        }
    }
}

int CameraStream::Consume(size_t source_index, const qvr::NativeFrame& native,
                          const qvr::FrameDetails& details) noexcept {
    (void)native;
    if (source_index >= source_count_ || !details.pixels ||
        !details.exposure_duration_ns || details.primary_iso <= 0 ||
        !details.secondary_timestamp_ns || !details.secondary_exposure_ns ||
        details.secondary_iso <= 0) {
        return -ENODATA;
    }
    if (details.primary_sensor_skew_ns != 0 ||
        details.primary_output_skew_ns != 0) {
        return -EPROTO;
    }
    uint64_t generation = 0;
    size_t slot = 0;
    {
        std::lock_guard lock(state_);
        slot = ReserveSlotLocked(source_index, generation);
        if (slot >= kBuffersPerCamera) return -ENOBUFS;
    }
    CameraPixelPlane planes[2]{};
    int result = SplitVrxGrayPair(
        details.pixels, details.byte_count, details.width, details.height,
        sources_[source_index].horizontal, kEyeWidth, kEyeHeight, planes);
    if (!result) result = sources_[source_index].slots[slot].eyes[0]->Copy(planes[0]);
    if (!result) result = sources_[source_index].slots[slot].eyes[1]->Copy(planes[1]);
    if (result) {
        std::lock_guard lock(state_);
        DropSlotLocked(source_index, slot, generation);
        return result;
    }

    auto& source = sources_[source_index];
    SensorClockOffset offset{};
    result = ComputeClockOffset(details.monotonic_after_ns,
                                details.boottime_after_ns,
                                details.monotonic_after_boottime_ns, offset);
    if (!result) {
        const uint64_t previous_discard = source.clock.DiscardThrough();
        result = source.clock.Observe(details.boottime_after_ns,
                                      details.monotonic_after_boottime_ns,
                                      offset);
        if (!result && source.clock.DiscardThrough() != previous_discard) {
            std::lock_guard lock(state_);
            for (size_t index = 0; index < source_count_; ++index) {
                auto& pending = sources_[index].pending;
                while (!pending.empty()) {
                    DropSlotLocked(index, pending.front().slot,
                                   pending.front().generation);
                    pending.pop_front();
                }
            }
        }
    }
    if (result) {
        std::lock_guard lock(state_);
        DropSlotLocked(source_index, slot, generation);
        return result == -EAGAIN ? -EAGAIN : result;
    }

    Prepared item{};
    item.slot = static_cast<uint32_t>(slot);
    item.generation = generation;
    item.native_number = static_cast<uint32_t>(details.number);
    item.duration_ns = {details.exposure_duration_ns,
                        details.secondary_exposure_ns};
    item.iso = {details.primary_iso, details.secondary_iso};
    const std::array<uint64_t, 2> native_starts{
        details.timestamp_ns, details.secondary_timestamp_ns};
    item.fixed_pulse = IsFixedPulse(item.duration_ns[0], item.iso[0]);
    if (IsFixedPulse(item.duration_ns[1], item.iso[1]) != item.fixed_pulse) {
        std::lock_guard lock(state_);
        DropSlotLocked(source_index, slot, generation);
        return -EAGAIN;
    }
    for (size_t eye = 0; eye < 2; ++eye) {
        if (native_starts[eye] >
            std::numeric_limits<uint64_t>::max() - item.duration_ns[eye]) {
            std::lock_guard lock(state_);
            DropSlotLocked(source_index, slot, generation);
            return -EOVERFLOW;
        }
        item.native_midpoint_ns[eye] =
            native_starts[eye] + item.duration_ns[eye] / 2;
        uint64_t start_monotonic = 0;
        result = source.clock.ToMonotonic(native_starts[eye], start_monotonic);
        uint64_t aligned = 0;
        if (!result) {
            result = AlignCaptureTime(start_monotonic,
                                      details.monotonic_after_ns,
                                      source.alignment_ns[eye], aligned);
        }
        if (!result &&
            !ExposureCenter(aligned, item.duration_ns[eye],
                            details.monotonic_after_ns,
                            item.monotonic_midpoint_ns[eye])) {
            result = -ESTALE;
        }
        if (result) {
            std::lock_guard lock(state_);
            DropSlotLocked(source_index, slot, generation);
            return result;
        }
        auto& frame = item.frames[eye];
        frame.camera_id = source.first_camera_id + eye;
        frame.buffer_id = static_cast<uint32_t>(slot);
        frame.stream_type = kStreamType;
        frame.frame_type = kFrameTypeWorld;
        frame.exposure_seconds =
            static_cast<double>(item.duration_ns[eye]) * 1e-9;
        frame.gain = static_cast<double>(item.iso[eye]) / kUnityGainIso;
        frame.rolling_shutter_readout_seconds = 0.0;
        frame.capture_tracking_ns = item.monotonic_midpoint_ns[eye];
        frame.capture_processing_ns = item.monotonic_midpoint_ns[eye];
        frame.arrival_processing_ns = details.monotonic_after_ns;
    }

    {
        std::lock_guard lock(state_);
        auto& entry = source.slots[slot];
        if (entry.generation != generation) return -ESTALE;
        entry.state = SlotState::pending;
        source.pending.push_back(std::move(item));
    }
    return 0;
}

int CameraStream::ConsumeCallback(void* context,
                                  const qvr::NativeFrame& native,
                                  const qvr::FrameDetails& details) noexcept {
    const auto* argument = static_cast<const CaptureArgument*>(context);
    return argument->stream->Consume(argument->source, native, details);
}

void CameraStream::DrainReturnsLocked() {
    if (!returns_) return;
    sensors::FrameSetRecycleInfo info{};
    while (returns_->read(&info, 1)) {
        if (!info.reserved) {
            const auto found =
                published_.find({info.packet_id, info.frame_type});
            if (found != published_.end()) {
                for (const auto& lease : found->second) {
                    if (lease.source < source_count_) {
                        DropSlotLocked(lease.source, lease.slot, lease.generation);
                    }
                }
                published_.erase(found);
                continue;
            }
        }
        __android_log_print(ANDROID_LOG_ERROR, kTag,
                            "unmatched recycle packet=%llu type=%u reserved=%u",
                            static_cast<unsigned long long>(info.packet_id),
                            info.frame_type, info.reserved);
        session_error_.store(-EPROTO, std::memory_order_release);
        queue_fault_.store(-EPROTO, std::memory_order_release);
        session_failed_.store(true, std::memory_order_release);
        for (size_t i = 0; i < source_count_; ++i) {
            sources_[i].stop.store(true, std::memory_order_release);
        }
        return;
    }
}

void CameraStream::TryPublishLocked(std::array<Prepared, 2>& prepared,
                                    size_t count) {
    const auto drop = [&]() {
        for (size_t i = 0; i < count; ++i) {
            DropSlotLocked(i, prepared[i].slot, prepared[i].generation);
        }
        ++dropped_;
    };
    if (count != source_count_ || !returns_ || !frames_) {
        drop();
        return;
    }
    bool fixed = prepared[0].fixed_pulse;
    for (size_t i = 0; i < count; ++i) {
        if (prepared[i].fixed_pulse != fixed) {
            drop();
            return;
        }
    }
    const uint32_t phase = prepared[0].native_number % 4;
    const uint32_t slot = (phase + ((phase & 1u) != static_cast<uint32_t>(fixed))) % 4;
    if (!(slot_mask_ & (1u << slot))) {
        drop();
        return;
    }

    uint64_t first_native = std::numeric_limits<uint64_t>::max();
    uint64_t last_native = 0;
    uint64_t first_monotonic = std::numeric_limits<uint64_t>::max();
    uint64_t last_monotonic = 0;
    for (size_t i = 0; i < count; ++i) {
        for (size_t eye = 0; eye < 2; ++eye) {
            first_native = std::min(first_native, prepared[i].native_midpoint_ns[eye]);
            last_native = std::max(last_native, prepared[i].native_midpoint_ns[eye]);
            first_monotonic =
                std::min(first_monotonic, prepared[i].monotonic_midpoint_ns[eye]);
            last_monotonic =
                std::max(last_monotonic, prepared[i].monotonic_midpoint_ns[eye]);
        }
    }
    if (!first_native || last_native - first_native >= kMaxExposureSpreadNs) {
        drop();
        return;
    }
    if (monochrome_) {
        if (prepared[0].fixed_pulse ||
            last_monotonic - first_monotonic > kMaxMonochromeSpreadNs) {
            drop();
            return;
        }
    } else if (last_monotonic - first_monotonic >= kMaxTrackingSpreadNs) {
        drop();
        return;
    }
    if (published_.size() >= returns_->getQuantumCount()) {
        drop();
        return;
    }
    if (next_packet_id_ == std::numeric_limits<uint64_t>::max()) {
        session_error_.store(-EOVERFLOW, std::memory_order_release);
        session_failed_.store(true, std::memory_order_release);
        drop();
        return;
    }

    const uint64_t next_id = next_packet_id_ + 1;
    const uint32_t word = platform_->mux->active.load(std::memory_order_acquire);
    sensors::FrameSet packet{};
    packet.packet_id = next_id;
    packet.frame_type = kFrameTypeWorld;
    packet.mode_index = static_cast<uint8_t>(word);
    packet.mode_sequence_id = static_cast<uint16_t>(word >> 8);
    packet.slot_index = static_cast<uint8_t>(slot);
    packet.frame_count = static_cast<uint8_t>(count * 2);
    std::array<PublishedLease, 2> leases{};
    for (size_t i = 0; i < count; ++i) {
        leases[i] = {static_cast<uint32_t>(i), prepared[i].slot,
                     prepared[i].generation};
        for (size_t eye = 0; eye < 2; ++eye) {
            auto frame = prepared[i].frames[eye];
            const size_t index = i * 2 + eye;
            if (index >= packet.frames.size()) {
                drop();
                return;
            }
            const uint64_t timestamp = frame.capture_tracking_ns;
            if (last_capture_ns_[index] && timestamp <= last_capture_ns_[index]) {
                drop();
                return;
            }
            frame.mode_index = packet.mode_index;
            frame.slot_index = packet.slot_index;
            frame.frame_tag = kFrameTags[slot];
            packet.frames[index] = frame;
        }
    }
    if (!frames_->write(&packet, 1)) {
        drop();
        return;
    }
    next_packet_id_ = next_id;
    for (size_t i = 0; i < count; ++i) {
        auto& entry = sources_[i].slots[prepared[i].slot];
        entry.state = SlotState::published;
    }
    published_[{next_id, kFrameTypeWorld}] = leases;
    for (uint32_t index = 0; index < packet.frame_count; ++index) {
        last_capture_ns_[index] = packet.frames[index].capture_tracking_ns;
    }
    last_publication_ms_.store(MonotonicMs(), std::memory_order_release);
    const int wake = wake_.Wake();
    if (wake) {
        __android_log_print(ANDROID_LOG_ERROR, kTag,
                            "frame packet=%llu committed but wake=%d",
                            static_cast<unsigned long long>(next_id), wake);
        session_error_.store(wake, std::memory_order_release);
        queue_fault_.store(wake, std::memory_order_release);
        session_failed_.store(true, std::memory_order_release);
        for (size_t i = 0; i < source_count_; ++i) {
            sources_[i].stop.store(true, std::memory_order_release);
        }
    }
    if (next_id <= 3 || next_id % 120 == 0) {
        __android_log_print(ANDROID_LOG_INFO, kTag,
                            "publish packet=%llu purpose=%s mode=%u slot=%u "
                            "frames=%u spread_ns=%llu dropped=%llu",
                            static_cast<unsigned long long>(next_id),
                            purpose_.c_str(), packet.mode_index, slot,
                            packet.frame_count,
                            static_cast<unsigned long long>(last_monotonic -
                                                           first_monotonic),
                            static_cast<unsigned long long>(dropped_));
    }
}

void CameraStream::PublishReadyLocked() {
    DrainReturnsLocked();
    if (session_failed_.load(std::memory_order_acquire)) return;
    if (monochrome_) {
        auto& pending = sources_[0].pending;
        while (!pending.empty()) {
            std::array<Prepared, 2> prepared{};
            prepared[0] = std::move(pending.front());
            pending.pop_front();
            TryPublishLocked(prepared, 1);
        }
        return;
    }
    auto& first = sources_[0].pending;
    auto& second = sources_[1].pending;
    while (!first.empty() && !second.empty()) {
        const uint64_t a = first.front().native_midpoint_ns[0];
        const uint64_t b = second.front().native_midpoint_ns[0];
        const uint64_t delta = a <= b ? b - a : a - b;
        if (delta >= kMaxExposureSpreadNs) {
            auto& older = a < b ? first : second;
            const size_t index = a < b ? 0 : 1;
            DropSlotLocked(index, older.front().slot, older.front().generation);
            older.pop_front();
            ++dropped_;
            continue;
        }
        std::array<Prepared, 2> prepared{};
        prepared[0] = std::move(first.front());
        prepared[1] = std::move(second.front());
        first.pop_front();
        second.pop_front();
        TryPublishLocked(prepared, 2);
    }
}

void CameraStream::CaptureLoop(size_t index) {
    auto& source = sources_[index];
    CaptureArgument argument{this, index};
    while (!source.stop.load(std::memory_order_acquire) &&
           !session_failed_.load(std::memory_order_acquire)) {
        bool has_slot = false;
        {
            std::lock_guard lock(state_);
            DrainReturnsLocked();
            if (session_failed_.load(std::memory_order_acquire)) break;
            has_slot = HasFreeSlotLocked(index);
        }
        if (has_slot) {
            const int result =
                source.camera->ReadDetailed(&CameraStream::ConsumeCallback,
                                            &argument);
            if (!result) {
                std::lock_guard state_lock(state_);
                PublishReadyLocked();
            } else if (result != -EAGAIN && result != -ENOBUFS &&
                       result != -ESTALE) {
                __android_log_print(ANDROID_LOG_ERROR, kTag,
                                    "purpose=%s source=%s native read result=%d",
                                    purpose_.c_str(), source.name, result);
                session_error_.store(result, std::memory_order_release);
                session_failed_.store(true, std::memory_order_release);
                for (size_t i = 0; i < source_count_; ++i) {
                    sources_[i].stop.store(true, std::memory_order_release);
                }
                break;
            }
        }
        const uint64_t now = MonotonicMs();
        const uint64_t latest = last_publication_ms_.load(std::memory_order_acquire);
        const uint64_t baseline = latest ? latest : session_started_ms_;
        const uint64_t limit =
            latest ? kNoPublicationTimeoutMs : kFirstFrameTimeoutMs;
        if (has_slot && now && baseline && now - baseline >= limit &&
            !session_failed_.load(std::memory_order_acquire)) {
            __android_log_print(ANDROID_LOG_ERROR, kTag,
                                "purpose=%s source=%s no published frame for %llu ms",
                                purpose_.c_str(), source.name,
                                static_cast<unsigned long long>(now - baseline));
            session_error_.store(-ETIMEDOUT, std::memory_order_release);
            session_failed_.store(true, std::memory_order_release);
            for (size_t i = 0; i < source_count_; ++i) {
                sources_[i].stop.store(true, std::memory_order_release);
            }
            break;
        }
        usleep(has_slot ? 300 : 2000);
    }
}

int CameraStream::StartCaptureLocked() {
    if (!prepared_ || !frames_ || !returns_) return -EINVAL;
    const int active_failure = session_error_.load(std::memory_order_acquire);
    const int queue_failure = queue_fault_.load(std::memory_order_acquire);
    if (queue_failure) return queue_failure;
    if (session_failed_.load(std::memory_order_acquire) || active_failure) {
        return active_failure ? active_failure : -EIO;
    }
    if (capture_started_) return 0;
    int result = EnsureBuffersLocked();
    if (!result) result = platform_->EnsureLimits();
    if (result) return result;
    for (size_t index = 0; index < source_count_; ++index) {
        sources_[index].stop.store(false, std::memory_order_release);
        sources_[index].clock = SensorBootClock{};
    }
    const bool master_last = source_count_ == 2;
    for (size_t step = 0; step < source_count_; ++step) {
        const size_t index = master_last ? 1 - step : step;
        result = ConfigureSource(index);
        if (result) {
            for (size_t i = 0; i < source_count_; ++i) {
                if (sources_[i].camera) sources_[i].camera->Stop();
                sources_[i].camera.reset();
            }
            return result;
        }
    }
    session_failed_.store(false, std::memory_order_release);
    session_error_.store(0, std::memory_order_release);
    session_started_ms_ = MonotonicMs();
    last_publication_ms_.store(0, std::memory_order_release);
    {
        std::lock_guard lock(state_);
        ClearPendingLocked();
    }
    for (size_t index = 0; index < source_count_; ++index) {
        sources_[index].thread =
            std::thread(&CameraStream::CaptureLoop, this, index);
    }
    capture_started_ = true;
    return 0;
}

void CameraStream::StopCaptureLocked(bool detach_client) {
    (void)detach_client;
    for (size_t i = 0; i < source_count_; ++i) {
        sources_[i].stop.store(true, std::memory_order_release);
    }
    for (size_t i = 0; i < source_count_; ++i) {
        if (sources_[i].thread.joinable()) sources_[i].thread.join();
    }
    for (size_t i = 0; i < source_count_; ++i) {
        if (sources_[i].camera) {
            const int stopped = sources_[i].camera->Stop();
            if (stopped) {
                __android_log_print(ANDROID_LOG_WARN, kTag,
                                    "stop source=%s raw_result=%d",
                                    sources_[i].name, stopped);
            }
            sources_[i].camera.reset();
        }
    }
    {
        std::lock_guard lock(state_);
        ClearPendingLocked();
        DrainReturnsLocked();
    }
    capture_started_ = false;
    session_failed_.store(false, std::memory_order_release);
    session_error_.store(0, std::memory_order_release);
}

void CameraStream::RetireLocked(bool force_release) {
    {
        std::lock_guard state_lock(state_);
        if (frames_) DrainReturnsLocked();
        if (force_release) {
            for (auto& entry : published_) {
                for (const auto& lease : entry.second) {
                    if (lease.source < source_count_) {
                        DropSlotLocked(lease.source, lease.slot, lease.generation);
                    }
                }
            }
            published_.clear();
            ClearPendingLocked();
        }
    }
    if (force_release) queue_fault_.store(0, std::memory_order_release);
    if (client_ && death_) {
        auto ignored = client_->unlinkToDeath(death_);
        (void)ignored;
    }
    if (config_observer_) {
        std::lock_guard lock(platform_->mux->mutex);
        for (auto& slot : platform_->mux->observers) {
            if (slot.lock() == config_observer_) {
                slot.reset();
                break;
            }
        }
    }
    config_observer_.reset();
    config_callback_.clear();
    wake_.Reset();
    recycle_signal_ = {};
    returns_.reset();
    frames_.reset();
    client_.clear();
    death_.clear();
    prepared_ = false;
    owner_pid_ = -1;
    owner_uid_ = static_cast<uid_t>(-1);
    owner_generation_ = 0;
}

Return<sensors::Result> CameraStream::streamControl(
    const sp<sensors::ISensorClient>& client, sensors::StreamCommand command) {
    std::lock_guard lock(control_);
    int result = 0;
    if (!Owns(client)) {
        result = -EACCES;
    } else if (command == sensors::StreamCommand::start) {
        result = StartCaptureLocked();
    } else if (command == sensors::StreamCommand::stop) {
        StopCaptureLocked(false);
    } else if (command == sensors::StreamCommand::release) {
        if (capture_started_) {
            result = -EBUSY;
        } else {
            StopCaptureLocked(true);
            RetireLocked(true);
        }
    } else {
        result = -EINVAL;
    }
    Log("streamControl", result);
    return result == -EACCES ? sensors::Result::invalid_client
                            : (result ? sensors::Result::error
                                      : sensors::Result::success);
}

Return<sensors::Result> CameraStream::startOverridingExposureSettings(
    const sp<sensors::ISensorClient>&) {
    return Unsupported("startOverridingExposureSettings");
}

Return<sensors::Result> CameraStream::stopOverridingExposureSettings(
    const sp<sensors::ISensorClient>&) {
    return Unsupported("stopOverridingExposureSettings");
}

Return<void> CameraStream::setExposureGain(
    const sp<sensors::ISensorClient>& client,
    const sensors::ExposureGainSettings& settings) {
    std::lock_guard lock(control_);
    if (!Owns(client) || !capture_started_) {
        Log("setExposureGain not running/owner", -EACCES);
        return {};
    }
    const uint32_t expected = static_cast<uint32_t>(source_count_ * 2);
    uint32_t count = 0;
    memcpy(&count, settings.bytes.data(), sizeof(count));
    if (count != expected) {
        Log("setExposureGain count", -EINVAL);
        return {};
    }
    std::array<uint32_t, 4> exposure_ns{};
    std::array<int32_t, 4> iso{};
    for (uint32_t i = 0; i < count; ++i) {
        double duration = 0;
        double gain = 0;
        memcpy(&duration, settings.bytes.data() + 8 + i * 16, sizeof(duration));
        memcpy(&gain, settings.bytes.data() + 16 + i * 16, sizeof(gain));
        const double raw_exposure = std::round(duration * 1e9);
        const double raw_iso = std::round(gain * kUnityGainIso);
        if (!std::isfinite(raw_exposure) || raw_exposure < 1 ||
            raw_exposure > std::numeric_limits<uint32_t>::max() ||
            !std::isfinite(raw_iso) || raw_iso < 1 ||
            raw_iso > std::numeric_limits<int32_t>::max()) {
            Log("setExposureGain range", -ERANGE);
            return {};
        }
        exposure_ns[i] = static_cast<uint32_t>(raw_exposure);
        iso[i] = static_cast<int32_t>(raw_iso);
    }
    for (size_t source = 0; source < source_count_; ++source) {
        const size_t first = source * 2;
        if (exposure_ns[first] != exposure_ns[first + 1] ||
            iso[first] != iso[first + 1]) {
            Log("setExposureGain stereo mismatch", -ENOTSUP);
            return {};
        }
        const PairLimits range = platform_->PairRange(source);
        const double duration_s = exposure_ns[first] * 1e-9;
        const double gain = iso[first] / kUnityGainIso;
        if (duration_s < range.min_exposure_s || duration_s > range.max_exposure_s ||
            gain < range.min_gain || gain > range.max_gain) {
            Log("setExposureGain hardware range", -ERANGE);
            return {};
        }
        const int result =
            sources_[source].camera->SetExposureAndGain(exposure_ns[first],
                                                        iso[first]);
        if (result) {
            Log("setExposureGain native", result);
            for (size_t i = 0; i < source_count_; ++i) {
                sources_[i].stop.store(true, std::memory_order_release);
            }
            session_error_.store(result, std::memory_order_release);
            session_failed_.store(true, std::memory_order_release);
            return {};
        }
    }
    __android_log_print(ANDROID_LOG_INFO, kTag,
                        "setExposureGain purpose=%s exposure_ns=%u iso=%d",
                        purpose_.c_str(), exposure_ns[0], iso[0]);
    return {};
}

Return<void> CameraStream::setPhaseOffset(uint64_t phase) {
    __android_log_print(ANDROID_LOG_INFO, kTag,
                        "setPhaseOffset purpose=%s raw=%llu non_eye_noop",
                        purpose_.c_str(),
                        static_cast<unsigned long long>(phase));
    return {};
}

Return<sensors::Result> CameraStream::setCameraSyncMode(
    sensors::CameraSyncMode) {
    return Unsupported("setCameraSyncMode");
}

Return<sensors::Result> CameraStream::setResolution(
    const hidl_vec<sensors::Resolution>&) {
    return Unsupported("setResolution");
}

Return<sensors::Result> CameraStream::writeSessionOcalData(
    const hidl_string&, const hidl_vec<uint8_t>&) {
    return Unsupported("writeSessionOcalData");
}

void CameraStream::OnClientDied(uint64_t cookie) {
    std::lock_guard lock(control_);
    if (!prepared_ || cookie != owner_generation_) return;
    __android_log_print(ANDROID_LOG_INFO, kTag,
                        "consumer died purpose=%s generation=%llu",
                        purpose_.c_str(),
                        static_cast<unsigned long long>(cookie));
    StopCaptureLocked(true);
    RetireLocked(true);
}

class CameraProvider final : public sensors::ICameraProvider {
public:
    explicit CameraProvider(std::shared_ptr<Platform> platform)
        : platform_(std::move(platform)) {}

    Return<void> getProperties(PropertiesCallback callback) override {
        sensors::hidl_vec<sensors::CameraProperties> properties;
        properties.resize(6);
        static constexpr std::array<const char*, 6> names{
            "Glacier Left", "Glacier Right", "Canyon Left", "Canyon Right",
            "rgb-left", "rgb-right"};
        for (uint32_t i = 0; i < 6; ++i) {
            properties[i].camera_id = i;
            properties[i].name = names[i];
            properties[i].detail = i < 4 ? "" : "VRX S5KJD1SP";
        }
        __android_log_print(ANDROID_LOG_INFO, kTag,
                            "getProperties cameras=6 tracking=4 color=2");
        callback(sensors::Result::success, properties);
        return {};
    }

    Return<void> getCalibrationData(uint32_t id,
                                    CalibrationCallback callback) override {
        int result = -EFAULT;
        hidl_handle handle;
        try {
            result = id < 6 ? platform_->EnsureCalibration() : -ENOENT;
            if (!result) {
                result = MakeCalibrationHandle(platform_->calibration_json, {}, handle);
            }
        } catch (const std::bad_alloc&) {
            result = -ENOMEM;
        } catch (...) {
            result = -EFAULT;
        }
        __android_log_print(result ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO, kTag,
                            "getCalibrationData camera=%u result=%d bytes=%zu", id,
                            result, platform_->calibration_json.size());
        callback(result ? sensors::Result::error : sensors::Result::success,
                 result ? hidl_handle{} : handle);
        return {};
    }

    Return<void> applyMuxModeByName(
        const hidl_string& system, const hidl_string& name,
        TransitionCallback callback) override {
        uint8_t index = 0xff;
        if (View(name) == "handTracking") index = 0;
        if (View(name) == "handsAndControllers") index = 1;
        return SelectMuxMode(system, index, callback);
    }

    Return<void> applyMuxMode(
        const hidl_string& system, uint8_t index,
        TransitionCallback callback) override {
        return SelectMuxMode(system, index, callback);
    }

    Return<void> registerMuxModeTransitionCallback(
        const sp<sensors::ICameraProviderClient>& client,
        const hidl_string& system,
        const sp<sensors::IMuxModeTransitionCallback>& callback) override {
        std::lock_guard lock(subscription_mutex_);
        if (!client || system != "worldTracking") return {};
        Subscription* slot = nullptr;
        for (auto& item : subscriptions_) {
            if (item.death && item.death->dead.load()) item = {};
            if (item.client && interfacesEqual(item.client, client)) {
                if (!callback) {
                    if (item.death) {
                        auto ignored = client->unlinkToDeath(item.death);
                        (void)ignored;
                    }
                    item = {};
                } else {
                    item.callback = callback;
                }
                return {};
            }
            if (!item.client) slot = &item;
        }
        if (!callback || !slot) return {};
        // linkToDeath keeps only a weak registration. Retain a strong counted
        // reference before the call so the callback cannot be freed in-flight.
        sp<SubscriptionDeath> death = new SubscriptionDeath;
        auto linked = client->linkToDeath(death, 0);
        if (!linked.isOk() || !static_cast<bool>(linked)) return {};
        *slot = {client, callback, death};
        return {};
    }

    Return<sp<sensors::ICameraStream>> getStream(
        sensors::FrameType type) override {
        const uint32_t value = static_cast<uint32_t>(type);
        if (value != kFrameTypeWorld) {
            __android_log_print(ANDROID_LOG_WARN, kTag,
                                "getStream type=%u result=unsupported", value);
            return nullptr;
        }
        auto stream = NewStream("iot", false);
        __android_log_print(ANDROID_LOG_INFO, kTag,
                            "getStream type=%u purpose=iot result=%s", value,
                            stream ? "success" : "allocation_failed");
        return stream;
    }

    Return<sp<sensors::ICameraStream>> getStreamByPurpose(
        const hidl_string& system, const hidl_string& purpose) override {
        const auto* caller = IPCThreadState::self();
        const int caller_pid = caller ? caller->getCallingPid() : -1;
        const int caller_uid = caller ? caller->getCallingUid() : -1;
        if (View(system) != "worldTracking" || !IsKnownPurpose(View(purpose))) {
            __android_log_print(ANDROID_LOG_WARN, kTag,
                                "getStreamByPurpose system=%.*s purpose=%.*s "
                                "pid=%d uid=%d result=unsupported",
                                static_cast<int>(system.size()), system.c_str(),
                                static_cast<int>(purpose.size()), purpose.c_str(),
                                caller_pid, caller_uid);
            return nullptr;
        }
        auto stream = NewStream(purpose, View(purpose) == "mr_monochrome");
        __android_log_print(stream ? ANDROID_LOG_INFO : ANDROID_LOG_ERROR, kTag,
                            "getStreamByPurpose system=worldTracking purpose=%.*s "
                            "pid=%d uid=%d result=%s",
                            static_cast<int>(purpose.size()), purpose.c_str(),
                            caller_pid, caller_uid,
                            stream ? "success" : "allocation_failed");
        return stream;
    }

    Return<sp<sensors::ICameraStreamControlTarget>> getStreamController(
        const hidl_string&, const hidl_string&) override {
        return nullptr;
    }

    Return<sensors::Result> controlStreams(
        const hidl_vec<sp<sensors::ICameraStreamControlTarget>>&,
        sensors::StreamCommand) override {
        return sensors::Result::error;
    }

    Return<sensors::UtilityFrequency> getUtilityFrequency() override {
        return camera_factory::kFrameRateHz == 50
                   ? sensors::UtilityFrequency::hz50
                   : sensors::UtilityFrequency::hz60;
    }

    Return<void> setUtilityFrequency(
        sensors::UtilityFrequency requested,
        TransitionCallback callback) override {
        const sensors::UtilityFrequency current =
            camera_factory::kFrameRateHz == 50
                ? sensors::UtilityFrequency::hz50
                : sensors::UtilityFrequency::hz60;
        const sensors::Result result =
            requested == current
                ? sensors::Result::no_change
                : sensors::Result::error;
        callback(result, 0);
        return {};
    }

    Return<sensors::Result> setMipiClockRate(
        const hidl_string&, sensors::MipiClockRate) override {
        return sensors::Result::error;
    }

    Return<void> getChannels(ChannelsCallback callback) override {
        sensors::ChannelSettings channels{};
        callback(channels);
        return {};
    }

    Return<sensors::Result> setChannels(
        const sensors::ChannelSettings&) override {
        return sensors::Result::error;
    }

    Return<sensors::Result> setFrameRate(
        const sensors::FrameRateSettings&) override {
        return sensors::Result::error;
    }

    Return<bool> getRawImageMode() override { return false; }

    Return<void> getCameraMuxModeConfig(ConfigCallback callback) override {
        callback(sensors::Result::success,
                 hidl_string(camera_factory::kMuxCatalog));
        return {};
    }

    Return<void> getPurposeMetadata(
        const hidl_string& purpose, const hidl_string& system,
        PurposeCallback callback) override {
        if (View(system) != "worldTracking" || !IsKnownPurpose(View(purpose))) {
            callback(sensors::Result::error, {});
            return {};
        }
        sensors::PurposeMetadata metadata{};
        const bool monochrome = purpose == "mr_monochrome";
        const uint32_t count = monochrome ? 2 : 4;
        metadata.camera_ids.resize(count);
        for (uint32_t i = 0; i < count; ++i) metadata.camera_ids[i] = i;
        callback(sensors::Result::success, metadata);
        return {};
    }

private:
    struct SubscriptionDeath final : hidl_death_recipient {
        std::atomic<bool> dead{false};
        void serviceDied(uint64_t, const wp<IBase>&) override {
            dead.store(true, std::memory_order_release);
        }
    };
    struct Subscription {
        sp<sensors::ICameraProviderClient> client;
        sp<sensors::IMuxModeTransitionCallback> callback;
        sp<SubscriptionDeath> death;
    };

    sp<sensors::ICameraStream> NewStream(const hidl_string& purpose,
                                         bool monochrome) {
        try {
            return new CameraStream(platform_, purpose.c_str(), monochrome);
        } catch (const std::bad_alloc&) {
            return nullptr;
        }
    }

    Return<void> SelectMuxMode(const hidl_string& system, uint8_t index,
                               const TransitionCallback& callback) {
        sensors::Result result = sensors::Result::error;
        uint16_t sequence = 0;
        if (View(system) == "worldTracking" && index <= 1) {
            std::vector<std::shared_ptr<WorldMux::Observer>> observers;
            std::array<sp<sensors::IMuxModeTransitionCallback>, 8> callbacks{};
            {
                std::lock_guard lock(platform_->mux->mutex);
                const uint32_t previous =
                    platform_->mux->active.load(std::memory_order_acquire);
                if (index == static_cast<uint8_t>(previous)) {
                    result = sensors::Result::no_change;
                    sequence = 0;
                } else {
                    sequence = static_cast<uint16_t>((previous >> 8) + 1);
                    if (!sequence) sequence = 1;
                    platform_->mux->active.store(
                        (uint32_t{sequence} << 8) | index,
                        std::memory_order_release);
                    for (size_t i = 0; i < platform_->mux->observers.size(); ++i) {
                        observers.push_back(platform_->mux->observers[i].lock());
                    }
                    result = sensors::Result::success;
                }
            }
            {
                std::lock_guard lock(subscription_mutex_);
                for (size_t i = 0; i < subscriptions_.size(); ++i) {
                    if (subscriptions_[i].callback &&
                        !(subscriptions_[i].death &&
                          subscriptions_[i].death->dead.load())) {
                        callbacks[i] = subscriptions_[i].callback;
                    }
                }
            }
            __android_log_print(result == sensors::Result::success
                                    ? ANDROID_LOG_INFO
                                    : ANDROID_LOG_VERBOSE,
                                kTag, "mux selection index=%u sequence=%u result=%d",
                                index, sequence, static_cast<int>(result));
            callback(result, sequence);
            if (result == sensors::Result::success) {
                const uint32_t word =
                    platform_->mux->active.load(std::memory_order_acquire);
                for (const auto& observer : observers) {
                    if (!observer || !observer->callback) continue;
                    auto state = observer->initial;
                    WorldMux::Describe(state, word);
                    auto status = observer->callback->handleCameraConfigUpdate(state);
                    (void)status;
                }
                for (const auto& subscriber : callbacks) {
                    if (!subscriber) continue;
                    auto status = subscriber->handleMuxModeTransitionResult(
                        index, sequence, result);
                    (void)status;
                }
            }
            return {};
        }
        callback(result, 0);
        return {};
    }

    std::shared_ptr<Platform> platform_;
    std::mutex subscription_mutex_;
    std::array<Subscription, 8> subscriptions_{};
};
}  // namespace

android::sp<sensors::ICameraProvider> createVrxCameraProvider() {
    try {
        auto platform = std::make_shared<Platform>();
        return new CameraProvider(std::move(platform));
    } catch (const std::bad_alloc&) {
        return nullptr;
    }
}
}  // namespace vrx
