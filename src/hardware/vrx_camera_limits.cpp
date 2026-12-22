#include "vrx_camera_limits.h"

#include <android/hidl/base/1.0/IBase.h>
#include <android/log.h>
#include <system/camera_metadata.h>

#include <algorithm>
#include <array>
#include <cerrno>
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <functional>
#include <memory>
#include <string>
#include <string_view>

namespace android::hardware::camera {
namespace common::V1_0 {
enum class Status : uint32_t { OK = 0 };
struct CameraResourceCost;
struct VendorTagSection;
}  // namespace common::V1_0

namespace device::V1_0 {
struct ICameraDevice;
}
namespace device::V3_2 {
struct ICameraDevice : ::android::hidl::base::V1_0::IBase {
    virtual Return<void> getResourceCost(
        std::function<void(common::V1_0::Status,
                           const common::V1_0::CameraResourceCost&)>) = 0;
    virtual Return<void> getCameraCharacteristics(
        std::function<void(common::V1_0::Status,
                           const hidl_vec<uint8_t>&)>) = 0;
};
}  // namespace device::V3_2

namespace provider::V2_4 {
struct ICameraProviderCallback;
struct ICameraProvider : ::android::hidl::base::V1_0::IBase {
    using Status = common::V1_0::Status;
    virtual Return<Status> setCallback(
        const sp<ICameraProviderCallback>&) = 0;
    virtual Return<void> getVendorTags(
        std::function<void(Status,
                           const hidl_vec<common::V1_0::VendorTagSection>&)>) = 0;
    virtual Return<void> getCameraIdList(
        std::function<void(Status, const hidl_vec<hidl_string>&)>) = 0;
    virtual Return<void> isSetTorchModeSupported(
        std::function<void(Status, bool)>) = 0;
    virtual Return<void> getCameraDeviceInterface_V1_x(
        const hidl_string&,
        std::function<void(Status, const sp<device::V1_0::ICameraDevice>&)>) = 0;
    virtual Return<void> getCameraDeviceInterface_V3_x(
        const hidl_string&,
        std::function<void(Status, const sp<device::V3_2::ICameraDevice>&)>) = 0;
    static sp<ICameraProvider> tryGetService(const std::string&, bool getStub);
};
}  // namespace provider::V2_4
}  // namespace android::hardware::camera

