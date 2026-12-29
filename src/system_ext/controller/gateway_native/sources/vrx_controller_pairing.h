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
    int32_t magic, error, stored, online, active, hand, result, reserved;
};
constexpr int32_t kPairMagic = 0x31585256;
static_assert(sizeof(PairRequest) == 12 && sizeof(PairReply) == 32);

struct Pairing {
    PairOp active = PairOp::Status;
    int hand = -1;
    int result = 0;
    int64_t deadline = 0;
    int stage = 0;
    int64_t next_step = 0;
    bool Busy() const { return active != PairOp::Status; }

    template<class Radio>
    int Request(PairOp op, int side, int stored, int64_t now, Radio& radio) {
        if (op == PairOp::Cancel) {
            if (active != PairOp::Bind || side != hand) return -ENOENT;
            return Finish(-ECANCELED, radio, true);
        }
        if (op != PairOp::Bind && op != PairOp::Unbind) return -EINVAL;
        if (Busy()) return -EBUSY;
        if (stored < 0 || stored > 3) return -EAGAIN;
        if (op == PairOp::Bind && (side < 0 || side > 1)) return -EINVAL;
        if (op == PairOp::Unbind && (side < 0 || side > 2)) return -EINVAL;
        int rc = 0;
        if (op == PairOp::Unbind && side == 2) {
            // S1154/1154 Launcher unbind(2): issue left, then right 500 ms later,
            // and complete only after both stored slot masks read clear.
            rc = radio(PairOp::Unbind, 0);
            if (rc) return rc;
            active = op;
            hand = 2;
            stage = 1;
            next_step = now + 500;
        } else {
            rc = radio(op, side);
            if (rc) {
                // The original handler cancels the radio bind window when
                // Nordic rejects the bind command.
                if (op == PairOp::Bind) (void)radio(PairOp::Cancel, side);
                return rc;
            }
            active = op;
            hand = side;
            stage = 0;
        }
        result = -EINPROGRESS;
        deadline = now + 120000;
        return 0;
    }

    template<class Radio>
    int Finish(int status, Radio& radio, bool cancel) {
        int rc = 0;
        if (cancel) {
            if (hand == 2) {
                rc = radio(PairOp::Cancel, 0);
                const int right = radio(PairOp::Cancel, 1);
                if (!rc) rc = right;
            } else if (hand >= 0) {
                rc = radio(PairOp::Cancel, hand);
            }
        }
        result = status;
        active = PairOp::Status;
        hand = -1;
        stage = 0;
        deadline = 0;
        next_step = 0;
        return rc;
    }

    template<class Radio>
    void Observe(int stored, int64_t now, Radio& radio) {
        if (!Busy()) return;
        if (active == PairOp::Unbind && hand == 2) {
            if (stage == 1) {
                if (now < next_step) return;
                const int rc = radio(PairOp::Unbind, 1);
                if (rc) {
                    Finish(rc, radio, false);
                    return;
                }
                stage = 2;
                return;
            }
            if (stored >= 0 && stored <= 3 && (stored & 3) == 0) {
                Finish(0, radio, false);
            } else if (now >= deadline) {
                Finish(-ETIMEDOUT, radio, true);
            }
            return;
        }
        if (stored >= 0 && stored <= 3 &&
                bool(stored & (1 << hand)) == (active == PairOp::Bind)) {
            Finish(0, radio, active == PairOp::Bind);
        } else if (now >= deadline) {
            Finish(-ETIMEDOUT, radio, true);
        }
    }
};

int StartPairingService();
void RequestPairingPanel();
int MatchControllerAddress(uint64_t address, unsigned& side);
int UnpairConfirmedAddress(uint64_t address);
} // namespace vrx
