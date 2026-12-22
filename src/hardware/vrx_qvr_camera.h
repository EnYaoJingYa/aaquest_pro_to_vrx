#pragma once
#include "vrx_qvr.h"
#include <pthread.h>

namespace vrx::qvr {

inline constexpr char kDefaultLibrary[] = "libqvrcamera_client.qti.so";
inline constexpr uint32_t kMaximumCameras = 32;

struct CameraList {
    uint32_t count = 0;
    char names[kMaximumCameras][65]{};
};

using ConsumeDetailedFrame =
    int (*)(void* context, const NativeFrame& frame, const FrameDetails& details) noexcept;

// Serialized owner of one S1154 QVR camera client and at most one attached
// device. Frame pixels are borrowed until Release(number) succeeds.
class Camera final {
public:
    Camera() = default;
    ~Camera();
    Camera(const Camera&) = delete;
    Camera& operator=(const Camera&) = delete;

    int Connect(const char* library = kDefaultLibrary);
    int List(CameraList& output);
    int Start(const char* name);
    int WaitForStart(int timeout_ms = 2000);
    int Layout(char format[64], char arrangement[64]);
    // Returns -EAGAIN when no newer frame is available. On success the caller
    // must call Release(number) exactly once.
    int Acquire(NativeFrame& frame, int32_t& number);
    // Maps the QVR metadata rings used to recover both cameras' exposure,
    // timestamp and readout records. Call after WaitForStart and before
    // ReadDetailed.
    int OpenTrackingRings(const char* stream_name);
    // Acquires one frame, validates both hardware records and invokes consume
    // while the native pixel lease is still held. The frame is released before
    // this function returns, including when consume rejects the image.
    int ReadDetailed(ConsumeDetailedFrame consume, void* context);
    int SetExposureAndGain(uint64_t exposure_ns, int32_t sensitivity_iso);
    int Release(int32_t number);
    int Stop();
    bool Connected() const { return device_ != nullptr; }
    bool DetailedAvailable() const { return ring_count_ == 2; }

private:
    int CaptureStatus();
    int MapTrackingRings();
    void CloseTrackingRings();

    void* library_ = nullptr;
    const ClientOps* client_ops_ = nullptr;
    const DeviceOps* device_ops_ = nullptr;
    void* client_ = nullptr;
    void* device_ = nullptr;
    int32_t last_frame_ = -1;
    pthread_mutex_t io_mutex_ = PTHREAD_MUTEX_INITIALIZER;
    struct Ring {
        void* mapping = nullptr;
        uint32_t size = 0;
        uint32_t entries_offset = 0;
        uint32_t count = 0;
    };
    Ring rings_[2]{};
    uint32_t ring_count_ = 0;
    uint32_t ring_ids_[2]{};
};
}  // namespace vrx::qvr
