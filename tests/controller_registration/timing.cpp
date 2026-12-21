// Run the Quest controller provider's radio-facing contracts on ARM64.
#include "vrx_controller_buttons.h"
#include "vrx_controller_haptic.h"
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
    if (mode == 10) {
        uint32_t word = 0;
        const int rc = vrx::EncodeNordicPulse(first, last, 0, 1.f, word);
        *measurement = word;
        return rc;
    }
    if (mode == 11) {
        vrx::NordicImuSample raw{};
        raw.stamp_ns = first;
        raw.acceleration = {1,2,3};
        raw.gyro = {4,5,6};
        vrx::ControllerImuPacket p{};
        if (vrx::StampControllerRecord(raw, last, now, p)) return 1;
        if (vrx::EncodeControllerImu(raw, p)) return 2;
        if (p.acceleration != std::array<float,3>{1,3,-2} ||
            p.gyro != std::array<float,3>{4,6,-5}) return 3;
        *measurement = p.tracking_ns;
        raw.gyro[1] = __builtin_nanf("");
        vrx::ControllerButtonPacket radio{};
        raw.trigger = 0;
        if (vrx::EncodeControllerImu(raw, p) != -EBADMSG ||
            vrx::EncodeButtons(raw, 0, p, radio) || radio.controls.trigger != 1.f ||
            radio.tracking_ns != p.tracking_ns || radio.address != last) return 4;
        return 0;
    }
    if (mode == 12 || mode == 13) {
        const unsigned hand = mode - 12;
        vrx::NordicImuSample raw{};
        raw.touches = last ? 4 : 0;
        raw.trigger = float(first);
        raw.squeeze = 5;
        raw.stick_x = raw.stick_y = 8;
        vrx::ControllerButtonPacket radio{};
        if (vrx::EncodeButtons(raw, hand, {}, radio)) return 2;
        const auto sent = radio.controls;
        if (sent.clicks || sent.squeeze != 0.5f) return 3;
        *measurement = sent.touches | (uint64_t(sent.proximity) << 8) |
                  (uint64_t(sent.touches_alt) << 16) | (uint64_t(sent.proximity_alt) << 24) |
                  (uint64_t(__builtin_bit_cast(uint32_t, sent.trigger)) << 32);
        return 0;
    }
    return -EINVAL;
}
