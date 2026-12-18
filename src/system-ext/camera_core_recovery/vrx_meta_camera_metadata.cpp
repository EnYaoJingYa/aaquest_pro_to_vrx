#include "vrx_meta_camera_metadata.h"

#include <cutils/native_handle.h>
#include <cerrno>
#include <fcntl.h>
#include <limits>
#include <new>
#include <set>

namespace vrx {
namespace {
namespace meta = ::vendor::oculus::hardware::sensors::V1_0;

int Clone(const native_handle* source, meta::hidl_handle& output) {
    if (!source || source->version != sizeof(native_handle_t) ||
        source->numFds <= 0 || source->numInts < 0 ||
        source->numFds > 1024 || source->numInts > 4096) return -EINVAL;
    errno = 0;
    auto* copy = native_handle_clone(source);
    if (!copy) return errno ? -errno : -ENOMEM;
    // Android's native_handle_clone may use dup(), which clears FD_CLOEXEC.
    // The service response owns these FDs; do not leak them to an exec child.
    for (int index = 0; index != copy->numFds; ++index) {
        const int flags = fcntl(copy->data[index], F_GETFD);
        if (flags < 0 || fcntl(copy->data[index], F_SETFD, flags | FD_CLOEXEC) < 0) {
            const int error = errno ? -errno : -EIO;
            native_handle_close(copy);
            native_handle_delete(copy);
            return error;
        }
    }
    output.setTo(copy, true);
    return 0;
}
} // namespace

int MakeMetaCameraStreamMetadata(std::span<const MetaCameraMetadataGroup> groups,
                                meta::CameraStreamMetadata& output) {
    if (groups.empty() || groups.size() > std::numeric_limits<uint32_t>::max()) return -EINVAL;
    try {
        std::set<std::pair<uint32_t, uint32_t>> keys;
        for (const auto& group : groups) {
            if (group.images.empty() || group.images.size() > std::numeric_limits<uint32_t>::max() ||
                group.statistics.size() > std::numeric_limits<uint32_t>::max() ||
                !keys.emplace(group.camera_id, group.stream_type).second) return -EINVAL;
        }
        meta::CameraStreamMetadata candidate;
        const auto count = static_cast<size_t>(groups.size());
        candidate.cameras.resize(count);
        for (size_t index = 0; index != count; ++index) {
            const auto& source = groups[index];
            auto& camera = candidate.cameras[index];
            camera.camera_id = source.camera_id;
            camera.stream_type = source.stream_type;
            camera.image_buffers.resize(source.images.size());
            camera.metadata_buffers.resize(source.statistics.size());
            for (size_t image = 0; image != source.images.size(); ++image) {
                const auto& descriptor = source.images[image];
                if (!descriptor.owner) return -EINVAL;
                int result = Clone(descriptor.metadata, camera.image_buffers[image].metadata);
                if (result == 0) result = Clone(descriptor.graphics, camera.image_buffers[image].graphics);
                if (result != 0) return result;
            }
            for (size_t stat = 0; stat != source.statistics.size(); ++stat) {
                const int result = Clone(source.statistics[stat], camera.metadata_buffers[stat].metadata);
                if (result != 0) return result;
            }
        }
        output = std::move(candidate);
        return 0;
    } catch (const std::bad_alloc&) { return -ENOMEM; }
}
} // namespace vrx
