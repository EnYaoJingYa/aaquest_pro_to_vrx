#include "vrx_controller_pairing.h"
#include "vrx_controller_identity_cache.h"
#include "vrx_controller_nordic_query.h"

#include <android/log.h>
#include <atomic>
#include <cstring>
#include <mutex>
#include <poll.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <thread>
#include <time.h>
#include <unistd.h>

namespace vrx {
namespace {
constexpr char kEndpoint[] = "vrx.controller.management";
std::mutex changes;
Pairing pairing;
std::atomic<bool> panel{false};

int64_t Now() {
    timespec t{};
    clock_gettime(CLOCK_BOOTTIME, &t);
    return t.tv_sec * 1000LL + t.tv_nsec / 1000000;
}

int Mask(const NordicBindingState& s) {
    return int(s.slot_status[0] != 0) | (int(s.slot_status[1] != 0) << 1);
}

int Radio(PairOp op, int hand) {
    if (hand < 0 || hand > 1) return -EINVAL;
    const auto slot = static_cast<NordicControllerSlot>(hand);
    switch (op) {
    case PairOp::Bind: return RequestNordicPairing(slot);
    case PairOp::Cancel: return CancelNordicPairing(slot);
    case PairOp::Unbind: return UnbindNordicController(slot);
    default: return -EINVAL;
    }
}

// Only the signer-selected pairing UI may operate the radio.
bool IsGateway(int fd) {
    char sid[256]{};
    socklen_t length = sizeof(sid);
    constexpr char prefix[] = "u:r:vrx_pose_gateway_app:";
    return getsockopt(fd, SOL_SOCKET, SO_PEERSEC, sid, &length) == 0 &&
           length >= sizeof(prefix) && !memcmp(sid, prefix, sizeof(prefix)-1);
}

void Refresh(int fd, PairRequest request) {
    std::lock_guard guard(changes);
    if (fd < 0 && !pairing.Busy()) return;
    NordicBindingState stored{}, online{};
    // Binding and connection are separate HAL reads. A missing connection
    // sample during pairing must not hide a confirmed bind or unbind.
    const bool hasConnection = fd >= 0 && QueryNordicSlots(stored, online) == 0;
    int rc = hasConnection ? 0 : ReadNordicBindingState(stored);
    const int mask = rc ? -1 : Mask(stored);
    const auto now = Now();
    const bool pending = pairing.Busy();
    pairing.Observe(mask, now, Radio);
    if (pending && !pairing.Busy())
        __android_log_print(ANDROID_LOG_INFO, "VrxPair", "finished hand=%d result=%d",
                            pairing.hand, pairing.result);
    if (fd < 0) return;
    if (request.op != PairOp::Status && (!rc || request.op == PairOp::Cancel)) {
        rc = pairing.Request(request.op, request.hand, mask, now, Radio);
        __android_log_print(ANDROID_LOG_INFO, "VrxPair", "op=%d hand=%d request=%d",
                            int(request.op), request.hand, rc);
    }
    const int live = hasConnection ? Mask(online) & mask : -1;
    PairReply reply{kPairMagic, rc, mask, live, int(pairing.active), pairing.hand,
                    pairing.result, 0};
    send(fd, &reply, sizeof(reply), MSG_NOSIGNAL);
}

void Listen(int server) {
    int watcher = -1;
    int64_t next = 0, expiry = 0;
    for (;;) {
        pollfd fds[2]{{server, POLLIN, 0}, {watcher, POLLIN, 0}};
        int rc = poll(fds, 2, 500);
        if (rc < 0 && errno != EINTR) break;
        if (watcher >= 0 && fds[1].revents) {
            close(watcher);
            watcher = -1;
        }
        if (fds[0].revents & POLLIN) {
            const int fd = accept4(server, nullptr, nullptr, SOCK_CLOEXEC);
            if (fd >= 0) {
                timeval timeout{0, 300000};
                setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout));
                PairRequest request{};
                if (IsGateway(fd) &&
                        recv(fd, &request, sizeof(request), MSG_WAITALL) == sizeof(request) &&
                        request.magic == kPairMagic) {
                    if (request.op == PairOp::Watch) {
                        if (watcher >= 0) close(watcher);
                        watcher = fd;
                    } else {
                        Refresh(fd, request);
                    }
                }
                if (fd != watcher) close(fd);
            }
        }
        const auto now = Now();
        if (now >= next) {
            next = now + 500;
            Refresh(-1, {});
        }
        if (watcher >= 0 && panel.exchange(false)) expiry = now + 120000;
        if (watcher >= 0 && expiry > now) {
            if (send(watcher, &kPairMagic, sizeof(kPairMagic), MSG_NOSIGNAL) == sizeof(kPairMagic))
                expiry = 0;
            close(watcher);
            watcher = -1;
        }
    }
    if (watcher >= 0) close(watcher);
    close(server);
}
} // namespace

void RequestPairingPanel() { panel = true; }

int StartPairingService() {
    const int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (fd < 0) return -errno;
    sockaddr_un addr{};
    addr.sun_family = AF_UNIX;
    memcpy(addr.sun_path + 1, kEndpoint, sizeof(kEndpoint)-1);
    if (bind(fd, reinterpret_cast<const sockaddr*>(&addr),
             offsetof(sockaddr_un, sun_path) + sizeof(kEndpoint)) != 0 || listen(fd, 3) != 0) {
        const int rc = -errno;
        close(fd);
        return rc;
    }
    std::thread(Listen, fd).detach();
    return 0;
}

// An old CMS address or a sleeping cached device must never select a radio slot.
// The native panel can manage a sleeping slot explicitly by hand.
static int LookupLiveAddress(uint64_t address, unsigned& side, int& mask) {
    if (!address || address >> 48) return -EINVAL;
    NordicBindingState stored{}, online{};
    if (int error = QueryNordicSlots(stored, online)) return error;
    for (unsigned i = 0; i < 2; ++i) {
        if (!stored.slot_status[i] || !online.slot_status[i]) continue;
        NordicControllerAddress bytes{};
        bool pending = false;
        const auto hand = i ? NordicControllerHand::right : NordicControllerHand::left;
        if (QueryNordicAddress(hand, bytes, pending)) continue;
        uint64_t value = 0;
        for (auto byte : bytes) value = (value << 8) | byte;
        if (address == value) {
            side = i;
            mask = Mask(stored);
            return 0;
        }
    }
    return -ENOENT;
}

int MatchControllerAddress(uint64_t address, unsigned& side) {
    int mask;
    return LookupLiveAddress(address, side, mask);
}

int UnpairConfirmedAddress(uint64_t address) {
    std::lock_guard guard(changes);
    unsigned side = 0;
    if (pairing.Busy()) return -EBUSY;
    int mask;
    if (int rc = LookupLiveAddress(address, side, mask)) {
        // S1154/1154 Launcher can unpair a stored hand while its radio is
        // asleep. Quest CMS addresses the cached record, so resolve the
        // confirmed address against the same non-trust identity cache.
        MetaPairedControllers known;
        if (ReadMetaPairedControllersWithCache(known)) return rc;
        bool found = false;
        for (size_t i = 0; i < known.size; ++i) {
            const auto& record = known.controllers[i];
            const int hand = PairedControllerHand(record);
            if (hand < 0 || record.address != address) continue;
            side = static_cast<unsigned>(hand);
            mask = int(known.bound[0]) | (int(known.bound[1]) << 1);
            found = true;
            break;
        }
        if (!found) return rc;
    }
    const int rc = pairing.Request(PairOp::Unbind, side, mask, Now(), Radio);
    return rc;
}
} // namespace vrx
