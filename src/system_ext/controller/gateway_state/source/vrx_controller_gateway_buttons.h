#pragma once

#include "vrx_controller_buttons.h"
#include "vrx_controller_pose_input.h"

namespace vrx {

struct GatewayButtonState {
    ControllerButtons controls{};
    uint64_t address = 0;
    int64_t last_event_ns = 0;
    uint64_t trigger_event_ns = 0;
    uint64_t neutral_since_ns = 0;
    uint64_t last_radio_ns = 0;
    uint64_t released_through_ns = 0;

    // An optical tracking gap alone must not cancel a held trigger.
    // Only consecutive, newer Nordic levels may repair a missed release.
    bool ReconcileTrigger(uint64_t stamp, float level) {
        if (!stamp || stamp <= last_radio_ns) return false;
        if (stamp - last_radio_ns > 10'000'000) neutral_since_ns = 0;
        last_radio_ns = stamp;
        if (level != 0 || stamp <= trigger_event_ns) {
            neutral_since_ns = 0;
            return false;
        }
        if (!neutral_since_ns) neutral_since_ns = stamp;
        if (stamp - neutral_since_ns < 20'000'000) return false;
        released_through_ns = stamp;
        if (!controls.trigger) return false;
        controls.trigger = 0;
        return true;
    }

    bool Active(uint64_t current) const {
        return current && address == current && last_event_ns > 0;
    }
};

// Never replay a backlog of old clicks after FMQ backpressure. Keep the latest
// level per subscriber and hand, including the final release with no successor.
struct PendingButtons {
    ControllerButtonPacket packet{};
    bool queued = false;

    void Save(const ControllerButtonPacket& value) {
        packet = value;
        queued = true;
    }

    bool Ready(uint64_t current) const {
        // A final neutral state may be delivered to a departing address.
        return queued && (packet.address == current || packet.controls == ControllerButtons{});
    }
};

inline void AssignButtonBit(uint32_t& mask, uint32_t bit, bool enabled) {
    if (enabled) mask |= bit;
    else mask &= ~bit;
}

// Apply one deduplicated event from the installed VRX IInputHost event ring.
// This mapping is derived from ShadowCreatorDevice.javaUpdateEvent_Oculus and
// the existing verified EncodeButtons bit correspondence.
inline int ApplyControllerGatewayEvent(const ControllerGatewayEvent& event,
                                       GatewayButtonState& state) {
    if (event.hand > 1 || !KnownVrxControl(event.identifier, event.component)
            || event.factory_timestamp < state.last_event_ns)
        return -EINVAL;
    ControllerButtons next = state.controls;
    if (event.component == 5) {
        if (event.identifier != 2 || event.value < -1 || event.value > 1
                || event.y < -1 || event.y > 1) return -ERANGE;
        next.x = event.value;
        next.y = event.y;
    } else {
        if (event.component == 4) {
            if (!std::isfinite(event.value)) return -EINVAL;
            // ShadowCreatorDevice.javaUpdateEvent_Oculus emits
            // (10 - raw) / 10, which is negative for raw 11..15. The direct
            // v74 encoder clamps that relaxed range to zero.
            const float pressure = event.value <= 0 ? 0 :
                    (event.value >= 1 ? 1 : event.value);
            if (event.identifier == 4) {
                if (event.factory_timestamp <= 0) return -EINVAL;
                const uint64_t stamp = static_cast<uint64_t>(event.factory_timestamp);
                if (stamp <= state.released_through_ns && VrxTriggerPressure(pressure)) return -ESTALE;
                state.trigger_event_ns = stamp;
                state.neutral_since_ns = 0;
                next.trigger = VrxTriggerPressure(pressure);
            }
            else if (event.identifier == 33) next.squeeze = pressure;
            else return -EINVAL;
        } else {
            const bool enabled = event.value != 0;
            auto& primary = event.component == 1 ? next.clicks : next.touches;
            auto& alternate = event.component == 1 ? next.clicks : next.touches_alt;
            if (event.identifier == 2) {
                AssignButtonBit(primary, 0x20u, enabled);
                AssignButtonBit(alternate, 0x20u, enabled);
            } else if (event.identifier == 8 || event.identifier == 29) {
                if (event.component != 1) return -EINVAL;
                AssignButtonBit(primary, 0x01u, enabled);
            } else if (event.identifier == 4) {
                if (event.component != 2) return -EINVAL;
                AssignButtonBit(primary, 0x10u, enabled);
                AssignButtonBit(alternate, 0x10u, enabled);
            } else {
                uint32_t bit = 0;
                if (event.identifier == 19 && event.hand == 0) bit = 0x04u; // X
                else if (event.identifier == 20 && event.hand == 0) bit = 0x08u; // Y
                else if (event.identifier == 17 && event.hand == 1) bit = 0x04u; // A
                else if (event.identifier == 18 && event.hand == 1) bit = 0x08u; // B
                else return -EINVAL;
                AssignButtonBit(primary, bit, enabled);
                if (event.component == 2) AssignButtonBit(alternate, bit, enabled);
            }
        }
    }
    state.controls = next;
    state.last_event_ns = event.factory_timestamp;
    return 0;
}

} // namespace vrx
