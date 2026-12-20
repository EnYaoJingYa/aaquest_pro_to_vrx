#pragma once

#include <array>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <functional>
#include <mutex>
#include <thread>

#include "vrx_controller_pose_input.h"

namespace vrx {

struct ControllerGatewayCallbacks {
    std::function<void(const ControllerGatewayPose&)> pose;
    std::function<void(unsigned hand)> invalid;
    std::function<void(const ControllerGatewayEvent&)> event;
    std::function<void(unsigned hand)> reset_input;
    std::function<void(bool connected)> connection;
};

class ControllerGatewayTransport {
public:
    explicit ControllerGatewayTransport(ControllerGatewayCallbacks callbacks);
    ~ControllerGatewayTransport();

    ControllerGatewayTransport(const ControllerGatewayTransport&) = delete;
    ControllerGatewayTransport& operator=(const ControllerGatewayTransport&) = delete;

    int Start();
    void Stop();
    bool Connected() const;

    // duration_ns and frequency_hz are passed to the OEM controller.
    // A zero frequency asks the gateway to use the OEM-recommended value.
    int Haptic(unsigned hand, int64_t duration_ns, float frequency_hz, float amplitude,
               std::chrono::milliseconds timeout = std::chrono::milliseconds(100));

private:
    void Run();
    void ReplaceClient(int socket);
    void DropClient(int socket);
    void Process(const std::array<uint8_t, 184>& frame);
    int WriteLocked(const uint8_t* data, size_t bytes);

    ControllerGatewayCallbacks callbacks_;
    std::atomic<bool> running_{false};
    std::atomic<bool> connected_{false};
    int server_ = -1;
    int client_ = -1;
    std::thread thread_;
    mutable std::mutex io_;
    std::mutex haptic_;
    std::condition_variable haptic_changed_;
    uint32_t request_ = 0;
    bool ack_valid_ = false;
    bool ack_success_ = false;
};

} // namespace vrx
