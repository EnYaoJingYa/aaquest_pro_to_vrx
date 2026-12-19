// Disabled, bounded hardware exercise for the production SDK source. It does
// not publish Meta camera identities, calibration, times or validity flags.
#include "vrx_qvr_camera.h"

#include <android/log.h>
#include <cerrno>
#include <chrono>
#include <cstring>
#include <thread>

#ifdef VRX_NATIVE_CAMERA_LIMITS_CHECK
#include "vrx_native_camera_limits.h"
#endif

namespace {
const vrx::QvrCameraConnection connection{
    .kind = vrx::QvrCameraClientKind::system_sdk,
    .library = "/system_ext/lib64/vrx_qxr/libqxrcamclient.so",
    .isolated_sdk_namespace = true,
};

#ifdef VRX_NATIVE_CAMERA_LIMITS_CHECK
int CheckNativeConfiguration() {
    vrx::NativeCameraLimits limits[4]{};
    const int static_limits = vrx::ReadVrxTrackingCameraLimits(limits);
    int rates = 0;
    for (const auto* name : {"tracking", "ctrl-tracking"}) {
        vrx::QvrCamera camera;
        int result = camera.Connect(connection);
        if (!result) result = camera.Start(name);
        if (!result) {
            vrx::QvrCameraCalibrationBatch calibration;
            const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(3);
            do {
                result = camera.ReadCalibration(calibration);
                if (result != -EAGAIN) break;
                std::this_thread::sleep_for(std::chrono::milliseconds(10));
            } while (std::chrono::steady_clock::now() < deadline);
        }
        uint32_t fps = 0;
        if (!result) result = camera.GetStreamFrameRate(fps);
        const int stopped = camera.Stop();
        __android_log_print(result ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO, "VrxNativeCameraLimits",
            "QXR stream=%s measured_nominal_rate_hz=%u result=%d stop=%d", name, fps, result, stopped);
        if (!rates) rates = result ? result : stopped;
    }
    __android_log_print(static_limits || rates ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO,
        "VrxNativeCameraLimits", "native configuration finished static_limits=%d native_rates=%d",
        static_limits, rates);
    return static_limits || rates ? 1 : 0;
}
#endif

struct Samples {
    const char* stream;
    unsigned count = 0;
    unsigned with_secondary_timestamp = 0;
};
int Receive(void* context, const vrx::QvrCameraFrame& frame) noexcept {
    auto& samples = *static_cast<Samples*>(context);
    uint64_t sum = 0;
    const size_t pixel_bytes = frame.pixels.size();
    for (size_t i = 0; i < pixel_bytes; i += 4096) sum += frame.pixels[i];
    __android_log_print(ANDROID_LOG_INFO, "VrxQxrCamera",
        "frame=%d native_time=%llu width=%u height=%u bytes=%zu sample_sum=%llu",
        frame.number, static_cast<unsigned long long>(frame.timestamp), frame.width, frame.height,
        frame.pixels.size(), static_cast<unsigned long long>(sum));
    uint64_t exposure_bits = 0;
    double exposure_as_double = 0;
    std::memcpy(&exposure_bits, frame.metadata.exposure.data(), sizeof(exposure_bits));
    std::memcpy(&exposure_as_double, frame.metadata.exposure.data(), sizeof(exposure_as_double));
    __android_log_print(ANDROID_LOG_INFO, "VrxQxrCamera",
        "clock stream=%s frame=%d native=%llu mono_begin=%llu mono_end=%llu boot_end=%llu status=%d exposure_bits=0x%016llx exposure_as_double=%.17g",
        samples.stream, frame.number, static_cast<unsigned long long>(frame.timestamp),
        static_cast<unsigned long long>(frame.clocks.read_begin_monotonic_ns),
        static_cast<unsigned long long>(frame.clocks.read_end_monotonic_ns),
        static_cast<unsigned long long>(frame.clocks.read_end_boottime_ns), frame.clocks.status,
        static_cast<unsigned long long>(exposure_bits), exposure_as_double);
    ++samples.count;
    if (frame.metadata.secondary_timestamp) {
        ++samples.with_secondary_timestamp;
        __android_log_print(ANDROID_LOG_INFO, "VrxQxrCamera",
            "source_times stream=%s frame=%d primary=%llu secondary=%llu", samples.stream, frame.number,
            static_cast<unsigned long long>(frame.timestamp),
            static_cast<unsigned long long>(*frame.metadata.secondary_timestamp));
    }
    return 0;
}
}
int main(int argc, char** argv) {
#ifdef VRX_NATIVE_CAMERA_LIMITS_CHECK
    if (argc == 2 && std::strcmp(argv[1], "--native-configuration") == 0)
        return CheckNativeConfiguration();
#else
    (void)argc;
    (void)argv;
#endif
    constexpr std::array<const char*, 2> streams{"tracking", "ctrl-tracking"};
    std::array<vrx::QvrCamera, streams.size()> cameras;
    for (size_t i = 0; i < streams.size(); ++i) {
        auto& camera = cameras[i];
        const char* name = streams[i];
        int result = camera.Connect(connection);
        __android_log_print(ANDROID_LOG_INFO, "VrxQxrCamera", "stream=%s connect=%d library_error=%s",
            name, result, camera.LibraryError().c_str());
        if (result != 0) return 1;
        std::vector<std::string> names;
        result = camera.ListCameras(names);
        for (const auto& entry : names)
            __android_log_print(ANDROID_LOG_INFO, "VrxQxrCamera", "enumerated=%s", entry.c_str());
        if (result == 0) result = camera.Start(name);
        vrx::QvrCameraLayout layout;
        if (result == 0) result = camera.GetLayout(layout);
        if (result != 0) {
            __android_log_print(ANDROID_LOG_ERROR, "VrxQxrCamera", "stream=%s setup=%d", name, result);
            return 2;
        }
        __android_log_print(ANDROID_LOG_INFO, "VrxQxrCamera", "stream=%s format=%s arrangement=%s",
            name, layout.format.c_str(), layout.arrangement.c_str());
    }
    for (size_t i = 0; i < streams.size(); ++i) {
        auto& camera = cameras[i];
        const char* name = streams[i];
        int result;
        vrx::QvrCameraCalibrationBatch calibration{};
        const auto calibration_end = std::chrono::steady_clock::now() + std::chrono::seconds(3);
        do {
            result = camera.ReadCalibration(calibration);
            if (result != -EAGAIN) break;
            std::this_thread::sleep_for(std::chrono::milliseconds(10));
        } while (std::chrono::steady_clock::now() < calibration_end);
        __android_log_print(result ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO, "VrxQxrCamera",
            "calibration stream=%s result=%d frame=%d native_time=%llu exposure_ns=%u sensors=%zu",
            name, result, calibration.frame_number,
            static_cast<unsigned long long>(calibration.native_timestamp),
            calibration.exposure_duration_ns, calibration.sensors.size());
        // A failed calibration query is this experiment's failure. Do not
        // continue pixel capture and call the calibration interface passed.
        if (result) return 4;
        constexpr char digits[] = "0123456789abcdef";
        for (size_t sensor = 0; sensor < calibration.sensors.size(); ++sensor) {
            const auto& bytes = calibration.sensors[sensor].bytes;
            std::array<char, 305> hex{};
            for (size_t i = 0; i < bytes.size(); ++i) {
                const unsigned value = std::to_integer<unsigned>(bytes[i]);
                hex[i * 2] = digits[value >> 4];
                hex[i * 2 + 1] = digits[value & 15];
            }
            __android_log_print(ANDROID_LOG_INFO, "VrxQxrCamera", "calibration stream=%s sensor=%zu raw=%s",
                                name, sensor, hex.data());
            const auto& crop = calibration.sensor_crops[sensor];
            __android_log_print(ANDROID_LOG_INFO, "VrxQxrCamera",
                "crop stream=%s sensor=%zu active=%ux%u edges=%u,%u,%u,%u bin=%ux%u image=%ux%u",
                name, sensor, crop.active_width, crop.active_height, crop.left, crop.right,
                crop.top, crop.bottom, crop.bin_x, crop.bin_y, calibration.image_width,
                calibration.image_height);
        }
    }
    std::array<Samples, streams.size()> samples{{{streams[0]}, {streams[1]}}};
    constexpr unsigned target = 40;
    const auto end = std::chrono::steady_clock::now() + std::chrono::seconds(8);
    while ((samples[0].count < target || samples[1].count < target) &&
            std::chrono::steady_clock::now() < end) {
        // Poll each ring in the same interval. Preserve both hardware
        // timestamps to distinguish shared triggers from nearest neighbours.
        for (size_t i = 0; i < streams.size(); ++i) {
            if (samples[i].count >= target) continue;
            const int result = cameras[i].ReadLatest(Receive, &samples[i]);
            if (result != 0 && result != -EAGAIN) {
                __android_log_print(ANDROID_LOG_ERROR, "VrxQxrCamera",
                    "stream=%s count=%u read=%d", streams[i], samples[i].count, result);
                return 3;
            }
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(4));
    }
    int status = 0;
    for (size_t i = 0; i < streams.size(); ++i) {
        const int stopped = cameras[i].Stop();
        __android_log_print(ANDROID_LOG_INFO, "VrxQxrCamera", "stream=%s count=%u result=%d stop=%d",
            streams[i], samples[i].count, samples[i].count == target ? 0 : -ETIMEDOUT, stopped);
        __android_log_print(ANDROID_LOG_INFO, "VrxQxrCamera", "stream=%s paired_source_times=%u of=%u",
            streams[i], samples[i].with_secondary_timestamp, samples[i].count);
        if (samples[i].count != target || stopped) status = 3;
    }
    if (!status)
        __android_log_write(ANDROID_LOG_INFO, "VrxQxrCamera", "Both original SDK camera streams completed concurrently");
    return status;
}
