#include "vrx_meta_camera_calibration.h"

#include <android-base/unique_fd.h>
#include <cutils/ashmem.h>
#include <cutils/native_handle.h>
#include <sys/mman.h>

#include <algorithm>
#include <cerrno>
#include <cmath>
#include <cstring>
#include <iomanip>
#include <limits>
#include <locale>
#include <numeric>
#include <set>
#include <sstream>

namespace vrx {
namespace {
template <typename T>
T Read(const std::byte* bytes, size_t offset) noexcept {
    T value;
    std::memcpy(&value, bytes + offset, sizeof(value));
    return value;
}

bool Finite(std::span<const double> values) noexcept {
    return std::all_of(values.begin(), values.end(), [](double value) {
        return std::isfinite(value);
    });
}

using Quaternion = std::array<double, 4>;
using Vector = std::array<double, 3>;

Quaternion Multiply(const Quaternion& a, const Quaternion& b) {
    const auto& [ax, ay, az, aw] = a;
    const auto& [bx, by, bz, bw] = b;
    return {aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw,
            aw * bw - ax * bx - ay * by - az * bz};
}

Quaternion Conjugate(const Quaternion& q) {
    return {-q[0], -q[1], -q[2], q[3]};
}

bool Normalize(Quaternion& q) {
    const double squared_norm = std::inner_product(q.begin(), q.end(), q.begin(), 0.0);
    if (!std::isfinite(squared_norm) || std::abs(squared_norm - 1.0) > 1e-5) return false;
    const double norm = std::sqrt(squared_norm);
    for (double& coefficient : q) coefficient /= norm;
    return true;
}

bool MatchesFactoryReference(const Quaternion& measured, const Quaternion& expected,
                             const Vector& measured_origin, const Vector& expected_origin) {
    // Antipodal quaternions encode the same rotation. SDK factory values have
    // passed through float, whereas the stored rotation vector uses decimal.
    const double alignment = std::inner_product(measured.begin(), measured.end(), expected.begin(), 0.0);
    const double sign = alignment < 0 ? -1.0 : 1.0;
    return std::equal(measured.begin(), measured.end(), expected.begin(),
                      [sign](double a, double b) { return std::abs(a - sign * b) <= 1e-6; }) &&
           std::equal(measured_origin.begin(), measured_origin.end(), expected_origin.begin(),
                      [](double a, double b) { return std::abs(a - b) <= 1e-7; });
}

Vector Rotate(const Quaternion& rotation, const Vector& vector) {
    const auto [x, y, z, ignored] = Multiply(
        Multiply(rotation, {vector[0], vector[1], vector[2], 0}), Conjugate(rotation));
    return {x, y, z};
}

bool MatchesFactoryLens(const VrxCameraOptics& live, const QvrCameraCalibration& factory,
                        const Quaternion& camera_from_body, const Quaternion& body_from_reference,
                        const Vector& reference_origin_in_body) {
    // The original SDK reports the same stored intrinsics rounded through
    // float. The active tracking modes have no crop or scale change.
    constexpr double pixel_tolerance = 1e-4;
    if (live.name != factory.name || live.width != factory.width || live.height != factory.height ||
            std::abs(live.focal_x - factory.focal_length[0]) > pixel_tolerance ||
            std::abs(live.focal_y - factory.focal_length[1]) > pixel_tolerance ||
            std::abs(live.center_x - factory.principal_point[0]) > pixel_tolerance ||
            std::abs(live.center_y - factory.principal_point[1]) > pixel_tolerance ||
            !std::equal(live.fisheye.begin(), live.fisheye.end(), factory.fisheye.begin(),
                [](double a, double b) { return std::abs(a - b) <= 1e-7; })) return false;

    // Persist Rig is T_Camera_TrackingA. The SDK reports T_Camera_Body.
    // Compare the composed transform in the factory reference-camera frame.
    const Quaternion camera_from_reference = Multiply(camera_from_body, body_from_reference);
    const Vector rotated_origin = Rotate(camera_from_body, reference_origin_in_body);
    for (size_t i = 0; i < 3; ++i) {
        if (std::abs(live.camera_from_body_translation[i] + rotated_origin[i] - factory.rig_translation[i]) > 1e-7)
            return false;
        Vector axis{};
        axis[i] = 1;
        const Vector rotated_axis = Rotate(camera_from_reference, axis);
        for (size_t row = 0; row < 3; ++row)
            if (std::abs(rotated_axis[row] - factory.rig_rotation[3 * row + i]) > 1e-6)
                return false;
    }
    return true;
}

bool ValidJsonText(std::string_view value) {
    // Only printable ASCII identity strings are accepted. std::quoted escapes
    // quotes and backslashes, and never writes unescaped control characters.
    return !value.empty() && std::all_of(value.begin(), value.end(), [](unsigned char character) {
        return character >= 0x20 && character < 0x7f;
    });
}

int TextRegion(const char* name, std::string_view text, ::android::base::unique_fd& output) {
    if (text.size() >= static_cast<size_t>(std::numeric_limits<int>::max())) return -EOVERFLOW;
    if (text.find('\0') != std::string_view::npos) return -EINVAL;
    const size_t length = text.size() + 1;
    ::android::base::unique_fd fd(ashmem_create_region(name, length));
    if (fd.get() < 0) return -errno;
    void* data = mmap(nullptr, length, PROT_READ | PROT_WRITE, MAP_SHARED, fd.get(), 0);
    if (data == MAP_FAILED) return -errno;
    if (!text.empty()) std::memcpy(data, text.data(), text.size());
    static_cast<char*>(data)[text.size()] = '\0';
    if (munmap(data, length) != 0) return -errno;
    // Drop write permission before exporting the handle. No writable mapping
    // remains in the provider, and clients cannot obtain a writable mapping.
    if (ashmem_set_prot_region(fd.get(), PROT_READ) != 0) return -errno;
    output = std::move(fd);
    return 0;
}
} // namespace

int BindCameraDeviceToFactoryHead(MetaCameraCalibrationProfile& profile,
                                  const std::array<double, 3>& orientation_degrees,
                                  const std::array<double, 3>& head_offset_m) {
    Quaternion device_from_head = profile.device_from_body_xyzw;
    if (!Normalize(device_from_head) || !Finite(profile.device_from_body_translation_m) ||
            !Finite(orientation_degrees) || !Finite(head_offset_m)) return -EINVAL;

    // Original libmonado-service.so ComputePoseTransformations and Predict.
    // The right factor in left * measured * right maps the headset view
    // into the measured QXR body. The left factor adjusts the world, so it
    // does not participate in the transformation of this rigid camera rig.
    const auto axis_rotation = [](size_t axis, double degrees) {
        constexpr double radians_per_half_degree = 0.008726646259971648;
        const double half_angle = degrees * radians_per_half_degree;
        Quaternion rotation{0, 0, 0, std::cos(half_angle)};
        rotation[axis] = std::sin(half_angle);
        return rotation;
    };
    Quaternion body_from_head = Multiply(
        Multiply(axis_rotation(0, orientation_degrees[0]), axis_rotation(1, orientation_degrees[1])),
        axis_rotation(2, orientation_degrees[2] - 90));
    if (!Normalize(body_from_head)) return -EINVAL;
    Quaternion device_from_body = Multiply(device_from_head, Conjugate(body_from_head));
    if (!Normalize(device_from_body)) return -EINVAL;
    // The original right-factor translation is R_Body_Head * head_offset.
    // Inverting that factor gives the body origin at -head_offset in Head.
    const Vector offset = Rotate(device_from_head, head_offset_m);
    auto translation = profile.device_from_body_translation_m;
    for (size_t i = 0; i < translation.size(); ++i) translation[i] -= offset[i];
    if (!Finite(translation)) return -EINVAL;
    profile.device_from_body_xyzw = device_from_body;
    profile.device_from_body_translation_m = translation;
    return 0;
}

int DecodeVrxCameraOptics(const QvrCameraCalibrationBatch& batch, size_t sensor,
                          VrxCameraOptics& output) noexcept {
    if (batch.sensor_properties.size() != batch.sensors.size() ||
            sensor >= batch.sensors.size()) return -EINVAL;
    const auto* properties = batch.sensor_properties[sensor].bytes.data();
    const auto* frame = batch.sensors[sensor].bytes.data();
    const auto* nominal = properties + 200;
    if (Read<uint32_t>(properties, 0) != 0x51544900) return -EPROTO;
    const auto* name = reinterpret_cast<const char*>(properties + 28);
    const auto* end = static_cast<const char*>(std::memchr(name, '\0', 64));
    if (!end || end == name) return -EPROTO;
    // V107: model 5, four radial coefficients, no skew or extra distortion.
    // A crop/resize can move and scale the pinhole parameters. It cannot
    // change the radial coefficients or swap the association to another lens.
    constexpr uint32_t four_coefficient_fisheye = 5;
    if (Read<uint32_t>(frame, 128) != four_coefficient_fisheye ||
            Read<uint32_t>(nominal, 128) != four_coefficient_fisheye)
        return -ENOTSUP;
    for (size_t offset : {48u, 88u, 96u, 104u, 112u, 120u})
        if (Read<double>(frame, offset) != 0.0 || Read<double>(nominal, offset) != 0.0)
            return -ENOTSUP;
    const auto radial = Read<std::array<double, 4>>(frame, 56);
    if (radial != Read<std::array<double, 4>>(nominal, 56)) return -EPROTO;
    VrxCameraOptics ready{
        .name = std::string_view(name, static_cast<size_t>(end - name)),
        .width = Read<uint32_t>(frame, 8),
        .height = Read<uint32_t>(frame, 12),
        .focal_x = Read<double>(frame, 32),
        .focal_y = Read<double>(frame, 40),
        .center_x = Read<double>(frame, 16),
        .center_y = Read<double>(frame, 24),
        .fisheye = radial,
        .camera_from_body_xyzw = Read<std::array<double, 4>>(properties, 104),
        .camera_from_body_translation = Read<std::array<double, 3>>(properties, 136),
    };
    const auto& rotation = ready.camera_from_body_xyzw;
    const double squared_norm = std::inner_product(
        rotation.begin(), rotation.end(), rotation.begin(), 0.0);
    if (!ready.width || !ready.height ||
            !std::isfinite(ready.focal_x) || ready.focal_x <= 0 ||
            !std::isfinite(ready.focal_y) || ready.focal_y <= 0 ||
            !std::isfinite(ready.center_x) || !std::isfinite(ready.center_y) ||
            !Finite(radial) || !std::isfinite(squared_norm) ||
            std::abs(squared_norm - 1.0) > 1e-5 ||
            !Finite(ready.camera_from_body_translation)) return -EPROTO;
    output = ready;
    return 0;
}

int CheckFactoryOptics(const VrxCameraOptics& optics, const QvrCameraCalibration& lens,
                       const MetaCameraCalibrationProfile::FactoryReference& reference) noexcept {
    auto camera = optics.camera_from_body_xyzw;
    auto body = reference.body_from_tracking_a_xyzw;
    if (!Normalize(camera) || !Normalize(body) || !Finite(reference.tracking_a_origin_in_body_m))
        return -EINVAL;
    return MatchesFactoryLens(optics, lens, camera, body, reference.tracking_a_origin_in_body_m)
        ? 0 : -EXDEV;
}

int EncodeMetaCameraCalibration(std::span<const QvrCameraCalibrationBatch> batches,
                                const MetaCameraCalibrationProfile& profile, std::string& output) {
    if (!profile.projection_verified || profile.cameras.empty() || batches.empty()) return -ENODATA;
    Quaternion device_from_body = profile.device_from_body_xyzw;
    Vector body_origin_in_device = profile.device_from_body_translation_m;
    if (!Normalize(device_from_body) || !Finite(profile.device_from_body_translation_m) ||
            !ValidJsonText(profile.device_serial) || !ValidJsonText(profile.device_class) ||
            !ValidJsonText(profile.build_version) || !ValidJsonText(profile.algorithm_name) ||
            !ValidJsonText(profile.algorithm_version) || !ValidJsonText(profile.source_timestamp_utc) ||
            profile.source_unix_time <= 0) return -EINVAL;

    std::ostringstream json;
    json.imbue(std::locale::classic());
    json << std::setprecision(std::numeric_limits<double>::max_digits10)
         << R"({"FileFormat":{"Version":3,"Timestamp":)" << std::quoted(profile.source_timestamp_utc)
         << R"(,"UnixTime":)" << profile.source_unix_time << R"(,"Tags":[]})"
         << R"(,"CalibrationSource":"Factory","Serial":)" << std::quoted(profile.device_serial)
         << R"(,"DeviceClassInfo":{"DeviceClass":)" << std::quoted(profile.device_class)
         << R"(,"BuildVersion":)" << std::quoted(profile.build_version)
         << R"(},"AlgorithmName":)" << std::quoted(profile.algorithm_name)
         << R"(,"AlgorithmVersion":)" << std::quoted(profile.algorithm_version);
    if (profile.native_central_pupil_origin) {
        json << R"(,"OriginSpecification":{"Type":"CentralPupilFrameXRightYUpZBackward","ChildLabel":"VRX-nominal-CPF"})";
    }
    json << R"(,"CameraCalibrations":[)";

    const bool embedded = profile.device_class == "FromFile";
    if (embedded && (profile.build_version != "1154" || !profile.native_central_pupil_origin ||
                     !profile.native_reference ||
                     profile.cameras.size() != (profile.color ? 6u : 4u))) return -EPROTO;
    if (profile.color) {
        if (!embedded || batches.size() != 3) return -EPROTO;
        for (const auto& pair : batches) if (pair.sensors.size() != 2) return -EPROTO;
        constexpr std::string_view order[]{"trackingA", "trackingB", "ctrl-trackingA",
                                            "ctrl-trackingB", "rgb-left", "rgb-right"};
        for (size_t i = 0; i < profile.cameras.size(); ++i)
            if (profile.cameras[i].native_sensor != order[i] ||
                    profile.cameras[i].device_minus_camera_time_s != 0.0) return -EPROTO;
    }
    std::ostringstream cad, sensors;
    for (auto* stream : {&cad, &sensors}) {
        stream->imbue(std::locale::classic());
        *stream << std::setprecision(std::numeric_limits<double>::max_digits10);
    }
    std::set<std::string_view> names;
    std::set<std::string_view> labels;
    Quaternion body_from_reference{};
    Vector reference_origin_in_body{};
    size_t lens_index = 0;
    for (const auto& batch : batches) {
        if (batch.sensors.empty()) return -ENODATA;
        for (size_t sensor = 0; sensor < batch.sensors.size(); ++sensor, ++lens_index) {
            if (lens_index >= profile.cameras.size()) return -EINVAL;
            VrxCameraOptics optics{};
            const int decoded = DecodeVrxCameraOptics(batch, sensor, optics);
            if (decoded) return decoded;
            const auto& binding = profile.cameras[lens_index];
            if (optics.name != binding.native_sensor || !ValidJsonText(binding.meta_label) ||
                    (!binding.serial_number.empty() && !ValidJsonText(binding.serial_number)) ||
                    !binding.device_minus_camera_time_s ||
                    !std::isfinite(*binding.device_minus_camera_time_s) ||
                    !names.insert(optics.name).second || !labels.insert(binding.meta_label).second)
                return -EINVAL;
            Quaternion camera_from_body = optics.camera_from_body_xyzw;
            if (!Normalize(camera_from_body)) return -EPROTO;
            if (lens_index == 0) {
                body_from_reference = Conjugate(camera_from_body);
                reference_origin_in_body = Rotate(body_from_reference, optics.camera_from_body_translation);
                for (double& value : reference_origin_in_body) value = -value;
                if (profile.native_reference) {
                    if (optics.name != "trackingA") return -EPROTO;
                    auto factory_rotation = profile.native_reference->body_from_tracking_a_xyzw;
                    const auto& factory_origin = profile.native_reference->tracking_a_origin_in_body_m;
                    if (!Normalize(factory_rotation) || !Finite(factory_origin)) return -EINVAL;
                    if (!MatchesFactoryReference(body_from_reference, factory_rotation,
                                                 reference_origin_in_body, factory_origin)) return -EXDEV;

                    // Anchor the measured lens rig to the absolute factory
                    // body before applying the target device transform.
                    const auto factory_from_measured = Multiply(factory_rotation, camera_from_body);
                    auto offset = Rotate(factory_rotation, optics.camera_from_body_translation);
                    for (size_t axis = 0; axis < offset.size(); ++axis) offset[axis] += factory_origin[axis];
                    const auto translated = Rotate(device_from_body, offset);
                    for (size_t axis = 0; axis < translated.size(); ++axis)
                        body_origin_in_device[axis] += translated[axis];
                    device_from_body = Multiply(device_from_body, factory_from_measured);
                }
            }
            if (binding.native_factory &&
                    !MatchesFactoryLens(optics, *binding.native_factory, camera_from_body,
                                        body_from_reference, reference_origin_in_body)) return -EXDEV;
            Quaternion device_from_camera = Multiply(device_from_body, Conjugate(camera_from_body));
            if (!Normalize(device_from_camera)) return -EPROTO;
            // T_Device_Camera = T_Device_Body * inverse(T_Camera_Body).
            const auto rotated = Rotate(device_from_camera, optics.camera_from_body_translation);
            const Vector device_from_camera_m{
                body_origin_in_device[0] - rotated[0], body_origin_in_device[1] - rotated[1],
                body_origin_in_device[2] - rotated[2]};
            if (!Finite(device_from_camera_m)) return -ERANGE;
            const auto& [qx, qy, qz, qw] = device_from_camera;
            const auto& [tx, ty, tz] = device_from_camera_m;

            const auto transform = [&](std::ostream& dest) {
                dest << R"({"Translation":[)" << tx << ',' << ty << ',' << tz
                     << R"(],"UnitQuaternion":[)" << qw << ",[" << qx << ',' << qy << ',' << qz << "]]}";
            };
            const auto projection = [&](std::ostream& dest) {
                dest << R"({"Name":"KannalaBrandtK3","Params":[)"
                     << optics.focal_x << ',' << optics.focal_y << ','
                     << optics.center_x << ',' << optics.center_y;
                for (const double radial : optics.fisheye) dest << ',' << radial;
                dest << "]}";
            };
            if (lens_index != 0) json << ',';
            json << R"({"Label":)" << std::quoted(binding.meta_label)
                 << R"(,"SerialNumber":)" << std::quoted(binding.serial_number)
                 << R"(,"T_Device_Camera":)";
            transform(json);
            json << R"(,"Projection":)";
            projection(json);
            json << R"(,"TimeOffsetSec_Device_Camera":)" << *binding.device_minus_camera_time_s << '}';
            if (embedded) {
                // v74 0x28efef0 and 0x28f0170 key both maps by calibration label.
                const auto* rgb = lens_index < 4 ? nullptr : &(*profile.color)[lens_index - 4];
                const double pitch = rgb ? rgb->pixel_mm : profile.pixel_mm[lens_index];
                if (!binding.native_factory || optics.width != (rgb ? 2460u : 640u) ||
                    optics.height != (rgb ? 2460u : 480u) ||
                    !std::isfinite(pitch) || pitch <= 0 ||
                    binding.meta_label != "cam" + std::to_string(lens_index)) return -EPROTO;
                if (lens_index) { cad << ','; sensors << ','; }
                cad << std::quoted(binding.meta_label) << R"(:{"T_Device_Camera":)";
                transform(cad);
                cad << '}';
                sensors << std::quoted(binding.meta_label) << R"(:{"StreamId":)" << lens_index;
                if (rgb) {
                    if (std::abs(pitch - 0.0007) > 1e-10 || !rgb->readout_ns ||
                            rgb->readout_ns >= 1'000'000'000 / 90 ||
                            !std::isfinite(rgb->shot_noise) || rgb->shot_noise <= 0 ||
                            !std::isfinite(rgb->read_noise) || rgb->read_noise <= 0) return -ERANGE;
                    // Embedded Config parser uses ReadOutTimeSec (capital O).
                    sensors << R"(,"Function":["Rgb"],"SensorAndLens":{)"
                            << R"("LensModelName":"cmk_s5kjd1sp_xr","SensorModelName":"s5kjd1sp",)"
                            << R"("Shutter":{"Type":"Rolling","ReadOutTimeSec":)"
                            << rgb->readout_ns * 1e-9 << '}';
                } else {
                    sensors << R"(,"Function":["InsideOutTracking"],"SensorAndLens":{)"
                            << R"("LensModelName":"liteon_ov7251","SensorModelName":"ov7251",)"
                            << R"("Shutter":{"Type":"Global"})";
                }
                sensors << R"(,"Resolution":{"Width":)" << optics.width
                        << R"(,"Height":)" << optics.height << '}';
                // CamX 1154 initializes S and O to zero when neither module
                // coefficient block exists. These are the empty model terms,
                // never an assertion of noise-free images. See the build gate.
                if (rgb)
                    sensors << R"(,"ShotNoise":)" << rgb->shot_noise << R"(,"ReadNoise":)" << rgb->read_noise;
                else
                    sensors << R"(,"ShotNoise":0.0,"ReadNoise":0.0)";
                sensors << R"(,"PixelSizeMillimeter":)" << pitch
                        << R"(,"AveragePixelsPerRadian":)" << (optics.focal_x + optics.focal_y) / 2
                        << R"(,"BitDepth":8,"DefaultProjection":)";
                projection(sensors);
                sensors << "}}";
            }
        }
    }
    if (lens_index != profile.cameras.size()) return -EINVAL;
    json << ']';
    if (embedded) {
        if (!sensors || !cad) return -EIO;
        json << R"(,"Config":{"Version":3,"DeviceClassInfo":{"DeviceClass":"FromFile","BuildVersion":)"
             << std::quoted(profile.build_version)
             << R"(},"ConfigCad":{"OriginSpecification":{"Type":"CentralPupilFrameXRightYUpZBackward",)"
             << R"("ChildLabel":"VRX-nominal-CPF"},"CameraCad":{)" << cad.str()
             << R"(}},"SensorConfigs":{"CameraConfigs":{)" << sensors.str() << "}}}";
    }
    json << '}';
    if (!json) return -EIO;
    output = json.str();
    return 0;
}

int MakeMetaCameraCalibrationHandle(std::string_view factory, std::string_view online,
                                   ::android::hardware::hidl_handle& output) {
    if (factory.empty()) return -ENODATA;
    ::android::base::unique_fd factory_fd;
    ::android::base::unique_fd online_fd;
    int result = TextRegion("vrx-meta-camera-factory", factory, factory_fd);
    if (result != 0) return result;
    result = TextRegion("vrx-meta-camera-online", online, online_fd);
    if (result != 0) return result;
    native_handle_t* handle = native_handle_create(2, 0);
    if (!handle) return -ENOMEM;
    handle->data[0] = factory_fd.release();
    handle->data[1] = online_fd.release();
    ::android::hardware::hidl_handle ready;
    ready.setTo(handle, true);
    output = std::move(ready);
    return 0;
}
} // namespace vrx
