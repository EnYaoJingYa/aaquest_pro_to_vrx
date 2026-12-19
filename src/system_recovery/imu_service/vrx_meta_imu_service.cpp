#include "vrx_meta_imu.h"

#include <android/log.h>
#include <sys/system_properties.h>

#include <cerrno>
#include <cmath>
#include <fstream>
#include <iomanip>
#include <locale>
#include <sstream>
#include <string_view>
#include <utility>

namespace {
constexpr char tag[] = "VrxMetaImuService";
constexpr char profile_path[] = "/system_ext/etc/vrx-meta-imu.profile";
constexpr char vrx_fingerprint[] = "Lenovo/kona:11/RKQ1.231213.001/1154:user/release-keys";
constexpr size_t max_profile_bytes = 256 * 1024;

int ReadBinding(vrx::VrxMetaImuBinding& binding) {
    char fingerprint[PROP_VALUE_MAX]{};
    __system_property_get("ro.vendor.build.fingerprint", fingerprint);
    if (std::string_view(fingerprint) != vrx_fingerprint) return -ENODEV;

    std::ifstream profile(profile_path, std::ios::binary);
    if (!profile) return -ENOENT;
    std::string contents(max_profile_bytes + 1, '\0');
    profile.read(contents.data(), contents.size());
    if (profile.bad()) return -EIO;
    contents.resize(static_cast<size_t>(profile.gcount()));
    if (contents.empty() || contents.size() > max_profile_bytes) return -EMSGSIZE;
    if (contents.find('\0') != std::string::npos) return -EBADMSG;
    std::istringstream input(std::move(contents));
    input.imbue(std::locale::classic());

    std::string schema, sensor_info, factory, online, bias_treatment;
    int version = 0;
    uint32_t rate_millihz = 0;
    vrx::VrxMetaImuBinding ready{};
    if (!(input >> schema >> version >> ready.source_period_us
                >> rate_millihz >> ready.max_accel_gap_ns >> bias_treatment) ||
            schema != "vrx1154-v74-imu" || version != 3 ||
            ready.source_period_us != vrx::vrx_direct_imu_period_us ||
            rate_millihz != vrx::vrx_direct_imu_rate_millihz ||
            !ready.max_accel_gap_ns || ready.max_accel_gap_ns > 1'000'000'000) return -EPROTO;
    if (bias_treatment == "raw") ready.bias_treatment = vrx::VrxImuBiasTreatment::raw;
    else if (bias_treatment == "subtract_android_estimate")
        ready.bias_treatment = vrx::VrxImuBiasTreatment::subtract_android_estimate;
    else return -EPROTO;
    for (double& value : ready.device_from_android) {
        if (!(input >> value) || !std::isfinite(value)) return -EPROTO;
    }
    if (!(input >> std::quoted(sensor_info) >> std::quoted(factory) >> std::quoted(online)) ||
            sensor_info.empty() || factory.empty()) return -ENODATA;
    input >> std::ws;
    if (!input.eof()) return -EPROTO;

    // Original Sensor<Imu>::getProperties returns sensor info, fixed role,
    // factory and online calibration, and the reported rate, in that order.
    // At v74 RVA 0xb2974 a missing online file only empties its string;
    // sensor-info or factory failure, in contrast, changes the result code.
    ready.properties.field0 = sensor_info;
    ready.properties.field1 = "HMD IMU";
    ready.properties.field2 = factory;
    ready.properties.field3 = online;
    ready.properties.sample_rate = rate_millihz / 1000.0f;
    ready.native_rate = {rate_millihz, rate_millihz};
    binding = std::move(ready);
    return 0;
}
} // namespace

int main() {
    vrx::VrxMetaImuBinding binding{};
    const int read = ReadBinding(binding);
    if (read) {
        __android_log_print(ANDROID_LOG_ERROR, tag, "profile=%s result=%d", profile_path, read);
        return 1;
    }
    android::hardware::configureRpcThreadpool(4, true);
    if (vrx::meta::IImu::tryGetService("default", false)) {
        __android_log_write(ANDROID_LOG_ERROR, tag, "IImu/default already registered");
        return 2;
    }
    auto imu = vrx::CreateVrxMetaImuProvider(std::move(binding));
    if (!imu) {
        __android_log_write(ANDROID_LOG_ERROR, tag, "IImu physical binding rejected");
        return 3;
    }
    const auto registered = imu->registerAsService("default");
    __android_log_print(registered ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO, tag,
                        "IImu/default registration=%d", registered);
    if (registered) return 4;
    android::hardware::joinRpcThreadpool();
    return 5;
}
