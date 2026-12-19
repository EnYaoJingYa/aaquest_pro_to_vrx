#include "vrx_meta_camera_frame.h"
#include "vrx_meta_camera_stream.h"

#include <cerrno>
#include <dlfcn.h>
#include <limits>
#include <new>

namespace vrx {
int EncodeMetaMonoFrame(uint32_t buffer_id, uint32_t logical_camera_id,
                       uint64_t sequence, uint64_t meta_timestamp_ns,
                       MetaCameraFrame& output) noexcept {
    if (buffer_id == std::numeric_limits<uint32_t>::max() || logical_camera_id > 12 ||
        !meta_timestamp_ns) return -EINVAL;
    output = {buffer_id, 0, 0, logical_camera_id, sequence, -1, 0, meta_timestamp_ns, 0};
    return 0;
}

int OriginalMetaFrameDispatcher::Load(std::unique_ptr<OriginalMetaFrameDispatcher>& output) {
    try {
        auto candidate = std::unique_ptr<OriginalMetaFrameDispatcher>(new OriginalMetaFrameDispatcher);
        candidate->library_ = dlopen("libcamerahal.so", RTLD_NOW | RTLD_LOCAL);
        if (!candidate->library_) return -ENOENT;
        const auto function = dlsym(candidate->library_,
            "_ZN9CameraHal10CameraBase10onNewFrameERKNS0_11CameraFrameERNS0_15CameraFrameDataE");
        if (!function) return -EPROTONOSUPPORT;
        candidate->on_frame_ = reinterpret_cast<decltype(on_frame_)>(function);
        output = std::move(candidate);
        return 0;
    } catch (const std::bad_alloc&) {
        return -ENOMEM;
    }
}

OriginalMetaFrameDispatcher::~OriginalMetaFrameDispatcher() {
    if (library_) dlclose(library_);
}

int OriginalMetaFrameDispatcher::Dispatch(MetaCameraCallbackPrefix& camera,
        const MetaCameraFrame& frame, MetaCameraFrameFeedback& feedback) const {
    if (!on_frame_ || !camera.callback) return -ENOTCONN;
    if (camera.logical_camera_id != frame.logical_camera_id || frame.logical_camera_id > 12 ||
        frame.stream_type != 0 || frame.reserved8 || frame.field24 != -1 || frame.reserved28 || frame.reserved40 ||
        frame.buffer_id == std::numeric_limits<uint32_t>::max() || !frame.timestamp_ns) return -EINVAL;
    // Original 0x4480 reads +0x50, invokes its actual std::function target and
    // increments +0x1c. It never uses vtable/start/control fields in this call.
    // Owning/copying the function is left to normal platform libc++ objects.
    on_frame_(&camera, frame, feedback);
    return 0;
}

int DispatchMetaStereoFrames(const OriginalMetaFrameDispatcher& dispatcher,
        const MetaStereoLease& lease, const std::array<MetaCameraCallbackPrefix*, 2>& cameras,
        const MetaCameraFrameStamp& mapped_stamp, std::array<MetaCameraFrameFeedback, 2>& feedback,
        uint8_t& entered_eyes) {
    entered_eyes = 0;
    if (lease.native_frame < 0 || !lease.native_timestamp || !lease.generation || !lease.buffers[0] || !lease.buffers[1] ||
        lease.buffers[0] == lease.buffers[1] || !cameras[0] || !cameras[1] || cameras[0] == cameras[1] ||
        cameras[0]->logical_camera_id == cameras[1]->logical_camera_id) return -EINVAL;
    std::array<MetaCameraFrame, 2> frames;
    for (uint32_t eye = 0; eye != 2; ++eye) {
        if (!cameras[eye]->callback) return -ENOTCONN;
        const int encoded = EncodeMetaMonoFrame(lease.buffer_id, cameras[eye]->logical_camera_id,
            mapped_stamp.frame_sequence, mapped_stamp.timestamp_ns, frames[eye]);
        if (encoded != 0) return encoded;
    }
    // Validate both bindings before entering either callback. An original
    // consumer may recycle synchronously, so no pool/lifecycle lock is held.
    for (uint32_t eye = 0; eye != 2; ++eye) {
        entered_eyes |= uint8_t{1} << eye;
        try {
            const int dispatched = dispatcher.Dispatch(*cameras[eye], frames[eye], feedback[eye]);
            if (dispatched != 0) return dispatched;
        } catch (...) {
            return -EIO;
        }
    }
    return 0;
}
} // namespace vrx
