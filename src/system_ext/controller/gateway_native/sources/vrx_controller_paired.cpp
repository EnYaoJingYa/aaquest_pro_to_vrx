#include "vrx_controller_paired.h"
#include "vrx_controller_nordic_query.h"

#include <algorithm>
#include <cerrno>

namespace vrx {

int ReadControllerObservations(MetaPairedControllers& output) {
    NordicBindingState stored, live;
    int result = QueryNordicSlots(stored, live);
    if (result) return result;
    MetaPairedControllers snapshot;
    uint64_t first_address = 0;
    for (size_t index = 0; index < stored.slot_status.size(); ++index) {
        snapshot.bound[index] = stored.slot_status[index] != 0;
        if (stored.slot_status[index] == 0) continue;
        snapshot.disconnected[index] = live.slot_status[index] == 0;
        // A bound slot is not necessarily awake. Skip all per-hand radio
        // queries until #18 is live. The final slot read rejects races; the
        // old observation supplies the identity for a single disconnect.
        if (snapshot.disconnected[index]) continue;
        const bool left = index == 0;
        auto hand = left ? NordicControllerHand::left : NordicControllerHand::right;
        auto slot = left ? NordicControllerSlot::first : NordicControllerSlot::second;
        MetaPairedController record{};
        auto& error = snapshot.errors[index];
        NordicControllerAddress address{};
        error = QueryNordicAddress(hand, address, snapshot.address_unavailable[index]);
        if (error) continue;
        // The original CMS renders ControllerAddr as a hexadecimal integer.
        // Preserve the order of the twelve hex digits returned by Nordic.
        for (const auto byte : address) record.address = (record.address << 8) | byte;
        // Do not miss a duplicate when the first hand lacked a battery reading.
        if (index && record.address == first_address) return -EPROTO;
        if (!index) first_address = record.address;
        // CMS assignSlot requires bit 6 and exactly one of the two side bits.
        // v74 createRemote checks self-tracked (bit 10) before HMD-tracked
        // (bit 9). Neither a Zap stream nor a Touch calibration exists here.
        constexpr uint32_t hmd_tracked = 1u << 9;
        record.capabilities = hmd_tracked | (left ? 0x60u : 0x50u);
        constexpr char model[] = "Lenovo VRX";
        std::copy_n(model, sizeof(model), record.model.begin());
        record.connected = 1;
        NordicControllerSerial serial{};
        error = QueryNordicSerial(hand, serial);
        if (error) continue;
        std::copy(serial.begin(), serial.end(), record.serial.begin());
        snapshot.identities[index] = {record.address, record.serial};
        uint8_t percent = 0;
        error = QueryNordicBattery(slot, percent);
        if (error) continue;
        record.battery_percent = percent;
        snapshot.controllers[snapshot.size++] = record;
    }
    {
        // Reject only the slot that changed across the per-device transactions.
        NordicBindingState current_stored, current_live;
        result = QueryNordicSlots(current_stored, current_live);
        if (result) return result;
        for (unsigned hand = 0; hand < stored.slot_status.size(); ++hand)
            RecheckControllerSlot(snapshot, hand, stored.slot_status[hand], live.slot_status[hand],
                                  current_stored.slot_status[hand], current_live.slot_status[hand]);
    }
    output = snapshot;
    return 0;
}

// This is initial discovery only. Live state subscribers keep their previous
// observations until an explicit disconnect or a new complete observation.
// A sleeping radio with no readable MAC cannot contribute an address.
int ReadMetaPairedControllers(MetaPairedControllers& output) {
    MetaPairedControllers snapshot;
    const int rc = ReadControllerObservations(snapshot);
    if (rc) return rc;
    // A complete hand is independently usable even while the peer is still
    // waking and cannot provide its serial, address or battery. Query failures
    // affecting the entire slot snapshot were already rejected above.
    if (snapshot.size) {
        output = snapshot;
        return 0;
    }
    for (int error : snapshot.errors)
        if (error && !RetryableEnumerationError(error)) return error;
    for (size_t i = 0; i < snapshot.errors.size(); ++i) {
        if (snapshot.AddressPending(i)) continue;
        if (snapshot.errors[i]) return snapshot.errors[i];
    }
    output = snapshot;
    return 0;
}
}  // namespace vrx
