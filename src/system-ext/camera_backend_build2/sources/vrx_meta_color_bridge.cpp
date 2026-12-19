#include "vrx_meta_color_bridge.h"
#include "vrx_qvr_camera_factory_calibration.h"

#include <android/log.h>
#include <chrono>
#include <cmath>
#include <cstring>
#include <new>

namespace vrx {
namespace {
constexpr char tag[] = "VrxMetaColorBridge";
constexpr double kVrx1154UnityGainIso = 100.0;
constexpr uint32_t kVrx1154RgbWidth = 2460;
constexpr uint32_t kVrx1154RgbHeight = 2460;
constexpr uint32_t kVrx1154RgbStride = 2560;
constexpr uint32_t kVrx1154RgbChromaStep = 2;
constexpr uint64_t kVrx1154RgbChromaOffset = 0x640000;
constexpr uint64_t kVrx1154RgbAllocation = 0x960000;

int ReadPlanes(const VrxColorFrame& frame, VrxYuv420 (&output)[2]) {
    // The QXR SDK already owns the native AHardwareBuffer lock until
    // release_frame. Read its stable mapping directly instead of asking the
    // QTI mapper for a second interpretation of the same acquired buffer.
    for (size_t eye = 0; eye < 2; ++eye) {
        const auto& desc = frame.descriptors[eye];
        auto* const mapping = static_cast<uint8_t*>(
            const_cast<void*>(frame.pair.sdk_mappings[eye]));
        if (!mapping || desc.layers != 1 ||
                desc.format != AHARDWAREBUFFER_FORMAT_Y8Cb8Cr8_420 ||
                desc.width != kVrx1154RgbWidth ||
                desc.height != kVrx1154RgbHeight ||
                desc.stride != kVrx1154RgbStride) return -EPROTO;
        output[eye] = {
            mapping,
            mapping + kVrx1154RgbChromaOffset,
            mapping + kVrx1154RgbChromaOffset + 1,
            kVrx1154RgbStride,
            kVrx1154RgbStride,
            kVrx1154RgbChromaStep,
            kVrx1154RgbWidth,
            kVrx1154RgbHeight,
            kVrx1154RgbAllocation,
        };
        const int checked = CheckYuv420(output[eye]);
        if (checked) return checked;
    }
    return 0;
}
} // namespace

int MetaColorBridge::Create(const MetaColorBinding& binding, uint32_t count,
                            std::unique_ptr<MetaColorBridge>& output) {
    if (binding.camera_ids != std::array<uint32_t, 2>{4, 5} ||
            binding.frame_type < 2 || binding.frame_type > 17 ||
            binding.mode_index == 0xff || binding.slot_index == 0xff ||
            !binding.output_rate_hz || 90 % binding.output_rate_hz) return -EINVAL;
    try {
        auto bridge = std::unique_ptr<MetaColorBridge>(new MetaColorBridge);
        const int checked = ReadVrxColorCameraLimits(bridge->limits_);
        if (checked) return checked;
        const auto& lens = factory_camera_calibration[4];
        std::unique_ptr<MetaStereoFramePool> pool;
        const int status = MetaStereoFramePool::Create(lens.width, lens.height, 3, count, pool);
        if (status) return status;
        bridge->pool_ = std::move(pool);
        bridge->binding_ = binding;
        output = std::move(bridge);
        return 0;
    } catch (const std::bad_alloc&) { return -ENOMEM; }
}

int MetaColorBridge::Metadata(meta::CameraStreamMetadata& output) const {
    try {
        std::array<MetaCameraMetadataGroup, 2> groups{};
        for (unsigned eye = 0; eye < 2; ++eye)
            groups[eye] = {binding_.camera_ids[eye], binding_.stream_type, pool_->SharedBuffers(eye), {}};
        return MakeMetaCameraStreamMetadata(groups, output);
    } catch (const std::bad_alloc&) { return -ENOMEM; }
}

int MetaColorBridge::ImageLayouts(std::array<MetaCameraImageLayout, 2>& output) const {
    return pool_->ImageLayouts(output);
}

int MetaColorBridge::ReadAndPublish(VrxColorSource& source, MetaCameraQueue& queue, uint64_t& packet_id) {
    if (packet_id == UINT64_MAX) return -EOVERFLOW;
    struct Call {
        MetaColorBridge* bridge;
        uint64_t packet_id;
        Pending pending;
    };
    Call call{this, packet_id + 1, {}};
    const int native = source.Read(
        [](void* context, const VrxColorFrame& frame) noexcept -> int {
        auto& args = *static_cast<Call*>(context);
        try {
            const int result =
                args.bridge->Prepare(frame, args.packet_id, args.pending);
            if (!result) args.pending.prepared = true;
            return result;
        }
        catch (const std::bad_alloc&) { return -ENOMEM; }
        catch (...) { return -EIO; }
    }, &call);
    if (native) {
        // A QXR release failure is authoritative. Never expose an image whose
        // source lease could not be returned to the native camera service.
        if (call.pending.prepared) pool_->ReturnColor(call.pending.lease);
        return native;
    }
    if (!call.pending.prepared) return -EPROTO;
    return PublishPrepared(call.pending, queue, packet_id);
}

int MetaColorBridge::Prepare(const VrxColorFrame& frame, uint64_t packet_id,
                             Pending& output) {
    const auto& pair = frame.pair;
    // QvrCamera rejects duplicate native frames per Start. Frame counters
    // can restart after suspend, while the FMQ packet counter must not.
    if (pair.number < 0) return -ESTALE;
    if (static_cast<uint32_t>(pair.number) % (90 / binding_.output_rate_hz)) return -EAGAIN;
    output.frame_number = pair.number;
    VrxYuv420 planes[2]{};
    const int mapped = ReadPlanes(frame, planes);
    if (mapped) {
        __android_log_print(
            ANDROID_LOG_ERROR, tag,
            "map failed result=%d frame=%d descriptor=%ux%u/%ux%u",
            mapped, pair.number, frame.descriptors[0].width,
            frame.descriptors[0].height, frame.descriptors[1].width,
            frame.descriptors[1].height);
        return mapped;
    }
    auto& packet = output.packet;
    packet.packet_id = packet_id;
    packet.frame_count = 2;
    packet.mode_index = binding_.mode_index;
    packet.slot_index = binding_.slot_index;
    packet.frame_type = binding_.frame_type;
    for (size_t eye = 0; eye < 2; ++eye) {
        auto& value = packet.frames[eye];
        value.camera_id = binding_.camera_ids[eye];
        value.mode_index = packet.mode_index;
        value.slot_index = packet.slot_index;
        value.frame_type = packet.frame_type;
        value.stream_type = binding_.stream_type;
        value.frame_tag = binding_.frame_tag;
        const auto& limits = limits_[eye];
        const auto exposure = pair.exposures[eye];
        output.qxr_sensitivity[eye] = exposure.sensitivity_iso;
        if (exposure.sensitivity_iso <= 0 || exposure.duration_ns < limits.min_exposure_ns ||
                exposure.duration_ns > limits.max_exposure_ns) {
            __android_log_print(
                ANDROID_LOG_ERROR, tag,
                "exposure reject eye=%zu frame=%d duration_ns=%u sensitivity=%d "
                "duration_range=%llu..%llu",
                eye, pair.number, exposure.duration_ns,
                exposure.sensitivity_iso,
                static_cast<unsigned long long>(limits.min_exposure_ns),
                static_cast<unsigned long long>(limits.max_exposure_ns));
            return -ERANGE;
        }
        const auto iso = static_cast<uint32_t>(exposure.sensitivity_iso);
        if (iso < limits.min_iso || uint64_t{iso} > limits.max_total_iso) {
            __android_log_print(
                ANDROID_LOG_ERROR, tag,
                "gain reject eye=%zu frame=%d qxr_sensitivity=%u range=%u..%llu "
                "manual_iso_max=%u boost_max=%u",
                eye, pair.number, iso, limits.min_iso,
                static_cast<unsigned long long>(limits.max_total_iso),
                limits.max_iso, limits.max_post_raw_sensitivity_boost);
            return -ERANGE;
        }
        // QXR's acquired-frame sensitivity is the native AE sensitivity in
        // ISO units with unity gain at 100. Unlike Camera2's manual request
        // range, it already includes the sensor's post-raw digital boost.
        value.gain = static_cast<double>(iso) / kVrx1154UnityGainIso;
        if (!std::isfinite(value.gain) || value.gain <= 0) return -ERANGE;
        value.exposure_seconds = pair.exposures[eye].duration_ns * 1e-9;
        value.rolling_shutter_readout_seconds = frame.timing[eye].readout_ns * 1e-9;
        value.capture_tracking_ns = frame.timing[eye].first_row_start_ns;
        value.capture_processing_ns = value.capture_tracking_ns;
        value.arrival_processing_ns = pair.clocks.read_end_monotonic_ns;
    }
    MetaStereoFramePool::ColorLease lease{};
    std::array<const void*, 2> destinations{};
    const int acquired = pool_->AcquireColor(destinations, lease);
    if (acquired) {
        __android_log_print(
            ANDROID_LOG_ERROR, tag,
            "acquire failed result=%d frame=%d", acquired, pair.number);
        return acquired;
    }
    int copied = 0;
    uint64_t worst_copy_us = 0;
    for (size_t eye = 0; eye < destinations.size(); ++eye) {
        uint64_t eye_us = 0;
        // Live VRX 1154 RGB on the Quest/MR consumer boundary exchanged the
        // Cb and Cr components (blue <-> orange). The synthetic hardware
        // probe confirms the GPU YUV target preserves an identity transfer,
        // so compensate the boundary order once here without RGB conversion.
        copied = gpu_.Copy(frame.pair.buffers[eye], destinations[eye], eye_us);
        if (eye_us > worst_copy_us) worst_copy_us = eye_us;
        if (copied) {
            __android_log_print(
                ANDROID_LOG_ERROR, tag,
                "gpu copy failed eye=%zu result=%d frame=%d", eye, copied,
                pair.number);
            break;
        }
    }
    copied = pool_->FinishColor(lease, copied);
    output.copy_us = worst_copy_us;
    const bool log_copy =
        copy_diagnostics_ < 4 || (copy_diagnostics_ + 1) % 15 == 0 || copied;
    if (log_copy) {
        __android_log_print(
            ANDROID_LOG_INFO, tag,
            "copy timing sample=%u frame=%d result=%d copy_us=%llu "
            "mode=gpu-yuv extent=%ux%u",
            copy_diagnostics_ + 1, pair.number, copied,
            static_cast<unsigned long long>(output.copy_us),
            planes[0].width, planes[0].height);
        ++copy_diagnostics_;
    }
    if (copied) {
        __android_log_print(
            ANDROID_LOG_ERROR, tag,
            "copy failed result=%d frame=%d src=%ux%u",
            copied, pair.number, planes[0].width, planes[0].height);
        return copied;
    }
    packet.frames[0].buffer_id = packet.frames[1].buffer_id = lease.id;
    output.lease = lease;
    output.width = planes[0].width;
    output.height = planes[0].height;
    output.y_stride = planes[0].y_stride;
    output.c_stride = planes[0].c_stride;
    output.c_step = planes[0].c_step;
    output.allocation = planes[0].allocation;
    return 0;
}

int MetaColorBridge::PublishPrepared(Pending& pending, MetaCameraQueue& queue,
                                     uint64_t& id) {
    if (!pending.prepared || !pending.lease.generation) return -EINVAL;
    auto& packet = pending.packet;
    const auto lease = pending.lease;
    MetaCameraQueue::Publication result{};
    try {
        result = queue.Publish(packet, [pool = pool_, lease] { return pool->ReturnColor(lease); }, pool_);
    } catch (const std::bad_alloc&) {
        pool_->ReturnColor(lease);
        return -ENOMEM;
    } catch (...) {
        pool_->ReturnColor(lease);
        return -EIO;
    }
    if (result.status || !result.committed) {
        __android_log_print(
            ANDROID_LOG_ERROR, tag,
            "queue reject frame=%d packet=%llu status=%d committed=%d "
            "fault=%d outstanding=%zu lease=%u/%llu",
            pending.frame_number,
            static_cast<unsigned long long>(packet.packet_id),
            result.status, int(result.committed), queue.Fault(),
            queue.Outstanding(), lease.id,
            static_cast<unsigned long long>(lease.generation));
    }
    // A failed notification after commit still leaves the consumer owning both images.
    if (result.committed) {
        id = packet.packet_id;
    } else {
        const int released = pool_->ReturnColor(lease);
        if (released) return released;
    }
    if (diagnostic_samples_ < 4) {
        __android_log_print(
            ANDROID_LOG_INFO, tag,
            "publish sample=%u frame=%d packet=%llu committed=%d status=%d "
            "eye0=%0.9fs/%d/%0.6fx eye1=%0.9fs/%d/%0.6fx "
            "planes=%ux%u stride=%u/%u step=%u alloc=%llu copy_us=%llu "
            "outstanding=%zu",
            diagnostic_samples_ + 1, pending.frame_number,
            static_cast<unsigned long long>(packet.packet_id),
            int(result.committed), result.status,
            packet.frames[0].exposure_seconds, pending.qxr_sensitivity[0],
            packet.frames[0].gain,
            packet.frames[1].exposure_seconds, pending.qxr_sensitivity[1],
            packet.frames[1].gain,
            pending.width, pending.height, pending.y_stride,
            pending.c_stride, pending.c_step,
            static_cast<unsigned long long>(pending.allocation),
            static_cast<unsigned long long>(pending.copy_us),
            queue.Outstanding());
        ++diagnostic_samples_;
    }
    return result.status;
}
} // namespace vrx
