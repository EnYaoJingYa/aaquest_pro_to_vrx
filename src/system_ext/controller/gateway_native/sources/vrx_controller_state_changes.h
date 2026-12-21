#pragma once

#include "vrx_controller_paired.h"

namespace vrx {
// A transient battery read must not reset the shared IMU ring or input cursor.
// Never start a new binding from a partial observation, even on address reuse.
inline ControllerInputBindings ResolveInputBindings(const ControllerInputBindings& current,
                                                     const MetaPairedControllers& observed) {
    auto next = observed.identities;
    for (size_t hand = 0; hand < next.size(); ++hand) {
        if (observed.disconnected[hand] || (observed.errors[hand] &&
                (!observed.BatteryPending(hand) || next[hand] != current[hand]))) next[hand] = {};
    }
    return next;
}

// Preserve only the subscriber's previous observation on an unreadable hand.
// Never introduce that record to a fresh subscriber or publish it as new data.
inline bool ResolveControllerObservations(const MetaPairedControllers& previous,
                                          const MetaPairedControllers& observed,
                                          MetaPairedControllers& resolved) {
    resolved = observed;
    for (size_t i = 0; i < previous.size; ++i) {
        const auto& old = previous.controllers[i];
        const size_t index = (old.capabilities & 0x10) ? 1 : 0;
        if (!observed.errors[index] || observed.disconnected[index] || observed.rebound[index]) continue;
        if (observed.BatteryPending(index)) {
            const auto& live = observed.identities[index];
            if (!old.connected || live.address != old.address || live.serial != old.serial) continue;
        }
        if (resolved.size >= resolved.controllers.size()) return false;
        for (size_t j = 0; j < resolved.size; ++j) {
            if (resolved.controllers[j].address == old.address) return false;
        }
        // Explicit disconnects were excluded above. CompareControllerStates
        // will generate one edge and forget the old battery on the next wake.
        resolved.controllers[resolved.size++] = old;
    }
    return true;
}

struct ControllerStateChanges {
    std::array<MetaPairedController, 4> records{};
    size_t count = 0;
};

inline ControllerStateChanges CompareControllerStates(const MetaPairedControllers& before,
                                                       const MetaPairedControllers& after) {
    const auto find = [](const MetaPairedControllers& snapshot, uint64_t address)
            -> const MetaPairedController* {
        for (size_t i = 0; i < snapshot.size; ++i) {
            if (snapshot.controllers[i].address == address) return &snapshot.controllers[i];
        }
        return nullptr;
    };
    ControllerStateChanges changes;
    for (size_t i = 0; i < before.size; ++i) {
        const auto& old = before.controllers[i];
        if (old.connected && !find(after, old.address)) {
            changes.records[changes.count] = old;
            changes.records[changes.count++].connected = 0;
        }
    }
    for (size_t i = 0; i < after.size; ++i) {
        const auto& record = after.controllers[i];
        const auto* old = find(before, record.address);
        if (!old || old->connected != record.connected ||
                old->battery_percent != record.battery_percent || old->serial != record.serial) {
            changes.records[changes.count++] = record;
        }
    }
    return changes;
}
}  // namespace vrx
