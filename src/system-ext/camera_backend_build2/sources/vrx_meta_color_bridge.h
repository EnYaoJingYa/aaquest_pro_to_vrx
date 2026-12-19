#pragma once

#include "vrx_meta_camera_metadata.h"
#include "vrx_meta_camera_queue.h"
#include "vrx_meta_camera_stream.h"
#include "vrx_gpu_yuv_copy.h"
#include "vrx_qxr_color.h"
#include "vrx_native_camera_limits.h"

namespace vrx {

// Supplied by a stereo-capable consumer binding, never inferred from
// Seacliff's single camera 4 or from the OV7251 monochrome tuning.
struct MetaColorBinding {
    std::array<uint32_t, 2> camera_ids;
    uint32_t stream_type;
    uint32_t frame_type;
    uint8_t mode_index;
    uint8_t slot_index;
    uint32_t frame_tag;
    uint32_t output_rate_hz;
};

// Serialized by one endpoint. The endpoint owns the FMQ, its return worker,
// and its packet sequence across Stop/Start. No camera acquisition in Create.
class MetaColorBridge {
public:
    static int Create(const MetaColorBinding& binding, uint32_t buffer_count,
                      std::unique_ptr<MetaColorBridge>& output);
    int Metadata(meta::CameraStreamMetadata& output) const;
    int ImageLayouts(std::array<MetaCameraImageLayout, 2>& output) const;
    int BeginThread() { return gpu_.Begin(true); }
    void EndThread() { gpu_.End(); }
    int ReadAndPublish(VrxColorSource& source, MetaCameraQueue& queue, uint64_t& packet_id);
    size_t Outstanding() const { return pool_->Outstanding(); }

private:
    MetaColorBridge() = default;
    struct Pending {
        MetaQueuedFrameSet packet{};
        MetaStereoFramePool::ColorLease lease{};
        uint32_t width = 0;
        uint32_t height = 0;
        uint32_t y_stride = 0;
        uint32_t c_stride = 0;
        uint32_t c_step = 0;
        uint64_t allocation = 0;
        uint64_t copy_us = 0;
        int32_t frame_number = -1;
        std::array<int32_t, 2> qxr_sensitivity{};
        bool prepared = false;
    };
    // Prepare runs while the native QXR frame is acquired. It must not wake
    // the Meta consumer: QvrCamera releases the native frame after this
    // callback returns, and publication is valid only after that succeeds.
    int Prepare(const VrxColorFrame& frame, uint64_t packet_id, Pending& output);
    int PublishPrepared(Pending& pending, MetaCameraQueue& queue,
                        uint64_t& packet_id);
    MetaColorBinding binding_{};
    std::shared_ptr<MetaStereoFramePool> pool_;
    VrxGpuYuvCopier gpu_;
    NativeCameraLimits limits_[2]{};
    uint32_t diagnostic_samples_ = 0;
    uint32_t copy_diagnostics_ = 0;
};
} // namespace vrx
