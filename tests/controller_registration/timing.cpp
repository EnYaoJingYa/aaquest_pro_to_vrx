// Exercise the actual PoseGateway clock correlation on Android/AArch64.
#include "vrx_controller_pose_bridge.h"
#include "vrx_controller_prediction_time.h"
#include "vrx_controller_pairing.h"
#include "vrx_controller_identity_cache.h"
#include "vrx_controller_state_changes.h"

// The isolated emulator executable is linked without libc.
extern "C" void* memcpy(void* dst, const void* src, size_t n) {
    for (size_t i = 0; i < n; ++i)
        static_cast<unsigned char*>(dst)[i] = static_cast<const unsigned char*>(src)[i];
    return dst;
}

extern "C" void* memset(void* dst, int value, size_t n) {
    for (size_t i = 0; i < n; ++i) static_cast<unsigned char*>(dst)[i] = value;
    return dst;
}

extern "C" int memcmp(const void* a, const void* b, size_t n) {
    for (size_t i = 0; i < n; ++i) {
        int d = static_cast<const unsigned char*>(a)[i] - static_cast<const unsigned char*>(b)[i];
        if (d) return d;
    }
    return 0;
}

// Reproduce a live slot query straddling the other controller's wake,
// disconnect, unbind or replacement. No stale address may cross a rebind.
static int independentSlotProbe(unsigned stable, unsigned action) {
    using namespace vrx;
    const unsigned peer = 1 - stable;
    MetaPairedControllers before{};
    before.bound = {true, true};
    before.size = 2;
    for (unsigned i = 0; i < 2; ++i) {
        auto& item = before.controllers[i];
        item.address = 100 + i;
        item.serial[0] = 'a' + i;
        item.capabilities = i ? 0x250 : 0x260;
        item.connected = 1;
        item.battery_percent = 61;
        before.identities[i] = {item.address, item.serial};
    }
    ControllerIdentityCache cache{};
    if (!ObserveControllerIdentities(before, cache)) return 1;
    auto current = before;
    if (action == 0) RecheckControllerSlot(current, peer, 1, 1, 1, 0);
    if (action == 1) RecheckControllerSlot(current, peer, 1, 1, 0, 0);
    if (action == 2) RecheckControllerSlot(current, peer, 0, 0, 1, 1);
    if (action == 3) RecheckControllerSlot(current, peer, 1, 0, 1, 1);
    if (action == 4) {
        current.controllers[0] = before.controllers[stable];
        current.size = 1;
        current.identities[peer].address += 20;
        current.errors[peer] = -EAGAIN;
    }
    if (current.size != 1 || !HasPairedController(current, stable)) return 2;
    const auto next = ResolveInputBindings(before.identities, current);
    if (next[stable] != before.identities[stable] || next[peer].address) return 3;
    MetaPairedControllers discovery{};
    if (MergeCachedControllerIdentities(current, cache, discovery)) return 4;
    if (discovery.cached[stable] || discovery.cached[peer] != (action == 0 || action == 3)) return 5;
    ObserveControllerIdentities(current, cache);
    if (!cache.hands[stable].valid || cache.hands[peer].valid != discovery.cached[peer]) return 6;
    MetaPairedControllers resolved{};
    if (!ResolveControllerObservations(before, current, resolved)) return 7;
    auto delta = CompareControllerStates(before, resolved);
    for (unsigned i = 0; i < delta.count; ++i)
        if (PairedControllerHand(delta.records[i]) != int(peer) || delta.records[i].connected) return 8;
    if (action != 3 && delta.count != 1) return 9;
    return 0;
}

static int pairingProbe(int hand, int peer) {
    using vrx::PairOp;
    vrx::Pairing p;
    int calls = 0, wrong = 0, failure = 0;
    auto radio = [&](PairOp op, int slot) {
        if (slot != hand) ++wrong;
        calls = calls * 10 + int(op);
        return failure;
    };
    const int both = peer | (1 << hand);
    if (p.Request(PairOp::Bind, 2, peer, 0, radio) != -EINVAL ||
        p.Request(PairOp::Unbind, hand, peer, 0, radio) != -ENOENT ||
        p.Request(PairOp::Bind, hand, -1, 0, radio) != -EAGAIN ||
        p.Request(PairOp::Bind, hand, both, 0, radio) != -EALREADY || calls) return 1;
    if (p.Request(PairOp::Bind, hand, peer, 1, radio) ||
        p.Request(PairOp::Bind, 1-hand, 0, 2, radio) != -EBUSY ||
        p.Request(PairOp::Cancel, 1-hand, 0, 2, radio) != -ENOENT) return 2;
    p.Observe(-1, 500, radio);
    p.Observe(1 << (1-hand), 1000, radio);
    if (!p.Busy() || calls != 1) return 3;
    p.Observe(both, 1500, radio);
    if (p.Busy() || p.result || calls != 12) return 4;
    if (p.Request(PairOp::Unbind, hand, both, 2000, radio)) return 5;
    p.Observe(-1, 2500, radio);
    if (!p.Busy()) return 6;
    p.Observe(peer, 3000, radio);
    if (p.Busy() || p.result || calls != 123) return 7;
    if (p.Request(PairOp::Bind, hand, peer, 4000, radio)) return 8;
    p.Observe(peer, 123999, radio);
    if (!p.Busy()) return 9;
    p.Observe(peer, 124000, radio);
    if (p.Busy() || p.result != -ETIMEDOUT || calls != 12312) return 10;
    if (p.Request(PairOp::Bind, hand, peer, 125000, radio) ||
        p.Request(PairOp::Cancel, hand, -1, 125010, radio) ||
        p.Busy() || p.result != -ECANCELED || calls != 1231212) return 11;
    failure = -EIO;
    if (p.Request(PairOp::Bind, hand, peer, 126000, radio) != -EIO ||
        p.Busy() || wrong || calls != 12312121) return 12;
    return 0;
}

extern "C" int probe(void* data, uint64_t first, uint64_t last, uint64_t now,
                     uint64_t* measurement, uint64_t mode) {
    if (mode == 8) return pairingProbe(int(first), int(last));
    if (mode == 9) return independentSlotProbe(unsigned(first), unsigned(last));
    if (mode == 4) {
        *measurement = vrx::PredictorRequestNs(static_cast<const uint8_t*>(data), first);
        return *measurement ? 0 : -1;
    }
    if (mode == 3) {
        vrx::PoseEvidence e{};
        int result = vrx::ReadPoseEvidence(data, vrx::controller_pose_bytes, first, e);
        *measurement = e.capture_ns;
        auto* out = static_cast<float*>(data) + 21;
        out[0] = e.x;
        out[1] = e.y;
        out[2] = e.z;
        out[3] = e.quality;
        out[4] = e.status;
        return result;
    }
    const int64_t first_cursor = mode == 5 ? 0 : mode == 6 ? 100 : 99;
    const int64_t cursor = mode == 1 ? 1 : mode == 0 ? 0 : first_cursor;
    const int64_t offset = mode == 2 ? 1000000 : 0;
    const int64_t a[7] = {int64_t(first), 2, 1, first_cursor, 0, 0, int64_t(now)-500000};
    const int64_t b[7] = {int64_t(last), 2, mode == 7 ? 0 : 1, cursor, offset, offset, int64_t(now)};
    const int64_t result = vrx::CorrelatePoseClock(a, b, 80000000);
    if (result <= 0) return int(result);
    *measurement = result;
    return 0;
}