namespace vrx {
namespace {
using ::android::hardware::hidl_string;
using ::android::hardware::hidl_vec;
using ::android::hardware::camera::common::V1_0::Status;
using ::android::hardware::camera::device::V3_2::ICameraDevice;
using ::android::hardware::camera::provider::V2_4::ICameraProvider;
constexpr char kTag[] = "VrxCameraLimits";

int DecodeLimits(const hidl_vec<uint8_t>& bytes, CameraHardwareLimits& output) {
    if (bytes.size() == 0) return -ENODATA;
    std::unique_ptr<camera_metadata_t, decltype(&free_camera_metadata)> metadata(
        allocate_copy_camera_metadata_checked(
            reinterpret_cast<const camera_metadata_t*>(bytes.data()), bytes.size()),
        free_camera_metadata);
    if (!metadata) return -EBADMSG;
    camera_metadata_ro_entry_t exposure{}, sensitivity{};
    if (find_camera_metadata_ro_entry(
            metadata.get(), ANDROID_SENSOR_INFO_EXPOSURE_TIME_RANGE, &exposure) ||
        find_camera_metadata_ro_entry(
            metadata.get(), ANDROID_SENSOR_INFO_SENSITIVITY_RANGE, &sensitivity)) {
        return -ENODATA;
    }
    if (exposure.type != TYPE_INT64 || sensitivity.type != TYPE_INT32 ||
        exposure.count != 2 || sensitivity.count != 2) {
        return -EPROTO;
    }
    if (exposure.data.i64[0] < 0 || exposure.data.i64[1] <= 0 ||
        exposure.data.i64[1] < exposure.data.i64[0] ||
        sensitivity.data.i32[0] <= 0 ||
        sensitivity.data.i32[1] < sensitivity.data.i32[0]) {
        return -EPROTO;
    }
    CameraHardwareLimits ready{};
    ready.min_exposure_ns = static_cast<uint64_t>(exposure.data.i64[0]);
    ready.max_exposure_ns = static_cast<uint64_t>(exposure.data.i64[1]);
    ready.min_iso = static_cast<uint32_t>(sensitivity.data.i32[0]);
    ready.max_iso = static_cast<uint32_t>(sensitivity.data.i32[1]);

    camera_metadata_ro_entry_t size{}, pixels{};
    if (!find_camera_metadata_ro_entry(
            metadata.get(), ANDROID_SENSOR_INFO_PHYSICAL_SIZE, &size) &&
        !find_camera_metadata_ro_entry(
            metadata.get(), ANDROID_SENSOR_INFO_PIXEL_ARRAY_SIZE, &pixels) &&
        size.type == TYPE_FLOAT && size.count == 2 &&
        pixels.type == TYPE_INT32 && pixels.count == 2 &&
        pixels.data.i32[0] == 640 && pixels.data.i32[1] == 480) {
        const double x = size.data.f[0] / 640.0;
        const double y = size.data.f[1] / 480.0;
        if (std::isfinite(x) && std::isfinite(y) && x > 0 && y > 0 &&
            std::abs(x - y) <= 1e-5 * x) {
            ready.pixel_mm = (x + y) / 2.0;
        }
    }
    camera_metadata_ro_entry_t clock{};
    if (!find_camera_metadata_ro_entry(
            metadata.get(), ANDROID_SENSOR_INFO_TIMESTAMP_SOURCE, &clock) &&
        clock.type == TYPE_BYTE && clock.count == 1) {
        ready.boottime = clock.data.u8[0] ==
                         ANDROID_SENSOR_INFO_TIMESTAMP_SOURCE_REALTIME;
    }
    output = ready;
    return 0;
}

int ReadLimits(const std::array<std::string_view, 4>& sensors,
               CameraHardwareLimits (&output)[4]) {
    const auto provider = ICameraProvider::tryGetService("legacy/0", false);
    if (!provider) return -ENODEV;
    std::array<hidl_string, 4> names{};
    int result = -EIO;
    const auto listed = provider->getCameraIdList(
        [&](Status status, const hidl_vec<hidl_string>& devices) {
            if (status != Status::OK) return;
            for (const auto& device : devices) {
                const std::string_view name(device.c_str(), device.size());
                const size_t slash = name.rfind('/');
                if (slash == std::string_view::npos ||
                    !name.starts_with("device@3.") ||
                    !name.substr(0, slash).ends_with("/legacy")) {
                    continue;
                }
                const auto found =
                    std::find(sensors.begin(), sensors.end(), name.substr(slash + 1));
                if (found == sensors.end()) continue;
                auto& selected = names[found - sensors.begin()];
                if (!selected.empty()) {
                    result = -EPROTO;
                    return;
                }
                selected = device;
            }
            result = 0;
        });
    if (!listed.isOk() || result) return result ? result : -EIO;
    std::array<CameraHardwareLimits, 4> limits{};
    int first_error = 0;
    for (size_t i = 0; i < sensors.size(); ++i) {
        if (names[i].empty()) {
            if (!first_error) first_error = -ENODEV;
            continue;
        }
        ::android::sp<ICameraDevice> device;
        const auto requested = provider->getCameraDeviceInterface_V3_x(
            names[i], [&](Status status, const ::android::sp<ICameraDevice>& value) {
                if (status == Status::OK) device = value;
            });
        if (!requested.isOk() || !device) {
            if (!first_error) first_error = -EIO;
            continue;
        }
        int read_status = -EIO;
        const auto read = device->getCameraCharacteristics(
            [&](Status status, const hidl_vec<uint8_t>& bytes) {
                if (status == Status::OK) {
                    read_status = DecodeLimits(bytes, limits[i]);
                }
            });
        if (!read.isOk()) read_status = -EIO;
        __android_log_print(read_status ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO,
                            kTag,
                            "sensor=%u result=%d exposure_ns=%llu..%llu iso=%u..%u "
                            "pixel_mm=%.9f boottime=%d",
                            static_cast<unsigned>(i), read_status,
                            static_cast<unsigned long long>(limits[i].min_exposure_ns),
                            static_cast<unsigned long long>(limits[i].max_exposure_ns),
                            limits[i].min_iso, limits[i].max_iso,
                            limits[i].pixel_mm, int(limits[i].boottime));
        if (read_status && !first_error) first_error = read_status;
    }
    if (first_error) return first_error;
    for (size_t i = 0; i < limits.size(); ++i) {
        if (limits[i].pixel_mm <= 0 ||
            limits[i].min_iso == 0 || limits[i].max_iso < limits[i].min_iso ||
            limits[i].max_exposure_ns == 0) {
            return -ENOTSUP;
        }
    }
    std::copy(limits.begin(), limits.end(), output);
    return 0;
}
}  // namespace

int ReadTrackingCameraHardwareLimits(CameraHardwareLimits (&output)[4]) {
    return ReadLimits({"1", "5", "0", "4"}, output);
}
}  // namespace vrx
