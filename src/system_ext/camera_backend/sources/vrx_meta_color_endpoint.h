#pragma once

#include "vrx_meta_camera_endpoint.h"
#include "vrx_meta_color_bridge.h"

namespace vrx {

struct MetaColorEndpointConfig {
    MetaColorBinding binding;
    QvrCameraConnection connection;
    uint64_t tolerance_ns = 0;
    uint32_t buffer_count = 0;
    uint32_t orientation = 0;
};

// Owns one real QXR RGB pair, its Meta image pool, FMQ transport and consumer
// return acknowledgments. Creation allocates the real output buffers but does
// not start the camera.
int CreateMetaColorEndpoint(const MetaColorEndpointConfig& config,
                            ::android::sp<meta::ICameraStream>& output);

}  // namespace vrx
