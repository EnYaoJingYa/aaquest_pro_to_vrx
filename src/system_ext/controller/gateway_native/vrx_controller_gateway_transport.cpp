#include "vrx_controller_gateway_transport.h"

#include <android/log.h>
#include <cerrno>
#include <chrono>
#include <cstring>
#include <limits>
#include <poll.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

namespace vrx {
namespace {
constexpr char tag[] = "VrxControllerGateway";
constexpr char socket_name[] = "vrx.controller.pose";
constexpr size_t frame_bytes = 184;
constexpr size_t command_bytes = 32;

void Log(bool failure, const char* message, int detail = 0) {
    __android_log_print(failure ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO, tag, "%s detail=%d",
                        message, detail);
}

} // namespace

ControllerGatewayTransport::ControllerGatewayTransport(ControllerGatewayCallbacks callbacks)
    : callbacks_(std::move(callbacks)) {}

ControllerGatewayTransport::~ControllerGatewayTransport() { Stop(); }

int ControllerGatewayTransport::Start() {
    if (running_.exchange(true)) return -EALREADY;
    server_ = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (server_ < 0) {
        const int error = -errno;
        running_ = false;
        return error;
    }
    sockaddr_un address{};
    address.sun_family = AF_UNIX;
    address.sun_path[0] = 0;
    std::memcpy(address.sun_path + 1, socket_name, sizeof(socket_name) - 1);
    const socklen_t length = static_cast<socklen_t>(
        offsetof(sockaddr_un, sun_path) + 1 + sizeof(socket_name) - 1);
    if (bind(server_, reinterpret_cast<const sockaddr*>(&address), length) != 0
            || listen(server_, 1) != 0) {
        const int error = -errno;
        close(server_);
        server_ = -1;
        running_ = false;
        return error;
    }
    thread_ = std::thread([this] { Run(); });
    return 0;
}

void ControllerGatewayTransport::Stop() {
    if (!running_.exchange(false)) return;
    if (server_ >= 0) shutdown(server_, SHUT_RDWR);
    {
        std::lock_guard lock(io_);
        if (client_ >= 0) shutdown(client_, SHUT_RDWR);
    }
    haptic_changed_.notify_all();
    if (thread_.joinable()) thread_.join();
    {
        std::lock_guard lock(io_);
        if (client_ >= 0) close(client_);
        client_ = -1;
    }
    if (server_ >= 0) close(server_);
    server_ = -1;
    connected_ = false;
}

bool ControllerGatewayTransport::Connected() const { return connected_.load(); }

void ControllerGatewayTransport::ReplaceClient(int socket) {
    int old = -1;
    {
        std::lock_guard lock(io_);
        old = client_;
        client_ = socket;
        connected_ = true;
    }
    if (old >= 0) close(old);
    Log(false, "gateway connected");
}

void ControllerGatewayTransport::DropClient(int socket) {
    int dropped = -1;
    {
        std::lock_guard lock(io_);
        if (client_ == socket) {
            dropped = client_;
            client_ = -1;
            connected_ = false;
        }
    }
    if (dropped >= 0) close(dropped);
    {
        std::lock_guard lock(haptic_);
        ack_valid_ = false;
        ack_success_ = false;
    }
    haptic_changed_.notify_all();
    if (dropped >= 0) Log(false, "gateway disconnected");
}

int ControllerGatewayTransport::WriteLocked(const uint8_t* data, size_t bytes) {
    if (client_ < 0) return -ENOTCONN;
    size_t written = 0;
    while (written < bytes) {
        const ssize_t result = send(client_, data + written, bytes - written, MSG_NOSIGNAL);
        if (result > 0) {
            written += static_cast<size_t>(result);
        } else if (result < 0 && errno == EINTR) {
            continue;
        } else {
            return result < 0 ? -errno : -EIO;
        }
    }
    return 0;
}

void ControllerGatewayTransport::Process(const std::array<uint8_t, 184>& frame) {
    if (ReadLittle<uint32_t>(frame.data(), 0) != 0x5658504fu
            || ReadLittle<uint16_t>(frame.data(), 4) != 5) return;
    const uint16_t kind = ReadLittle<uint16_t>(frame.data(), 6);
    if (kind == 1) {
        ControllerGatewayPose pose;
        if (DecodeControllerGatewayPose(frame, pose) == 0 && callbacks_.pose)
            callbacks_.pose(pose);
    } else if (kind == 2) {
        const unsigned hand = frame[8];
        if (hand < 2 && frame[9] == 0 && callbacks_.invalid) callbacks_.invalid(hand);
    } else if (kind == 3) {
        ControllerHapticResult result;
        if (DecodeControllerHapticResult(frame, result) != 0) return;
        {
            std::lock_guard lock(haptic_);
            if (result.request == request_) {
                ack_valid_ = true;
                ack_success_ = result.success;
            }
        }
        haptic_changed_.notify_all();
    } else if (kind == 5) {
        if (frame[8] < 2 && !frame[9] && !ReadLittle<uint16_t>(frame.data(), 10)
                && ReadLittle<uint32_t>(frame.data(), 12) && callbacks_.reset_input)
            callbacks_.reset_input(frame[8]);
    } else if (kind == 4) {
        ControllerGatewayEvent event;
        if (DecodeControllerGatewayEvent(frame, event) == 0 && callbacks_.event)
            callbacks_.event(event);
    }
}

void ControllerGatewayTransport::Run() {
    std::array<uint8_t, frame_bytes> pending{};
    size_t have = 0;
    while (running_.load()) {
        int active = -1;
        {
            std::lock_guard lock(io_);
            active = client_;
        }
        std::array<pollfd, 2> descriptors{{
            {server_, POLLIN, 0},
            {active, static_cast<short>(active >= 0 ? POLLIN : 0), 0},
        }};
        const nfds_t count = active >= 0 ? 2 : 1;
        const int ready = poll(descriptors.data(), count, 50);
        if (ready < 0) {
            if (errno == EINTR) continue;
            break;
        }
        if (ready == 0) continue;
        if (descriptors[0].revents & POLLIN) {
            const int accepted = accept4(server_, nullptr, nullptr, SOCK_CLOEXEC);
            if (accepted >= 0) {
                ReplaceClient(accepted);
                have = 0;
                if (callbacks_.connection) callbacks_.connection(true);
                // Rebuild the poll set around the replacement descriptor.
                continue;
            }
        }
        active = -1;
        {
            std::lock_guard lock(io_);
            active = client_;
        }
        if (active < 0) {
            have = 0;
            continue;
        }
        if (descriptors[1].revents & (POLLERR | POLLHUP | POLLNVAL)) {
            DropClient(active);
            have = 0;
            if (callbacks_.connection) callbacks_.connection(false);
            continue;
        }
        if (descriptors[1].revents & POLLIN) {
            while (have < frame_bytes) {
                const ssize_t got = recv(active, pending.data() + have,
                                          frame_bytes - have, 0);
                if (got > 0) {
                    have += static_cast<size_t>(got);
                    if (have < frame_bytes) {
                        pollfd more{active, POLLIN, 0};
                        if (poll(&more, 1, 0) <= 0) break;
                    }
                } else if (got < 0 && errno == EINTR) {
                    continue;
                } else if (got < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
                    break;
                } else {
                    DropClient(active);
                    have = 0;
                    if (callbacks_.connection) callbacks_.connection(false);
                    break;
                }
            }
            if (have == frame_bytes) {
                Process(pending);
                have = 0;
            }
        }
    }
}

int ControllerGatewayTransport::Haptic(unsigned hand, int64_t duration_ns,
                                       float frequency_hz, float amplitude,
                                       std::chrono::milliseconds timeout) {
    if (hand > 1 || timeout <= std::chrono::milliseconds::zero()) return -EINVAL;
    std::unique_lock wait(haptic_);
    if (!connected_.load()) return -ENOTCONN;
    const uint32_t request = request_ == std::numeric_limits<uint32_t>::max()
        ? request_ = 1 : ++request_;
    ack_valid_ = false;
    ack_success_ = false;
    std::array<uint8_t, command_bytes> command{};
    ControllerHapticCommand value{hand, request, duration_ns, frequency_hz, amplitude};
    int result = EncodeControllerHapticCommand(value, command);
    if (result) return result;
    result = WriteLocked(command.data(), command.size());
    if (result) return result;
    const bool completed = haptic_changed_.wait_for(wait, timeout, [&] {
        return ack_valid_ || !connected_.load();
    });
    if (!completed || !ack_valid_) return completed ? -ECANCELED : -ETIMEDOUT;
    return ack_success_ ? 0 : -EIO;
}

} // namespace vrx
