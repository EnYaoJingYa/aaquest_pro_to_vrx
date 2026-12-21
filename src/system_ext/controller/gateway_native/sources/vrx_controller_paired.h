#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <cerrno>

namespace vrx {

// Flat v74 HIDL PairedControllerInfo. CMS treats zero capability bits as absent.
struct MetaPairedController {
    // The v74 HIDL enum has no Lenovo value. Type 1 selects the supported
    // HMD-tracked Touch compatibility model; capabilities still truthfully
    // identify headset-tracked input and `model` remains "Lenovo VRX".
    uint32_t type = 1;
    uint32_t reserved_04 = 0;
    uint64_t address = 0;
    uint8_t connected = 0;
    uint8_t status_11 = 0;
    uint8_t status_12 = 0;
    uint8_t reserved_13 = 0;
    float battery_percent = 0;
    std::array<char, 16> serial{};
    std::array<char, 64> firmware{};
    std::array<char, 64> model{};
    std::array<char, 64> hardware_revision{};
    std::array<char, 64> other_version{};
    uint32_t capabilities = 0;
    std::array<uint8_t, 480> capabilities_data{};
    uint32_t extended_state = 0;
};
static_assert(sizeof(MetaPairedController) == 0x310);
static_assert(offsetof(MetaPairedController, address) == 8);
static_assert(offsetof(MetaPairedController, connected) == 0x10);
static_assert(offsetof(MetaPairedController, battery_percent) == 0x14);
static_assert(offsetof(MetaPairedController, serial) == 0x18);
static_assert(offsetof(MetaPairedController, model) == 0x68);
static_assert(offsetof(MetaPairedController, capabilities) == 0x128);

// Internal only. Never add fields to the v74 0x310-byte HIDL record.
struct ControllerInputIdentity {
    uint64_t address = 0;
    std::array<char, 16> serial{};
    bool operator==(const ControllerInputIdentity&) const = default;
};
using ControllerInputBindings = std::array<ControllerInputIdentity, 2>;

constexpr bool RetryableEnumerationError(int error) {
    return error == -EAGAIN || error == -ENODATA || error == -ENODEV || error == -EPIPE;
}

struct MetaPairedControllers {
    std::array<MetaPairedController, 2> controllers{};
    size_t size = 0;
    // Local metadata only. A missing record is not evidence of removal when
    // any part of this hand's Nordic query failed.
    std::array<int, 2> errors{};
    std::array<bool, 2> address_unavailable{};
    // Independent of MAC availability. Published only after both slot reads agree.
    std::array<bool, 2> disconnected{};
    // Set only after a live radio returned both its address and serial.
    ControllerInputBindings identities{};
    // A stored slot exists even when the sleeping controller exposes no MAC.
    std::array<bool, 2> bound{};
    // The stored slot changed while Nordic was answering per-hand queries.
    // Nothing remembered about the previous owner may enter this observation.
    std::array<bool, 2> rebound{};
    // Internal discovery metadata: record came from the verified identity cache.
    std::array<bool, 2> cached{};
    // Only Nordic's explicit missing-address reply to a live slot. Never
    // infer this from -ENODATA alone, an empty string or a transport error.
    bool AddressPending(size_t hand) const {
        return !disconnected[hand] && errors[hand] == -ENODATA && address_unavailable[hand];
    }
    bool BatteryPending(size_t hand) const {
        return errors[hand] && identities[hand].address && !disconnected[hand];
    }
    bool DiscoveryPending(size_t hand) const {
        return AddressPending(hand) || (BatteryPending(hand) && RetryableEnumerationError(errors[hand]));
    }
};

constexpr int PairedControllerHand(const MetaPairedController& record) {
    if ((record.capabilities & 0x60u) == 0x60u) return 0;
    if ((record.capabilities & 0x50u) == 0x50u) return 1;
    return -1;
}

inline bool HasPairedController(const MetaPairedControllers& snapshot, size_t hand) {
    for (size_t index = 0; index < snapshot.size; ++index)
        if (PairedControllerHand(snapshot.controllers[index]) == static_cast<int>(hand))
            return true;
    return false;
}

// The two slot masks are polled together, but queries for address, serial
// and battery are separate transactions. Keep a stable peer's complete record
// when the other slot changes. A rising edge needs an entirely new reading.
inline void RecheckControllerSlot(MetaPairedControllers& snapshot, unsigned hand,
        uint8_t initial_binding, uint8_t initial_live, uint8_t binding, uint8_t live) {
    if (initial_binding == binding && initial_live == live) return;
    for (size_t i = 0; i < snapshot.size; ++i) {
        if (PairedControllerHand(snapshot.controllers[i]) != static_cast<int>(hand)) continue;
        --snapshot.size;
        if (i < snapshot.size) snapshot.controllers[i] = snapshot.controllers[snapshot.size];
        snapshot.controllers[snapshot.size] = {};
        break;
    }
    snapshot.bound[hand] = binding != 0;
    snapshot.rebound[hand] = initial_binding != binding;
    snapshot.disconnected[hand] = binding != 0 && live == 0;
    snapshot.address_unavailable[hand] = false;
    snapshot.identities[hand] = {};
    snapshot.errors[hand] = binding && live ? -EAGAIN : 0;
}

int ReadControllerObservations(MetaPairedControllers& output);
int ReadMetaPairedControllers(MetaPairedControllers& output);

// The installed CMS discovery hook registers late VRX controllers on state change.
// Retry only while no live record exists. Never merge snapshots across attempts.
// A cached identity needs no wait. With no cache yet, allow one bounded
// first-boot discovery window so a powering controller can seed CMS's list.
template<class Read, class Pause>
int AwaitPairedControllers(MetaPairedControllers& output, Read read, Pause pause) {
    constexpr int delays_ms[] = {200, 600, 1200, 1500, 2000, 2000, 2500};
    constexpr int kRetryBudgetMs = 2000;
    constexpr int kFirstObservationBudgetMs = 10000;
    int waited_ms = 0;
    for (size_t attempt = 0;; ++attempt) {
        MetaPairedControllers fresh;
        const int status = read(fresh);
        if (!status) {
            for (size_t i = 0; i < fresh.size; ++i) {
                const auto& record = fresh.controllers[i];
                if (record.connected && record.address && PairedControllerHand(record) >= 0) {
                    output = fresh;
                    return 0;
                }
            }
            bool missing_bound_identity = false;
            for (size_t hand = 0; hand < fresh.bound.size(); ++hand) {
                if (fresh.bound[hand] && !fresh.cached[hand] &&
                        !HasPairedController(fresh, hand))
                    missing_bound_identity = true;
            }
            const bool pending = fresh.DiscoveryPending(0) || fresh.DiscoveryPending(1);
            const int budget = missing_bound_identity ? kFirstObservationBudgetMs
                                                       : pending ? kRetryBudgetMs : 0;
            if (budget && attempt < sizeof(delays_ms) / sizeof(delays_ms[0]) &&
                    waited_ms + delays_ms[attempt] <= budget) {
                waited_ms += delays_ms[attempt];
                if (pause(delays_ms[attempt])) continue;
            }
            output = fresh;
            return 0;
        }
        if (!RetryableEnumerationError(status) ||
                attempt >= sizeof(delays_ms) / sizeof(delays_ms[0]) ||
                waited_ms + delays_ms[attempt] > kRetryBudgetMs)
            return status;
        waited_ms += delays_ms[attempt];
        if (!pause(delays_ms[attempt])) return status;
    }
}

}  // namespace vrx
