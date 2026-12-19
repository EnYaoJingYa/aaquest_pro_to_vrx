#include "vrx_qxr_color.h"
#include "vrx_meta_camera_calibration.h"
#include "vrx_native_camera_limits.h"
#include "vrx_qvr_camera_factory_calibration.h"

#include <cmath>

namespace vrx {
namespace {
constexpr std::span<const QvrCameraCalibration, 2> lenses{factory_camera_calibration + 4, 2};
static_assert(lenses[0].name == "rgb-left" && lenses[1].name == "rgb-right");
}  // namespace

int VrxColorSource::Start(const QvrCameraConnection& connection, uint64_t tolerance_ns) {
    if (camera_) return -EBUSY;
    if (!tolerance_ns || tolerance_ns >= 1'000'000'000 / 90 / 2) return -EINVAL;
    if (connection.kind != QvrCameraClientKind::system_sdk) return -ENOTSUP;
    NativeCameraLimits limits[2]{};
    const int verified = ReadVrxColorCameraLimits(limits);
    if (verified) return verified;
    auto camera = std::make_unique<QvrCamera>();
    int status = camera->Connect(connection);
    if (!status) status = camera->Start("rgb");
    if (!status) status = camera->WaitForStart();
    QvrCameraLayout layout;
    if (!status) status = camera->GetLayout(layout);
    if (status) return status;
    if (layout.format != "yuv420") return -ENOTSUP;
    pixel_mm_ = {limits[0].pixel_mm, limits[1].pixel_mm};
    camera_ = std::move(camera);
    tolerance_ns_ = tolerance_ns;
    return 0;
}

int VrxColorSource::Bind() {
    QvrCameraCalibrationBatch batch{};
    int status = camera_->ReadCalibration(batch);
    if (status) return status;
    if (batch.sensors.size() != lenses.size() || batch.sensor_crops.size() != lenses.size())
        return -EPROTO;
    const MetaCameraCalibrationProfile::FactoryReference reference{
        factory_body_from_tracking_a_xyzw, factory_tracking_a_origin_in_body_m};
    for (size_t i = 0; i < lenses.size(); ++i) {
        VrxCameraOptics optics{};
        status = DecodeVrxCameraOptics(batch, i, optics);
        if (!status) status = CheckFactoryOptics(optics, lenses[i], reference);
        if (status) return status;
        const auto& crop = batch.sensor_crops[i];
        if (crop.active_width - crop.left - crop.right != uint64_t{optics.width} * crop.bin_x ||
                crop.active_height - crop.top - crop.bottom != uint64_t{optics.height} * crop.bin_y)
            return -ENOTSUP;
        offsets_ns_[i] = std::llround(lenses[i].time_alignment * 1e9);
    }
    calibrated_.emplace(std::move(batch));
    return 0;
}

int VrxColorSource::EncodeRig(std::span<const QvrCameraCalibrationBatch> tracking,
                              const MetaCameraCalibrationProfile& world,
                              std::span<const VrxColorNoise> noise, std::string& output) {
    if (!camera_) return -ENOTCONN;
    if (world.device_class != "FromFile" || world.build_version != "1154" ||
            world.cameras.size() != 4 || world.color || tracking.size() != 2)
        return -EPROTO;
    if (noise.size() != 2) return -ENODATA;
    for (const auto& n : noise)
        if (!std::isfinite(n.shot) || !std::isfinite(n.read) || n.shot <= 0 || n.read <= 0)
            return -ERANGE;
    if (!calibrated_) {
        const int status = Bind();
        if (status) return status;
    }
    auto profile = world;
    auto& color = profile.color.emplace();
    for (size_t i = 0; i < lenses.size(); ++i) {
        // VrxColorClock already applied the factory time offset.
        profile.cameras.push_back({std::string(lenses[i].name), i ? "cam5" : "cam4",
                                   {}, 0.0, lenses[i]});
        color[i] = {pixel_mm_[i], factory_rgb_readout_ns[i], noise[i].shot, noise[i].read};
    }
    const std::array batches{tracking[0], tracking[1], *calibrated_};
    return EncodeMetaCameraCalibration(batches, profile, output);
}

int VrxColorSource::Read(ConsumeVrxColor consume, void* context) {
    if (!camera_) return -ENOTCONN;
    if (!consume) return -EINVAL;
    if (!calibrated_) {
        const int status = Bind();
        if (status) return status;
    }
    struct Request {
        VrxColorSource& source;
        ConsumeVrxColor consume;
        void* context;
    } request{*this, consume, context};
    return camera_->ReadColorPair([](void* data, const QvrColorPair& pair) noexcept -> int {
        auto& [source, sink, opaque] = *static_cast<Request*>(data);
        VrxColorFrame frame{pair, {}, {}, lenses};
        for (size_t i = 0; i < lenses.size(); ++i) {
            auto& desc = frame.descriptors[i];
            AHardwareBuffer_describe(pair.buffers[i], &desc);
            if (desc.layers != 1 || desc.format != AHARDWAREBUFFER_FORMAT_Y8Cb8Cr8_420 ||
                    desc.width != lenses[i].width || desc.height != lenses[i].height)
                return -EPROTO;
        }
        const int status = source.clock_.Convert(pair, source.offsets_ns_, factory_rgb_readout_ns,
                                                 source.tolerance_ns_, frame.timing);
        return status ? status : sink(opaque, frame);
    }, &request);
}

int VrxColorSource::Stop() {
    const int status = camera_ ? camera_->Stop() : 0;
    camera_.reset();
    clock_ = {};
    calibrated_.reset();
    pixel_mm_ = {};
    return status;
}
}  // namespace vrx
