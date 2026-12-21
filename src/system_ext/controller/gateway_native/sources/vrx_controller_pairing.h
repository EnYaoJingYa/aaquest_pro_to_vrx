#pragma once

#include <cerrno>
#include <cstdint>

namespace vrx {
// The app selects a physical hand. Only one bind window may own the radio.
// Time is CLOCK_BOOTTIME in milliseconds, including suspend.
enum class PairOp : int32_t { Status, Bind, Cancel, Unbind, Watch };
struct PairRequest {
    int32_t magic;
    PairOp op;
    int32_t hand;
};
struct PairReply {
    int32_t magic, error, stored, online, active, hand, result, tracked;
};
constexpr int32_t kPairMagic = 0x31585256;
static_assert(sizeof(PairRequest) == 12 && sizeof(PairReply) == 32);

struct Pairing {
    PairOp active = PairOp::Status;
    int hand = -1;
    int result = 0;
    int64_t deadline = 0;
    bool Busy() const { return active != PairOp::Status; }

    template<class Radio>
    int Request(PairOp op, int side, int stored, int64_t now, Radio& radio) {
        if (side < 0 || side > 1) return -EINVAL;
        if (op == PairOp::Cancel) {
            if (active != PairOp::Bind || side != hand) return -ENOENT;
            return Finish(-ECANCELED, radio);
        }
        if (op != PairOp::Bind && op != PairOp::Unbind) return -EINVAL;
        if (Busy()) return -EBUSY;
        if (stored < 0 || stored > 3) return -EAGAIN;
        if (op == PairOp::Bind && (stored & (1 << side))) return -EALREADY;
        if (op == PairOp::Unbind && !(stored & (1 << side))) return -ENOENT;
        const int rc = radio(op, side);
        if (rc) return rc;
        hand = side;
        active = op;
        result = -EINPROGRESS;
        deadline = now + 120000;
        return 0;
    }

    template<class Radio>
    int Finish(int status, Radio& radio) {
        const int rc = active == PairOp::Bind ? radio(PairOp::Cancel, hand) : 0;
        result = rc ? rc : status;
        active = PairOp::Status;
        return rc;
    }

    template<class Radio>
    void Observe(int stored, int64_t now, Radio& radio) {
        if (!Busy()) return;
        if (stored >= 0 && stored <= 3 &&
                bool(stored & (1 << hand)) == (active == PairOp::Bind)) {
            Finish(0, radio);
        } else if (now >= deadline) {
            Finish(-ETIMEDOUT, radio);
        }
    }
};

int StartPairingService();
void RequestPairingPanel();
void NoteControllerPose(unsigned hand, bool valid);
int MatchControllerAddress(uint64_t address, unsigned& side);
int UnpairConfirmedAddress(uint64_t address);
} // namespace vrx
