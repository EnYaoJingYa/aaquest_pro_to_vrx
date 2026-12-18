#pragma once

#include "vrx_meta_camera_backend.h"
#include "vrx_meta_camera_frame.h"
#include "vrx_meta_camera_stream.h"

namespace vrx {
struct MetaCameraPairConfig {
    std::string native_stream;
    std::array<uint32_t, 2> logical_ids;
    std::array<uint32_t, 2> hardware_ids;
    std::array<uint32_t, 2> camera_types;
    uint32_t width;
    uint32_t height;
    uint16_t format;
    uint32_t buffer_count;
    // Mandatory source sequence + clock conversion. There is no identity or
    // synthetic fallback. Physical camera binding/calibration remain the host's
    // responsibility before a production factory may publish these objects.
    std::function<int(const MetaStereoLease&, MetaCameraFrameStamp&)> map_frame;
    QvrCameraConnection connection{};
};

// Two original-ABI camera objects share one actual Lenovo stereo source.
// Keep this owner in MakeMetaCameraManager's owners list. Close joins capture
// before manager-held cameras are released. Camera refs may outlive Close, but
// cannot start capture again. Owner destruction/control must not occur from
// its own callback; frame returns are explicitly allowed in callbacks.
class MetaCameraPair final : public MetaCameraOwner {
public:
    static int Create(MetaCameraPairConfig config, std::shared_ptr<MetaCameraPair>& output);
    ~MetaCameraPair() override;
    std::vector<MetaCameraBinding> Bindings() const;
    std::vector<MetaImageBufferDescriptor> SharedBuffers(uint32_t eye) const;
    int Close() override;
    int LastError() const;
private:
    MetaCameraPair();
    struct Implementation;
    std::unique_ptr<Implementation> impl_;
};
} // namespace vrx
