#pragma once
#include <stddef.h>
#include <stdint.h>

namespace vrx::qvr {

// Pinned S1154 libqvrcamera_client.qti.so interfaces. These structures are
// only the small vendor client ABI needed for read-only camera observation.
constexpr uint32_t kClientApiVersion = 8;
constexpr uint32_t kDeviceApiVersion = 9;
constexpr int32_t kNonblockingFrame = 1;
constexpr int32_t kAcceptNewerFrame = 1;

enum class CameraState : uint32_t {
    disconnected = 0, initializing = 1, ready = 2, starting = 3,
    started = 4, stopping = 5, error = 6,
};

struct NativeCameraProperties {
    uint32_t type;
    uint32_t padding;
    void* next;
    char name[64];
};
static_assert(sizeof(NativeCameraProperties) == 0x50);
static_assert(offsetof(NativeCameraProperties, name) == 0x10);

struct NativeFrame {
    int32_t number;
    uint32_t reserved_before_timestamp;
    uint64_t timestamp;
    uint8_t exposure_metadata[8];
    const uint8_t* pixels;
    uint32_t byte_count;
    uint32_t width;
    uint32_t height;
    uint8_t format_metadata[20];
};
static_assert(sizeof(NativeFrame) == 0x40);
static_assert(offsetof(NativeFrame, timestamp) == 0x08);
static_assert(offsetof(NativeFrame, exposure_metadata) == 0x10);
static_assert(offsetof(NativeFrame, pixels) == 0x18);
static_assert(offsetof(NativeFrame, width) == 0x24);
static_assert(offsetof(NativeFrame, format_metadata) == 0x2c);

struct Timing {
    uint64_t start_ns;
    uint64_t midpoint_ns;
    uint64_t end_ns;
    uint32_t duration_ns;
};

// S1154 writes the exposure duration as a native uint32 at frame+0x10;
// frame+0x08 is the start timestamp. The following four bytes are not
// a second duration or floating-point value.
inline int decode_timing(uint64_t timestamp, const uint8_t exposure[8], Timing* out) {
    if (!out || !timestamp) return -22;
    uint32_t duration = 0;
    __builtin_memcpy(&duration, exposure, sizeof(duration));
    if (!duration) return -61;  // -ENODATA
    if (timestamp > UINT64_MAX - duration) return -75;  // -EOVERFLOW
    out->start_ns = timestamp;
    out->midpoint_ns = timestamp + (duration >> 1);
    out->end_ns = timestamp + duration;
    out->duration_ns = duration;
    return 0;
}

using CreateClient = void* (*)();
using DestroyClient = void (*)(void*);
using AttachCamera = void* (*)(void*, const char*);
using EnumerateCameras = int (*)(void*, uint32_t, uint32_t*, NativeCameraProperties*);
using DetachCamera = void (*)(void*);
using CameraStateFn = int (*)(void*, uint32_t*);
using GetParameter = int (*)(void*, const char*, uint32_t*, char*);
using StartCamera = int (*)(void*);
using StopCamera = int (*)(void*);
using CurrentFrame = int (*)(void*, int32_t*);
using GetFrame = int (*)(void*, int32_t*, int32_t, int32_t, NativeFrame*);
using ReleaseFrame = int (*)(void*, int32_t);

struct ClientOps {
    CreateClient create;
    DestroyClient destroy;
    uintptr_t reserved_callback;
    AttachCamera attach;
    uintptr_t reserved[7];
    EnumerateCameras enumerate;
};
static_assert(sizeof(ClientOps) == 0x60);
static_assert(offsetof(ClientOps, attach) == 0x18);
static_assert(offsetof(ClientOps, enumerate) == 0x58);

struct DeviceOps {
    DetachCamera detach;
    CameraStateFn state;
    uintptr_t reserved_callback;
    GetParameter get_parameter;
    uintptr_t reserved_controls[3];
    StartCamera start;
    StopCamera stop;
    CurrentFrame current_frame;
    uintptr_t set_exposure_gain;
    GetFrame get_frame;
    ReleaseFrame release_frame;
    uintptr_t reserved_extension[5];
};
static_assert(offsetof(DeviceOps, get_parameter) == 0x18);
static_assert(offsetof(DeviceOps, start) == 0x38);
static_assert(offsetof(DeviceOps, stop) == 0x40);
static_assert(offsetof(DeviceOps, current_frame) == 0x48);
static_assert(offsetof(DeviceOps, get_frame) == 0x58);
static_assert(offsetof(DeviceOps, release_frame) == 0x60);

template <class Ops>
struct Interface {
    uint32_t version;
    const Ops* ops;
};
static_assert(offsetof(Interface<ClientOps>, ops) == 0x08);

inline bool valid_device_ops(const DeviceOps* ops) {
    return ops && ops->detach && ops->state && ops->get_parameter && ops->start &&
           ops->stop && ops->current_frame && ops->get_frame && ops->release_frame;
}
}  // namespace vrx::qvr
