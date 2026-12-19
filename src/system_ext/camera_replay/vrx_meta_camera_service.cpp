#include "vrx_meta_camera_platform.h"
#include "vrx_meta_camera_mux_catalog.h"
#include "vrx_qvr_camera_factory_calibration.h"
#include "vrx_qvr_camera_factory_head.h"

#include <android/log.h>
#include <hidl/HidlTransportSupport.h>
#include <sys/system_properties.h>

#include <array>
#include <cerrno>
#include <cmath>
#include <fstream>
#include <iomanip>
#include <locale>
#include <sstream>
#include <string_view>
#include <utility>

namespace {
constexpr char tag[] = "VrxMetaCameraService";
constexpr char profile_path[] = "/system_ext/etc/vrx-meta-camera.profile";
constexpr char vrx_fingerprint[] = "Lenovo/kona:11/RKQ1.231213.001/1154:user/release-keys";
constexpr std::array<std::string_view, 4> sensor_names{
    "trackingA", "trackingB", "ctrl-trackingA", "ctrl-trackingB"};

int ReadPlatform(vrx::VrxMetaCameraPlatform& output) {
    char fingerprint[PROP_VALUE_MAX]{};
    __system_property_get("ro.vendor.build.fingerprint", fingerprint);
    if (std::string_view(fingerprint) != vrx_fingerprint) return -ENODEV;

    std::ifstream profile(profile_path, std::ios::binary);
    if (!profile) return -ENOENT;
    std::array<char, 8193> bytes{};
    profile.read(bytes.data(), bytes.size());
    const size_t count = static_cast<size_t>(profile.gcount());
    if (profile.bad()) return -EIO;
    if (!count || count == bytes.size()) return -EMSGSIZE;
    std::string contents(bytes.data(), count);
    if (contents.find('\0') != std::string::npos) return -EPROTO;
    std::istringstream input(std::move(contents));
    input.imbue(std::locale::classic());

    vrx::VrxMetaCameraSystem world{};
    auto& factory = world.factory_calibration;
    auto& source = world.endpoint.source;
    std::string schema;
    uint32_t version = 0;
    uint32_t utility_frequency = 0;
    uint32_t raw_image_mode = 0;
    uint32_t channel_count = 0;
    if (!(input >> schema >> version) || schema != "vrx1154-v74-camera" ||
            (version < 3 || version > 9)) return -EPROTO;
    if (version >= 8) {
        factory.device_serial = vrx::factory_camera_rig_serial;
    } else if (!(input >> std::quoted(factory.device_serial))) return -EPROTO;
    if (!(input >> std::quoted(factory.device_class) >> std::quoted(factory.build_version)
          >> std::quoted(factory.algorithm_name) >> std::quoted(factory.algorithm_version)
          >> std::quoted(world.endpoint.original_stream_name)) ||
          factory.device_class != (version == 9 ? "FromFile" : "Seacliff")) return -EPROTO;
    if (version == 9 && (factory.build_version != "1154" ||
            world.endpoint.original_stream_name != "worldTracking")) return -EPROTO;
    if (version >= 8) {
        // FastPath MonoCameraOculus::GetStreamList publishes one buffer stream with key zero.
        // SensorService converts the OV7251's class-4 RAW10 to format 1. VRX QVR already supplies Y8.
        source.stream_type = 0;
        source.format = 1;
    } else if (!(input >> source.stream_type >> source.format)) return -EPROTO;
    std::array<uint32_t, sensor_names.size()> orientations{};
    if (version == 3) {
        uint32_t common_orientation;
        if (!(input >> common_orientation) || !vrx::IsV74PhysicalCameraOrientation(common_orientation))
            return -EPROTO;
        orientations.fill(common_orientation);
    }
    if (version < 5 && !(input >> utility_frequency)) return -EPROTO;
    if (!(input >> raw_image_mode >> channel_count) ||
            raw_image_mode > 1 || channel_count > 16) return -EPROTO;
    if (source.format != 1 && source.format != 12) return -ENOTSUP;

    vrx::VrxMetaCameraPlatform ready;
    if (version < 5) ready.utility_frequency = static_cast<vrx::meta::UtilityFrequency>(utility_frequency);
    ready.raw_image_mode = raw_image_mode != 0;
    ready.channels.emplace();
    ready.camera_mux_catalog = vrx_meta_camera_mux_catalog;
    ready.channels->channels.resize(channel_count);
    for (size_t i = 0; i < channel_count; ++i)
        if (!(input >> ready.channels->channels[i])) return -EPROTO;

    // Rotation is xyzw and translation is in metres. V3-V5 supply
    // T_Device_Body. V6 supplies T_Device_NativeHead and uses the factory
    // headset calibration to derive T_Device_Body. Each lens
    // record carries the lens serial (empty when absent from factory data),
    // and, since v4, the v74 orientation of that lens's native Y8 plane.
    // V5 binds the factory camera-to-IMU delay, keeping legacy explicit
    // offsets for v3/v4. The backend binds labels to ERS IDs and measures the
    // utility frequency from the actual streams.
    factory.source_timestamp_utc = vrx::factory_camera_timestamp;
    factory.source_unix_time = vrx::factory_camera_mtime;
    factory.native_reference = vrx::MetaCameraCalibrationProfile::FactoryReference{
        vrx::factory_body_from_tracking_a_xyzw, vrx::factory_tracking_a_origin_in_body_m};
    if (version >= 7) {
        // V7 and later bind Device to the stereo origin verified in persist at build time.
        factory.device_from_body_xyzw = vrx::factory_cpf_from_head_xyzw;
        factory.device_from_body_translation_m = vrx::factory_head_origin_in_cpf_m;
        factory.native_central_pupil_origin = true;
    } else {
        for (double& value : factory.device_from_body_xyzw)
            if (!(input >> value) || !std::isfinite(value)) return -EPROTO;
        for (double& value : factory.device_from_body_translation_m)
            if (!(input >> value) || !std::isfinite(value)) return -EPROTO;
    }
    if (version >= 6) {
        const int result = vrx::BindCameraDeviceToFactoryHead(
            factory, vrx::factory_camera_head_orientation_degrees, vrx::factory_camera_head_offset_m);
        if (result) return result;
    }
    for (size_t i = 0; i < sensor_names.size(); ++i) {
        const auto& native = vrx::factory_camera_calibration[i];
        if (native.name != sensor_names[i]) return -EPROTO;
        vrx::MetaCameraCalibrationBinding lens;
        if (!(input >> lens.native_sensor >> std::quoted(lens.serial_number)) ||
                lens.native_sensor != native.name) return -EPROTO;
        double time_offset = native.time_alignment;
        if ((version < 5 && !(input >> time_offset)) || !std::isfinite(time_offset)) return -EPROTO;
        if (version >= 4 && (!(input >> orientations[i]) ||
                !vrx::IsV74PhysicalCameraOrientation(orientations[i]))) return -EPROTO;
        lens.device_minus_camera_time_s = time_offset;
        lens.native_factory = native;
        factory.cameras.push_back(std::move(lens));
    }
    input >> std::ws;
    if (!input.eof()) return -EPROTO;

    world.name = "worldTracking";
    world.purposes.assign(vrx::kVrxWorldPurposes.begin(), vrx::kVrxWorldPurposes.end());
    world.endpoint.world_purpose = "iot";
    // V8 binds the 1154 rig to the same generic frame type the producer
    // writes for this fixed worldTracking mode. No eye or RGB streams.
    if (version >= 8) world.frame_types = {static_cast<vrx::meta::FrameType>(10)};
    world.native_y8_orientations = orientations;
    source.streams = {{"tracking"}, {"ctrl-tracking"}};
    source.width = 640;
    source.height = 480;
    source.buffer_count = 8;
    ready.connection.kind = vrx::QvrCameraClientKind::system_sdk;
    ready.connection.library = "/system_ext/lib64/vrx_qxr/libqxrcamclient.so";
    ready.connection.isolated_sdk_namespace = true;
    ready.systems.push_back(std::move(world));
    output = std::move(ready);
    return 0;
}
} // namespace

int main() {
    vrx::VrxMetaCameraPlatform platform;
    const int profile = ReadPlatform(platform);
    if (profile) {
        __android_log_print(ANDROID_LOG_ERROR, tag,
            "camera service profile=%s result=%d", profile_path, profile);
        return 1;
    }
    android::hardware::configureRpcThreadpool(4, true);
    if (vrx::meta::ICameraProvider::tryGetService("default", false)) {
        __android_log_write(ANDROID_LOG_ERROR, tag, "ICameraProvider/default already registered");
        return 2;
    }
    android::sp<vrx::meta::ICameraProvider> service;
    const int registered = vrx::RegisterVrxMetaCameraProvider(std::move(platform), service);
    if (registered) return 3;
    android::hardware::joinRpcThreadpool();
    return 4;
}
