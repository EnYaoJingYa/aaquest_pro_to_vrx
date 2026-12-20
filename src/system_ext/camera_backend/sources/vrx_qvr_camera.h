#pragma once

#include <array>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <optional>
#include <span>
#include <string>
#include <string_view>
#include <vector>

struct AHardwareBuffer;

namespace vrx {

struct QvrCameraExposure {
    uint32_t duration_ns;
    int32_t sensitivity_iso;
};

struct QvrCameraReadout {
    int64_t sensor_skew_ns;
    int64_t output_skew_ns;
};

// Preserve original driver fields without guessing exposure/clock/format units.
// These are source metadata, not a Meta CameraFrameData encoding.
struct QvrCameraMetadata {
    uint32_t reserved_before_timestamp = 0;
    std::array<std::byte, 8> exposure{};
    std::array<std::byte, 20> format{};
    // Pinned original SDK GetFrame+0x34. Produced from SENSOR_SENSITIVITY
    // in ProcessCaptureResult -> JobProcessFrame -> shared frame+0x188.
    // For a composite pair this is the primary camera only; the second
    // camera's independently stored value must not be inferred from it.
    std::optional<int32_t> primary_sensitivity_iso = std::nullopt;
    std::optional<QvrCameraExposure> secondary_exposure = std::nullopt;
    // The pair's v9 frame record exports skew only for the primary lens.
    // The producer can write zero when no skew metadata is available.
    std::optional<QvrCameraReadout> primary_readout = std::nullopt;
    std::optional<uint64_t> secondary_timestamp = std::nullopt;
    int secondary_timestamp_error = 0;
};

struct QvrCameraClockSample {
    uint64_t read_begin_monotonic_ns = 0;
    uint64_t read_end_monotonic_ns = 0;
    uint64_t read_end_boottime_ns = 0;
    int status = 0;
    uint64_t read_after_boottime_monotonic_ns = 0;
};

enum class QvrCameraTimestampSource { unknown, monotonic, boottime };

// Map a verified HAL capture clock into the original consumer's host
// monotonic clock. Offset is bracketed around the BOOTTIME observation;
// comparing camera arrival lag cannot establish the source clock.
int QvrCaptureMonotonic(uint64_t captured_ns, QvrCameraTimestampSource source,
                        const QvrCameraClockSample& sample, uint64_t& output) noexcept;

struct QvrCameraTiming {
    uint64_t exposure_start_native_ns;
    uint64_t exposure_midpoint_native_ns;
    uint64_t exposure_end_native_ns;
    uint32_t exposure_duration_ns;
};

// Original QVRCameraDeviceClient::SyncMatchFrame reads the UINT32 at native
// frame+0x10, adds half/all of it to native timestamp+0x08, and compares with
// offsetNs/toleranceNs. The following four bytes are not a second exposure
// value or a floating-point duration. No host/Meta clock conversion occurs.
int DecodeQvrCameraTiming(uint64_t native_timestamp, const QvrCameraMetadata& metadata,
                          QvrCameraTiming& output) noexcept;

// Exact SDK output stride, not a Meta calibration object or an IPC wire type.
// Decode physical fields before exporting these records to another interface.
struct alignas(8) QvrRawCameraCalibration { std::array<std::byte, 152> bytes; };
// Original SDK GetProperties v1 sensor records. These include the physical
// transform preceding the nominal optics; per-frame intrinsics alone do not.
// Owned copies: the SDK's array/linked-list pointers expire on detach.
struct alignas(8) QvrRawCameraSensorProperties { std::array<std::byte, 352> bytes; };
struct QvrCameraSensorCrop {
    uint32_t active_width;
    uint32_t active_height;
    uint32_t left;
    uint32_t right;
    uint32_t top;
    uint32_t bottom;
    uint32_t bin_x;
    uint32_t bin_y;
};
static_assert(sizeof(QvrCameraSensorCrop) == 32);
struct QvrCameraCalibrationBatch {
    int32_t frame_number;
    uint64_t native_timestamp;
    uint32_t exposure_duration_ns;
    std::vector<QvrRawCameraCalibration> sensors;
    QvrCameraClockSample clocks;
    std::optional<int32_t> primary_sensitivity_iso = std::nullopt;
    // Actual acquired image dimensions from GetFrameEx's image descriptor,
    // independent of calibration dimensions (which the SDK may fall back to).
    uint32_t image_width = 0;
    uint32_t image_height = 0;
    std::optional<QvrCameraExposure> secondary_exposure = std::nullopt;
    std::vector<QvrCameraSensorCrop> sensor_crops;
    std::vector<QvrRawCameraSensorProperties> sensor_properties;
    std::optional<QvrCameraReadout> primary_readout = std::nullopt;
};
static_assert(sizeof(QvrRawCameraCalibration) == 152);

struct QvrCameraFrame {
    int32_t number;
    uint64_t timestamp;
    uint32_t width;
    uint32_t height;
    std::span<const uint8_t> pixels;
    QvrCameraMetadata metadata{};
    // Paired host observations, NOT an assertion about the native timestamp's
    // units/domain. Keep them attached to this exact acquired frame.
    QvrCameraClockSample clocks{};
};

struct QvrCameraLayout {
    std::string format;
    std::string arrangement;
};

struct QvrCameraCalibration {
    std::string_view name;
    uint32_t width;
    uint32_t height;
    std::array<double, 2> focal_length;
    std::array<double, 2> principal_point;
    std::array<double, 4> fisheye;
    std::array<double, 9> rig_rotation;
    std::array<double, 3> rig_translation;
    double time_alignment;
};

struct QvrCameraPlane {
    std::span<const uint8_t> pixels;
    uint32_t stride;
};

// Returns views in the order in which the native stream packs its two sensors.
// The calibration supplies the expected dimensions of one sensor.
int SplitQvrCameraY8(const QvrCameraFrame& frame, const QvrCameraLayout& layout,
                     const QvrCameraCalibration& sensor, std::array<QvrCameraPlane, 2>& planes);

// Copy into disjoint caller-owned packed image planes before releasing the
// native frame. Destinations must also be disjoint from the native pixels.
int CopyQvrCameraY8(const QvrCameraFrame& frame, const QvrCameraLayout& layout,
                    const QvrCameraCalibration& sensor, std::span<uint8_t> first,
                    std::span<uint8_t> second);

using ConsumeQvrCameraFrame = int (*)(void* context, const QvrCameraFrame& frame) noexcept;

// Lenovo 1154 native_pair "rgb". Both hardware buffers belong to the same
// acquired SDK frame. Neither buffer may be retained or unlocked by callers.
struct QvrColorPair {
    int32_t number;
    std::array<AHardwareBuffer*, 2> buffers;
    std::array<const void*, 2> sdk_mappings;
    std::array<uint64_t, 2> timestamps;
    std::array<QvrCameraExposure, 2> exposures;
    std::array<QvrCameraReadout, 2> readouts;
    QvrCameraClockSample clocks;
};
using ConsumeQvrColorPair = int (*)(void*, const QvrColorPair&) noexcept;

enum class QvrCameraClientKind { vendor, system_sdk };

struct QvrCameraConnection {
    QvrCameraClientKind kind = QvrCameraClientKind::vendor;
    // Empty selects the original library name for the explicit kind. There is
    // no fallback from one client/namespace to the other after failure.
    std::string library;
    // Optional borrowed JavaVM and Android Context for the original SDK's
    // XRCB route. Both must remain valid through the camera's destruction.
    // With neither supplied the SDK needs the native XRBootStrapService.
    void* java_vm = nullptr;
    void* java_context = nullptr;
    // ROM system-service hosts can isolate the stock SDK and its own NDK C++
    // runtime without relying on LD_LIBRARY_PATH across an init transition.
    bool isolated_sdk_namespace = false;
};

// Serialized owner of one Lenovo camera client and stream. Frame memory is
// available only during the callback, which must not call QvrCamera methods.
// The QVR timestamp stays in its source clock.
class QvrCamera {
public:
    QvrCamera() = default;
    ~QvrCamera();
    QvrCamera(const QvrCamera&) = delete;
    QvrCamera& operator=(const QvrCamera&) = delete;

