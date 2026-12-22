#pragma once
#include "vrx_qvr.h"

namespace vrx::qvr {

inline constexpr char kDefaultLibrary[] = "libqvrcamera_client.qti.so";
inline constexpr uint32_t kMaximumCameras = 32;

struct CameraList {
    uint32_t count = 0;
    char names[kMaximumCameras][65]{};
};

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
    int Release(int32_t number);
    int Stop();
    bool Connected() const { return device_ != nullptr; }

private:
    int CaptureStatus();

    void* library_ = nullptr;
    const ClientOps* client_ops_ = nullptr;
    const DeviceOps* device_ops_ = nullptr;
    void* client_ = nullptr;
    void* device_ = nullptr;
    int32_t last_frame_ = -1;
};
}  // namespace vrx::qvr
