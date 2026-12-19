#include "vrx_native_camera_limits.h"

#include <android/hidl/base/1.0/IBase.h>
#include <android/log.h>
#include <system/camera_metadata.h>

#include <algorithm>
#include <array>
#include <cerrno>
#include <memory>
#include <cmath>
#include <string_view>

// Read-only prefixes of the original AOSP HIDL interfaces. The builder
// verifies the two BnHwCameraProvider calls and the BnHwCameraDevice call
// against the exact transport binaries shipped in the donor system image.
namespace android::hardware::camera {
namespace common::V1_0 {
enum class Status : uint32_t { OK = 0 };
struct CameraResourceCost;
struct VendorTagSection;
} // namespace common::V1_0

namespace device::V1_0 {
struct ICameraDevice;
}
namespace device::V3_2 {
struct ICameraDevice : ::android::hidl::base::V1_0::IBase {
    virtual Return<void> getResourceCost(
        std::function<void(common::V1_0::Status, const common::V1_0::CameraResourceCost&)>) = 0;
    virtual Return<void> getCameraCharacteristics(
        std::function<void(common::V1_0::Status, const hidl_vec<uint8_t>&)>) = 0;
};
} // namespace device::V3_2

namespace provider::V2_4 {
struct ICameraProviderCallback;
struct ICameraProvider : ::android::hidl::base::V1_0::IBase {
    using Status = common::V1_0::Status;
    virtual Return<Status> setCallback(const sp<ICameraProviderCallback>&) = 0;
    virtual Return<void> getVendorTags(
        std::function<void(Status, const hidl_vec<common::V1_0::VendorTagSection>&)>) = 0;
    virtual Return<void> getCameraIdList(
        std::function<void(Status, const hidl_vec<hidl_string>&)>) = 0;
    virtual Return<void> isSetTorchModeSupported(std::function<void(Status, bool)>) = 0;
    virtual Return<void> getCameraDeviceInterface_V1_x(const hidl_string&,
        std::function<void(Status, const sp<device::V1_0::ICameraDevice>&)>) = 0;
    virtual Return<void> getCameraDeviceInterface_V3_x(const hidl_string&,
        std::function<void(Status, const sp<device::V3_2::ICameraDevice>&)>) = 0;
    static sp<ICameraProvider> tryGetService(const std::string&, bool getStub);
};
} // namespace provider::V2_4
} // namespace android::hardware::camera