    int Connect();
    int Connect(const QvrCameraConnection& connection);
    int ListCameras(std::vector<std::string>& names);
    int Start(const std::string& camera_name);
    int WaitForStart() const;
    int WaitForStart(std::chrono::steady_clock::time_point deadline) const;
    int GetLayout(QvrCameraLayout& layout) const;
    // Measure and verify the nominal rate from acquired hardware samples.
    int GetStreamFrameRate(uint32_t& frames_per_second);
    int ReadLatest(ConsumeQvrCameraFrame consume, void* context);
    bool ColorReleaseFailed() const { return color_release_failed_; }
    int ReadColorPair(ConsumeQvrColorPair consume, void* context);
    // Original SDK v9 GetFrameEx + calibration output chain. Acquires/releases
    // its own native frame; never call while a ReadLatest callback holds one.
    int ReadCalibration(QvrCameraCalibrationBatch& output);
    // Reviewed SDK v9 control entry. Units/encoding remain native until the
    // physical sensor contract is established. Zero means the original SDK
    // queued a request, not that a frame has already applied it.
    int SetNativeExposureAndGain(uint64_t exposure, int32_t gain);
    int Stop();
    const std::string& LibraryError() const { return library_error_; }

private:
    struct ClientOps;
    struct DeviceOps;
    struct SdkHelper;
    static bool ValidDeviceOps(const DeviceOps* ops);
    int CaptureStatus() const;
    int ReadSecondaryExposure(int32_t number, QvrCameraExposure& output);
    int ReadPrimaryReadout(int32_t number, QvrCameraReadout& output);
    int ReadSensorProperties(std::vector<QvrRawCameraSensorProperties>& output);
    int ReadTrackingPairTimestamp(int32_t number, uint64_t timestamp,
                                   const QvrCameraExposure& exposure, uint64_t& secondary,
                                   QvrColorPair* color = nullptr);
    int MapTrackingRings();
    void CloseTrackingRings();

    struct TrackingRing {
        void* mapping = nullptr;
        uint32_t size = 0;
        uint32_t entries_offset = 0;
        uint32_t count = 0;
    };
    bool color_release_failed_ = false;
    std::array<uint32_t, 2> tracking_ring_ids_{};
    std::array<TrackingRing, 2> tracking_rings_{};

    void* library_ = nullptr;
    const ClientOps* client_ops_ = nullptr;
    const DeviceOps* device_ops_ = nullptr;
    void* client_ = nullptr;
    void* device_ = nullptr;
    SdkHelper* sdk_client_ = nullptr;
    SdkHelper* sdk_device_ = nullptr;
    SdkHelper* (*sdk_attach_)(SdkHelper*, const char*) = nullptr;
    int32_t last_frame_ = -1;
    unsigned dropped_frames_ = 0;
    std::vector<std::string> camera_names_;
    std::string library_error_;
};

}  // namespace vrx
