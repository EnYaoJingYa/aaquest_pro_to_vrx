#include "vrx_observation.h"
#include <stddef.h>

static_assert(sizeof(VrxButtonData) == 80);
static_assert(offsetof(VrxButtonData, pressed) == 40 && offsetof(VrxButtonData, x) == 60);
static_assert(offsetof(VrxButtonData, squeeze) == 68 && offsetof(VrxButtonData, trigger) == 72);

int vrx_button_fields(const VrxHandStream* stream, const VrxHandFrame* frame,
                      const VrxReceiver* receiver, VrxButtonData* record) {
    if (!stream || !frame || !receiver || !record || stream->cursor.channel > 1) return kBadArgument;
    const auto channel = stream->cursor.channel;
    if (frame->control_status != kOk) return frame->control_status;
    const int status = vrx_validate_frame(stream, frame, receiver);
    if (status != kOk) return status;
    const auto& hand = stream->controls.hand;
    if (!hand.active || !frame->controls.edges.active || frame->controls.edges.cancel ||
        frame->observation.receiver_ns != hand.sample_ns ||
        frame->held_buttons != hand.delivered) return kStaleInput;
    const auto& axes = frame->controls;
    if (!(axes.x >= -1 && axes.x <= 1 && axes.y >= -1 && axes.y <= 1 &&
          axes.squeeze >= 0 && axes.squeeze <= 1 && axes.trigger >= 0 && axes.trigger <= 1))
        return kMalformedSample;
    const auto buttons = frame->held_buttons;
    const uint32_t allowed = kStick | (channel ? kSystem | kA | kB : kMenu | kX | kY);
    if (buttons & ~allowed) return kMalformedSample;
    // v74 trackingservice decodes the slot's system key, button 0, button 1
    // and thumbstick. It thresholds each pressure independently in the client.
    record->controller_id = frame->controller_id;
    record->pressed = ((buttons & (kSystem | kMenu)) ? 1u : 0u) |
                      ((buttons & (kA | kX)) ? 4u : 0u) |
                      ((buttons & (kB | kY)) ? 8u : 0u) |
                      ((buttons & kStick) ? 32u : 0u);
    // The S1154 producer supplies no evidence of capacitive contact.
    for (auto& field : record->contact) field = 0;
    record->x = axes.x;
    record->y = axes.y;
    record->squeeze = axes.squeeze;
    record->trigger = axes.trigger;
    record->padding = 0;
    return kOk;
}