namespace vrx {
namespace {
using ::android::hardware::hidl_string;
using ::android::hardware::hidl_vec;
using ::android::hardware::camera::common::V1_0::Status;
using ::android::hardware::camera::device::V3_2::ICameraDevice;
using ::android::hardware::camera::provider::V2_4::ICameraProvider;
constexpr char tag[] = "VrxNativeCameraLimits";

int DecodeCameraLimits(const hidl_vec<uint8_t>& bytes, NativeCameraLimits& output) {
    if (bytes.size() == 0) return -ENODATA;
    std::unique_ptr<camera_metadata_t, decltype(&free_camera_metadata)> metadata(
        allocate_copy_camera_metadata_checked(
            reinterpret_cast<const camera_metadata_t*>(bytes.data()), bytes.size()),
        free_camera_metadata);
    if (!metadata) return -EBADMSG;
    camera_metadata_ro_entry_t exposure{}, sensitivity{}, orientation{};
    if (find_camera_metadata_ro_entry(metadata.get(), ANDROID_SENSOR_INFO_EXPOSURE_TIME_RANGE,
                                      &exposure) ||
            find_camera_metadata_ro_entry(metadata.get(), ANDROID_SENSOR_INFO_SENSITIVITY_RANGE,
                                          &sensitivity) ||
            find_camera_metadata_ro_entry(metadata.get(), ANDROID_SENSOR_ORIENTATION,
                                          &orientation)) return -ENODATA;
    if (exposure.type != TYPE_INT64 || sensitivity.type != TYPE_INT32 ||
            orientation.type != TYPE_INT32 || exposure.count != 2 ||
            sensitivity.count != 2 || orientation.count != 1) {
        __android_log_print(ANDROID_LOG_ERROR, tag,
            "unexpected HAL metadata exposure_type=%u count=%zu sensitivity_type=%u count=%zu "
            "orientation_type=%u count=%zu",
            exposure.type, exposure.count, sensitivity.type, sensitivity.count,
            orientation.type, orientation.count);
        return -EPROTO;
    }
    __android_log_print(ANDROID_LOG_DEBUG, tag,
        "HAL reported exposure_ns=%lld..%lld iso=%d..%d orientation_degrees=%d",
        static_cast<long long>(exposure.data.i64[0]), static_cast<long long>(exposure.data.i64[1]),
        sensitivity.data.i32[0], sensitivity.data.i32[1], orientation.data.i32[0]);
    // The Lenovo HAL advertises 0 as the lower endpoint on these sensors.
    // Preserve that metadata, while still requiring a positive upper limit.
    if (exposure.data.i64[0] < 0 || exposure.data.i64[1] <= 0 ||
            exposure.data.i64[1] < exposure.data.i64[0] ||
            sensitivity.data.i32[0] <= 0 || sensitivity.data.i32[1] < sensitivity.data.i32[0] ||
            (orientation.data.i32[0] != 0 && orientation.data.i32[0] != 90 &&
             orientation.data.i32[0] != 180 && orientation.data.i32[0] != 270))
        return -EPROTO;
    output = {static_cast<uint64_t>(exposure.data.i64[0]), static_cast<uint64_t>(exposure.data.i64[1]),
              static_cast<uint32_t>(sensitivity.data.i32[0]), static_cast<uint32_t>(sensitivity.data.i32[1]),
              static_cast<uint32_t>(orientation.data.i32[0])};
    camera_metadata_ro_entry_t size{}, pixels{}, keys{};
    if (!find_camera_metadata_ro_entry(metadata.get(), ANDROID_SENSOR_INFO_PHYSICAL_SIZE, &size) &&
        !find_camera_metadata_ro_entry(metadata.get(), ANDROID_SENSOR_INFO_PIXEL_ARRAY_SIZE, &pixels) &&
        size.type == TYPE_FLOAT && size.count == 2 && pixels.type == TYPE_INT32 && pixels.count == 2 &&
        pixels.data.i32[0] == 640 && pixels.data.i32[1] == 480) {
        const double x = size.data.f[0] / 640.0, y = size.data.f[1] / 480.0;
        if (std::isfinite(x) && std::isfinite(y) && x > 0 && y > 0 &&
                std::abs(x - y) <= 1e-5 * x) output.pixel_mm = (x + y) / 2;
    }
    if (!find_camera_metadata_ro_entry(metadata.get(), ANDROID_REQUEST_AVAILABLE_RESULT_KEYS, &keys) &&
        keys.type == TYPE_INT32 && keys.count) {
        output.offers_noise_profile = std::find(keys.data.i32, keys.data.i32 + keys.count,
            ANDROID_SENSOR_NOISE_PROFILE) != keys.data.i32 + keys.count;
    }
    return 0;
}
} // namespace

int ReadVrxTrackingCameraLimits(NativeCameraLimits (&output)[4]) {
    // Match VRX 1154's trackingA/B, ctrl-trackingA/B physical rings.
    constexpr std::array<std::string_view, 4> sensors{"1", "5", "0", "4"};
    const auto provider = ICameraProvider::tryGetService("legacy/0", false);
    if (!provider) {
        __android_log_print(ANDROID_LOG_ERROR, tag, "legacy/0 camera provider unavailable");
        return -ENODEV;
    }
    std::array<hidl_string, sensors.size()> names;
    int result = -EIO;
    const auto listed = provider->getCameraIdList(
        [&](Status status, const hidl_vec<hidl_string>& devices) {
            if (status != Status::OK) {
                __android_log_print(ANDROID_LOG_ERROR, tag, "getCameraIdList status=%u",
                                    static_cast<uint32_t>(status));
                return;
            }
            const bool log_devices = __android_log_is_loggable(ANDROID_LOG_DEBUG, tag, ANDROID_LOG_INFO);
            for (const auto& device : devices) {
                if (log_devices) __android_log_print(ANDROID_LOG_DEBUG, tag, "listed %s", device.c_str());
                const std::string_view name(device.c_str(), device.size());
                const size_t slash = name.rfind('/');
                if (slash == std::string_view::npos || !name.starts_with("device@3.") ||
                        !name.substr(0, slash).ends_with("/legacy")) continue;
                const auto found = std::find(sensors.begin(), sensors.end(), name.substr(slash + 1));
                if (found == sensors.end()) continue;
                auto& selected = names[found - sensors.begin()];
                if (!selected.empty()) { result = -EPROTO; return; }
                selected = device;
            }
            result = 0;
        });
    if (!listed.isOk()) return -EIO;
    if (result) return result;
    std::array<NativeCameraLimits, sensors.size()> limits{};
    int first_error = 0;
    for (size_t i = 0; i < sensors.size(); ++i) {
        if (names[i].empty()) {
            __android_log_print(ANDROID_LOG_ERROR, tag, "physical camera %s absent from legacy/0",
                                sensors[i].data());
            if (!first_error) first_error = -ENODEV;
            continue;
        }
        ::android::sp<ICameraDevice> device;
        const auto requested = provider->getCameraDeviceInterface_V3_x(names[i],
            [&](Status status, const ::android::sp<ICameraDevice>& value) {
                if (status == Status::OK) device = value;
            });
        if (!requested.isOk() || !device) {
            __android_log_print(ANDROID_LOG_ERROR, tag, "unable to acquire %s", names[i].c_str());
            if (!first_error) first_error = -EIO;
            continue;
        }
        result = -EIO;
        const auto read = device->getCameraCharacteristics(
            [&](Status status, const hidl_vec<uint8_t>& bytes) {
                if (status == Status::OK) result = DecodeCameraLimits(bytes, limits[i]);
            });
        if (!read.isOk()) result = -EIO;
        __android_log_print(result ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO, tag,
            "getCameraCharacteristics device=%s result=%d exposure_ns=%llu..%llu iso=%u..%u "
            "sensor_orientation=%u pixel_mm=%.9f offers_noise_profile=%d",
            names[i].c_str(), result, static_cast<unsigned long long>(limits[i].min_exposure_ns),
            static_cast<unsigned long long>(limits[i].max_exposure_ns),
            limits[i].min_iso, limits[i].max_iso, limits[i].sensor_orientation,
            limits[i].pixel_mm, int(limits[i].offers_noise_profile));
        if (result && !first_error) first_error = result;
    }
    if (first_error) return first_error;
    std::copy(limits.begin(), limits.end(), output);
    return 0;
}
} // namespace vrx
