#pragma once
#include <stddef.h>
#include <stdint.h>

namespace vrx::qvr {

// Pinned S1154 libqvrcamera_client.qti.so interfaces.
constexpr uint32_t kClientApiVersion = 8;
constexpr uint32_t kDeviceApiVersion = 9;
constexpr int32_t kNonblockingFrame = 1;
constexpr int32_t kAcceptNewerFrame = 1;
constexpr uint32_t kTrackingFrameBytes = 0x208;
constexpr uint32_t kTrackingRingCountLimit = 16;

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

// The pinned vendor GetFrame writes the primary camera ISO at frame+0x34,
// which is format_metadata+8 in NativeFrame.
inline int32_t decode_primary_iso(const NativeFrame& frame) {
    int32_t iso = 0;
    __builtin_memcpy(&iso, frame.format_metadata + 8, sizeof(iso));
    return iso;
}

// QVR's default metadata ring descriptor. Ring records are 0x208 bytes and
// carry both camera children for the composite stereo frame.
struct RingDescriptor {
    int32_t fd;
    uint32_t size;
    uint32_t index_offset;
    uint32_t entries_offset;
    uint32_t stride;
    uint32_t count;
    uint32_t frame_type;
    uint32_t reserved;
};
static_assert(sizeof(RingDescriptor) == 0x20);
static_assert(offsetof(RingDescriptor, entries_offset) == 0x0c);
static_assert(offsetof(RingDescriptor, stride) == 0x10);

struct TrackingChildFrame {
    int32_t slot;
    int32_t number;
    uint64_t timestamp;
    uint8_t pending;
    uint64_t exposure_ns;
    int32_t iso;
    int32_t peer;
    int64_t sensor_skew_ns;
    int64_t output_skew_ns;
    bool operator==(const TrackingChildFrame&) const = default;
};

// Decoded view of one acquired QVR stereo frame. Pixel memory remains owned
// by the native frame until Release(number) succeeds.
struct FrameDetails {
    int32_t number = -1;
    uint64_t timestamp_ns = 0;
    uint32_t width = 0;
    uint32_t height = 0;
    uint32_t byte_count = 0;
    const uint8_t* pixels = nullptr;
    uint32_t exposure_duration_ns = 0;
    int32_t primary_iso = 0;
    uint64_t secondary_timestamp_ns = 0;
    uint32_t secondary_exposure_ns = 0;
    int32_t secondary_iso = 0;
    int64_t primary_sensor_skew_ns = 0;
    int64_t primary_output_skew_ns = 0;
    int64_t secondary_sensor_skew_ns = 0;
    int64_t secondary_output_skew_ns = 0;
    uint64_t monotonic_before_ns = 0;
    uint64_t monotonic_after_ns = 0;
    uint64_t boottime_after_ns = 0;
    uint64_t monotonic_after_boottime_ns = 0;
};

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
using SetExposureGain = int (*)(void*, uint64_t, int32_t);
using GetFrame = int (*)(void*, int32_t*, int32_t, int32_t, NativeFrame*);
using ReleaseFrame = int (*)(void*, int32_t);
using GetProperties = int (*)(void*, void*);
using GetFrameParameter = int (*)(void*, uint32_t*, uint32_t, uint8_t, void*);
using GetFrameEx = int (*)(void*, const void*, void*);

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
    SetExposureGain set_exposure_gain;
    GetFrame get_frame;
    ReleaseFrame release_frame;
    uintptr_t reserved_extension[5];
    GetProperties get_properties;
    uintptr_t reserved_after_properties[3];
    GetFrameParameter get_frame_parameter;
    uintptr_t reserved_tail[2];
    GetFrameEx get_frame_ex;
};
static_assert(offsetof(DeviceOps, get_parameter) == 0x18);
static_assert(offsetof(DeviceOps, start) == 0x38);
static_assert(offsetof(DeviceOps, stop) == 0x40);
static_assert(offsetof(DeviceOps, current_frame) == 0x48);
static_assert(offsetof(DeviceOps, set_exposure_gain) == 0x50);
static_assert(offsetof(DeviceOps, get_frame) == 0x58);
static_assert(offsetof(DeviceOps, release_frame) == 0x60);
static_assert(offsetof(DeviceOps, get_properties) == 0x90);
static_assert(offsetof(DeviceOps, get_frame_parameter) == 0xb0);
static_assert(offsetof(DeviceOps, get_frame_ex) == 0xc8);
static_assert(sizeof(DeviceOps) == 0xd0);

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

inline bool supports_tracking_metadata(const DeviceOps* ops) {
    return valid_device_ops(ops) && ops->set_exposure_gain && ops->get_properties &&
           ops->get_frame_parameter && ops->get_frame_ex;
}
}  // namespace vrx::qvr
