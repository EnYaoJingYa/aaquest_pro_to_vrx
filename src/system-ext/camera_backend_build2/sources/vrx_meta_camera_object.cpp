#include "vrx_meta_camera_object.h"

#include <cerrno>
#include <limits>
#include <mutex>
#include <new>
#include <unordered_map>

namespace vrx {
namespace {
struct CameraState;
struct CameraObject {
    MetaCameraCallbackPrefix prefix;
    std::vector<std::reference_wrapper<::CameraHal::CameraBase>> peers;
    uint64_t buffer_count = 0;
    std::mutex heartbeat_mutex;
    std::shared_ptr<CameraState> state;
    uint32_t eye = 0;
};
static_assert(offsetof(CameraObject, prefix) == 0);
static_assert(offsetof(CameraObject, peers) == 0x60);
static_assert(offsetof(CameraObject, buffer_count) == 0x78);
static_assert(offsetof(CameraObject, heartbeat_mutex) == 0x80);
static_assert(offsetof(CameraObject, state) == 0xa8);
using BufferList = std::vector<MetaImageBufferRef>;
using StreamList = std::unordered_map<uint32_t, BufferList>;
static_assert(sizeof(BufferList) == 24 && sizeof(StreamList) == 40);
thread_local CameraState* delivering_state = nullptr;

struct CameraState {
    MetaCameraPairConfig config;
    std::unique_ptr<MetaStereoCapture> capture;
    std::unique_ptr<OriginalMetaFrameDispatcher> dispatcher;
    std::array<std::weak_ptr<CameraObject>, 2> objects;
    std::vector<std::array<uint64_t, 2>> pending;
    std::mutex control;
    std::mutex dispatch_gate;
    std::mutex leases;
    std::atomic<uint8_t> active{0};
    std::array<std::atomic<uint32_t>, 2> starts{};
    uint8_t enabled = 0;
    bool closed = false;
    std::atomic<int> error{0};
    std::atomic<int> stream_fault{0};

