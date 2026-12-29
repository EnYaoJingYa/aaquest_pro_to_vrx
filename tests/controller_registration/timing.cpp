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
    int calls = 0, failure = 0;
    int sequence[32]{};
    auto radio = [&](PairOp op, int slot) {
        if (calls >= 32) return -EOVERFLOW;
        sequence[calls++] = int(op) * 10 + slot;
        return failure;
    };
    const int both = peer | (1 << hand);
    // Bind rejects only an invalid hand or unknown mask. Replacing a bound
    // hand is allowed, matching S1154 JoystickInterfaceManager.bind(type).
    if (p.Request(PairOp::Bind, 2, peer, 0, radio) != -EINVAL ||
        p.Request(PairOp::Bind, hand, -1, 0, radio) != -EAGAIN || calls) return 1;
    if (p.Request(PairOp::Bind, hand, peer, 1, radio) ||
        p.Request(PairOp::Bind, 1-hand, 0, 2, radio) != -EBUSY ||
        p.Request(PairOp::Cancel, 1-hand, 0, 2, radio) != -ENOENT) return 2;
    p.Observe(-1, 500, radio);
    p.Observe(1 << (1-hand), 1000, radio);
    if (!p.Busy() || calls != 1) return 3;
    p.Observe(both, 1500, radio);
    if (p.Busy() || p.result || calls != 2) return 4;
    // Replacement binding drops the old slot, then confirms the new one.
    if (p.Request(PairOp::Bind, hand, both, 2000, radio)) return 5;
    p.Observe(peer, 2500, radio);
    if (!p.Busy()) return 5;
    p.Observe(both, 3000, radio);
    if (p.Busy() || p.result || calls != 4) return 6;
    // Unbind is by hand and does not require a prior bound-bit precheck.
    if (p.Request(PairOp::Unbind, hand, both, 4000, radio)) return 7;
    p.Observe(both, 4500, radio);
    if (!p.Busy()) return 7;
    p.Observe(peer, 5000, radio);
    if (p.Busy() || p.result || calls != 5) return 8;
    if (p.Request(PairOp::Unbind, hand, 0, 5500, radio)) return 9;
    p.Observe(0, 6000, radio);
    if (p.Busy() || p.result || calls != 6) return 10;
    // S1154/1154 unbind(2): left, then right after 500 ms, no cancel on success.
    if (p.Request(PairOp::Unbind, 2, both, 7000, radio)) return 11;
    p.Observe(both, 7100, radio);
    if (!p.Busy() || calls != 7) return 11;
    p.Observe(both, 7500, radio);
    if (!p.Busy() || calls != 8) return 12;
    p.Observe(0, 8000, radio);
    if (p.Busy() || p.result || calls != 8) return 13;
    // Bind waits 120 s at 500 ms polling, then cancels the radio bind window.
    if (p.Request(PairOp::Bind, hand, peer, 10000, radio)) return 14;
    p.Observe(peer, 129999, radio);
    if (!p.Busy()) return 15;
    p.Observe(peer, 130000, radio);
    if (p.Busy() || p.result != -ETIMEDOUT || calls != 10) return 16;
    if (p.Request(PairOp::Bind, hand, peer, 131000, radio) ||
        p.Request(PairOp::Cancel, hand, -1, 131010, radio) ||
        p.Busy() || p.result != -ECANCELED || calls != 12) return 17;
    failure = -EIO;
    if (p.Request(PairOp::Bind, hand, peer, 132000, radio) != -EIO ||
        p.Busy() || calls != 14) return 18;
    failure = 0;
    const int expected[14] = {
        int(PairOp::Bind) * 10 + hand, int(PairOp::Cancel) * 10 + hand,
        int(PairOp::Bind) * 10 + hand, int(PairOp::Cancel) * 10 + hand,
        int(PairOp::Unbind) * 10 + hand, int(PairOp::Unbind) * 10 + hand,
        int(PairOp::Unbind) * 10, int(PairOp::Unbind) * 10 + 1,
        int(PairOp::Bind) * 10 + hand, int(PairOp::Cancel) * 10 + hand,
        int(PairOp::Bind) * 10 + hand, int(PairOp::Cancel) * 10 + hand,
        int(PairOp::Bind) * 10 + hand, int(PairOp::Cancel) * 10 + hand,
    };
    for (int i = 0; i < 14; ++i)
        if (sequence[i] != expected[i]) return 19;

    // A timed-out both-hand unbind cancels both Nordic bind windows.
    vrx::Pairing bothHands;
    int bothCalls = 0, bothSequence[6]{};
    auto bothRadio = [&](PairOp op, int slot) {
        if (bothCalls >= 6) return -EOVERFLOW;
        bothSequence[bothCalls++] = int(op) * 10 + slot;
        return 0;
    };
    if (bothHands.Request(PairOp::Unbind, 2, 3, 0, bothRadio)) return 20;
    bothHands.Observe(3, 500, bothRadio);
    bothHands.Observe(3, 120000, bothRadio);
    if (bothHands.Busy() || bothHands.result != -ETIMEDOUT || bothCalls != 4) return 20;
    if (bothSequence[0] != int(PairOp::Unbind) * 10 ||
        bothSequence[1] != int(PairOp::Unbind) * 10 + 1 ||
        bothSequence[2] != int(PairOp::Cancel) * 10 ||
        bothSequence[3] != int(PairOp::Cancel) * 10 + 1) return 21;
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