    int LastError() const {
        const int fatal = stream_fault.load(std::memory_order_acquire);
        const int native = capture->LastError();
        return fatal ? fatal : native ? native : error.load(std::memory_order_acquire);
    }
    bool Enable(uint32_t eye) {
        if (delivering_state == this) { error = -EDEADLK; return false; }
        std::lock_guard lock(control);
        if (closed) { error = -ESHUTDOWN; return false; }
        if (enabled & (1u << eye)) return !stream_fault && !capture->LastError();
        if (!enabled) {
            error = 0;
            stream_fault = 0;
            const int result = capture->Start(config.native_stream, Deliver, this);
            if (result != 0) { error = result; return false; }
        } else if (!capture->Running() && (stream_fault || capture->LastError() || active.load())) {
            error = capture->LastError() ? capture->LastError() : -EPIPE;
            return false;
        }
        enabled |= uint8_t{1} << eye;
        return true;
    }
    bool Start(uint32_t eye) {
        if (delivering_state == this) { error = -EDEADLK; return false; }
        std::lock_guard lock(control);
        if (closed || !(enabled & (1u << eye)) || stream_fault || capture->LastError()) return false;
        std::lock_guard gate(dispatch_gate);
        const auto object = objects[eye].lock();
        if (!object || !object->prefix.callback) { error = -ENOTCONN; return false; }
        if (starts[eye] == std::numeric_limits<uint32_t>::max()) { error = -EOVERFLOW; return false; }
        if (!capture->Running()) {
            int result = capture->Stop();
            if (result == 0) result = capture->Start(config.native_stream, Deliver, this);
            if (result != 0) { error = result; return false; }
        }
        starts[eye].fetch_add(1, std::memory_order_release);
        active.fetch_or(uint8_t{1} << eye, std::memory_order_release);
        error = 0;
        return true;
    }
    bool Stop(uint32_t eye, bool force) {
        if (delivering_state == this) { error = -EDEADLK; return false; }
        std::lock_guard lock(control);
        {
            std::lock_guard gate(dispatch_gate);
            const uint32_t count = starts[eye].load(std::memory_order_acquire);
            if (!count && !force) return false;
            starts[eye].store(force ? 0 : count - 1, std::memory_order_release);
            if (starts[eye]) return true;
            active.fetch_and(~(uint8_t{1} << eye), std::memory_order_release);
        }
        if (active.load(std::memory_order_acquire)) return true;
        const int result = capture->Stop();
        if (result != 0) { error = result; stream_fault = result; }
        return result == 0;
    }
    bool Disable(uint32_t eye) {
        if (delivering_state == this) { error = -EDEADLK; return false; }
        std::lock_guard lock(control);
        {
            std::lock_guard gate(dispatch_gate);
            starts[eye].store(0, std::memory_order_release);
            active.fetch_and(~(uint8_t{1} << eye), std::memory_order_release);
        }
        enabled &= ~(uint8_t{1} << eye);
        if (enabled) return true;
        const int result = capture->Stop();
        if (result != 0) { error = result; stream_fault = result; }
        return result == 0;
    }
    int Return(uint32_t eye, uint32_t id, uint32_t stream) {
        std::lock_guard lock(leases);
        if (id >= pending.size() || stream != 0) return -EINVAL;
        const uint64_t generation = pending[id][eye];
        if (!generation) return -EALREADY;
        const int result = capture->ReturnEye(id, generation, eye);
        if (result == 0) pending[id][eye] = 0;
        return result;
    }
    int Close() {
        if (delivering_state == this) return -EDEADLK;
        std::lock_guard lock(control);
        if (closed) return 0;
        closed = true;
        {
            std::lock_guard gate(dispatch_gate);
            active.store(0, std::memory_order_release);
            starts[0].store(0, std::memory_order_release);
            starts[1].store(0, std::memory_order_release);
        }
        enabled = 0;
        const int result = capture->Stop();
        if (result != 0) { error = result; stream_fault = result; }
        // Original StartCamera stores non-owning peer references. Remove them
        // before the manager releases its objects; an external camera ref may
        // subsequently call the original StopCamera/heartbeat wrapper.
        for (const auto& weak : objects) {
            if (auto object = weak.lock()) {
                std::lock_guard heartbeat(object->heartbeat_mutex);
                object->peers.clear();
                object->prefix.started.store(0, std::memory_order_release);
            }
        }
        return result;
    }
    static void Deliver(void* context, const MetaStereoLease& lease) noexcept {
        auto& state = *static_cast<CameraState*>(context);
        std::lock_guard gate(state.dispatch_gate);
        delivering_state = &state;
        state.OnFrame(lease);
        delivering_state = nullptr;
    }
    void OnFrame(const MetaStereoLease& lease) noexcept {
        if (lease.buffer_id >= pending.size()) { Fail(-EPROTO); return; }
        {
            std::lock_guard lock(leases);
            if (pending[lease.buffer_id][0] || pending[lease.buffer_id][1]) { Fail(-EPIPE); return; }
            pending[lease.buffer_id] = {lease.generation, lease.generation};
        }
        std::array<std::shared_ptr<CameraObject>, 2> cameras{objects[0].lock(), objects[1].lock()};
        const uint8_t wanted = active.load(std::memory_order_acquire);
        if (!wanted) {
            Return(0, lease.buffer_id, 0);
            Return(1, lease.buffer_id, 0);
            return;
        }
        MetaCameraFrameStamp stamp{};
        int result = 0;
        std::array<MetaCameraFrame, 2> frames{};
        try {
            result = config.map_frame(lease, stamp);
            for (uint32_t eye = 0; result == 0 && eye != 2; ++eye) {
                if (!(wanted & (1u << eye))) continue;
                if (!cameras[eye] || !cameras[eye]->prefix.callback) { result = -ENOTCONN; break; }
                result = EncodeMetaMonoFrame(lease.buffer_id, config.logical_ids[eye],
                    stamp.frame_sequence, stamp.timestamp_ns, frames[eye]);
            }
        } catch (...) { result = -EIO; }
        if (result != 0) {
            Return(0, lease.buffer_id, 0);
            Return(1, lease.buffer_id, 0);
            Fail(result);
            return;
        }
        uint8_t entered = 0;
        for (uint32_t eye = 0; eye != 2; ++eye) {
            const uint8_t mask = uint8_t{1} << eye;
            // Re-read for Stop called by the preceding eye's callback.
            if (!(active.load(std::memory_order_acquire) & mask)) { Return(eye, lease.buffer_id, 0); continue; }
            MetaCameraFrameFeedback feedback{};
            entered |= mask;
            cameras[eye]->prefix.requested.fetch_add(1, std::memory_order_relaxed);
            try { result = dispatcher->Dispatch(cameras[eye]->prefix, frames[eye], feedback); }
            catch (...) { result = -EIO; }
            if (result != 0) {
                for (uint32_t other = 0; other != 2; ++other)
                    if (!(entered & (1u << other))) Return(other, lease.buffer_id, 0);
                Fail(result);
                return;
            }
        }
    }
    void Fail(int result) noexcept {
        error.store(result, std::memory_order_release);
        stream_fault.store(result, std::memory_order_release);
        active.store(0, std::memory_order_release);
        capture->Stop(); // Worker call requests termination, never self-joins.
    }
};

// These default bodies intentionally match the original Mono vtable's exact
// no-op/constant/empty-container behavior. Their unverified method names are
// not invented, and their presence is NOT a hardware feature support claim.
void OriginalNoop() {}
uint32_t OriginalTrue() { return 1; }
BufferList OriginalEmptyBuffers(CameraObject*) { return {}; }
StreamList OriginalEmptyStreams(CameraObject*) { return {}; }
void Destruct(CameraObject* object) { object->~CameraObject(); }
void Delete(CameraObject* object) { delete object; }
bool Enable(CameraObject* object) { return object->state->Enable(object->eye); }
bool Disable(CameraObject* object) { return object->state->Disable(object->eye); }
void Destroy(CameraObject* object) { object->state->Disable(object->eye); }
uint32_t HardwareId(CameraObject* object) { return object->state->config.hardware_ids[object->eye]; }
uint32_t CameraType(CameraObject* object) { return object->state->config.camera_types[object->eye]; }
BufferList Buffers(CameraObject* object, uint32_t stream) {
    return stream == 0 ? object->state->capture->Buffers(object->eye) : BufferList{};
}
StreamList Streams(CameraObject* object) { return {{0, object->state->capture->Buffers(object->eye)}}; }
bool Running(CameraObject* object) {
    return (object->state->active.load(std::memory_order_acquire) & (1u << object->eye)) &&
        object->state->capture->Running() && !object->state->stream_fault &&
        object->state->capture->LastError() == 0;
}
bool ReturnFrame(CameraObject* object, uint32_t id, uint32_t stream) {
    return object->state->Return(object->eye, id, stream) == 0;
}
bool Start(CameraObject* object) { return object->state->Start(object->eye); }
bool Stop(CameraObject* object, bool force) { return object->state->Stop(object->eye, force); }

struct CameraVtable {
    intptr_t offset_to_top = 0;
    const void* type_info = nullptr;
    std::array<uintptr_t, 21> methods;
};
const CameraVtable table{0, nullptr, {
    reinterpret_cast<uintptr_t>(&Destruct), reinterpret_cast<uintptr_t>(&Delete),
    reinterpret_cast<uintptr_t>(&OriginalNoop), reinterpret_cast<uintptr_t>(&OriginalNoop),
    reinterpret_cast<uintptr_t>(&OriginalTrue), reinterpret_cast<uintptr_t>(&Enable),
    reinterpret_cast<uintptr_t>(&Disable), reinterpret_cast<uintptr_t>(&OriginalTrue),
    reinterpret_cast<uintptr_t>(&OriginalTrue), reinterpret_cast<uintptr_t>(&Destroy),
    reinterpret_cast<uintptr_t>(&HardwareId), reinterpret_cast<uintptr_t>(&CameraType),
    reinterpret_cast<uintptr_t>(&Buffers), reinterpret_cast<uintptr_t>(&OriginalEmptyBuffers),
    reinterpret_cast<uintptr_t>(&Streams), reinterpret_cast<uintptr_t>(&OriginalEmptyStreams),
    reinterpret_cast<uintptr_t>(&OriginalEmptyBuffers), reinterpret_cast<uintptr_t>(&Running),
    reinterpret_cast<uintptr_t>(&ReturnFrame), reinterpret_cast<uintptr_t>(&Start),
    reinterpret_cast<uintptr_t>(&Stop)}};
} // namespace

struct MetaCameraPair::Implementation {
    std::shared_ptr<CameraState> state;
    std::array<std::shared_ptr<CameraObject>, 2> cameras;
};
MetaCameraPair::MetaCameraPair() : impl_(std::make_unique<Implementation>()) {}
MetaCameraPair::~MetaCameraPair() { Close(); }

std::vector<MetaImageBufferDescriptor> MetaCameraPair::SharedBuffers(uint32_t eye) const {
    return impl_->state ? impl_->state->capture->SharedBuffers(eye)
                        : std::vector<MetaImageBufferDescriptor>{};
}

int MetaCameraPair::Create(MetaCameraPairConfig config, std::shared_ptr<MetaCameraPair>& output) {
    if (!config.map_frame || config.native_stream.empty() || config.logical_ids[0] == config.logical_ids[1] ||
        config.logical_ids[0] > 12 || config.logical_ids[1] > 12 ||
        config.camera_types[0] >= 20 || config.camera_types[1] >= 20 ||
        config.hardware_ids[0] == std::numeric_limits<uint32_t>::max() ||
        config.hardware_ids[1] == std::numeric_limits<uint32_t>::max()) return -EINVAL;
    try {
        auto owner = std::shared_ptr<MetaCameraPair>(new MetaCameraPair);
        auto state = std::make_shared<CameraState>();
        std::unique_ptr<MetaStereoFramePool> pool;
        int result = MetaStereoFramePool::Create(config.width, config.height, config.format, config.buffer_count, pool);
        if (result != 0) return result;
        result = OriginalMetaFrameDispatcher::Load(state->dispatcher);
        if (result != 0) return result;
        state->capture = std::make_unique<MetaStereoCapture>(std::move(pool), config.connection);
        state->pending.resize(config.buffer_count);
        state->config = std::move(config);
        owner->impl_->state = state;
        for (uint32_t eye = 0; eye != 2; ++eye) {
            auto camera = std::make_shared<CameraObject>();
            camera->prefix.virtual_table = table.methods.data();
            camera->prefix.logical_camera_id = state->config.logical_ids[eye];
            camera->buffer_count = state->config.buffer_count;
            camera->state = state;
            camera->eye = eye;
            state->objects[eye] = camera;
            owner->impl_->cameras[eye] = std::move(camera);
        }
        output = std::move(owner);
        return 0;
    } catch (const std::bad_alloc&) { return -ENOMEM; }
}

std::vector<MetaCameraBinding> MetaCameraPair::Bindings() const {
    std::vector<MetaCameraBinding> result;
    for (const auto& object : impl_->cameras) {
        result.push_back({object->prefix.logical_camera_id,
            MetaCameraRef(object, reinterpret_cast<::CameraHal::CameraBase*>(object.get()))});
    }
    return result;
}
int MetaCameraPair::Close() { return impl_ && impl_->state ? impl_->state->Close() : 0; }
int MetaCameraPair::LastError() const { return impl_ && impl_->state ? impl_->state->LastError() : -ENODEV; }
} // namespace vrx
