#include "vrx_observation.h"
#include <stddef.h>

static_assert(sizeof(VrxPairedControllerInfo) == 0x310);
static_assert(offsetof(VrxPairedControllerInfo, controller_id) == 8);
static_assert(offsetof(VrxPairedControllerInfo, connected) == 0x10);
static_assert(offsetof(VrxPairedControllerInfo, battery_percent) == 0x14);
static_assert(offsetof(VrxPairedControllerInfo, serial) == 0x18);
static_assert(offsetof(VrxPairedControllerInfo, capabilities) == 0x128);

namespace {
// S1154 jsrequest_show consumes the whole ACK word, including both sides.
// The command owner must not perform separate status reads for the two hands.
constexpr char kBondTag[] = "left/right joyStick bond state:";
constexpr uint32_t kTagSize = sizeof(kBondTag) - 1;

int digit(uint8_t c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

void clear_serial(VrxReceiver& receiver, unsigned channel) {
    for (char& c : receiver.serial[channel]) c = 0;
}

int serial_reply(VrxReceiver& receiver, unsigned channel, const uint8_t* reply, uint32_t length) {
    // S1154 get_serial_from_buffer copies 13 bytes before the final newline.
    if (length != 17 || reply[0] != (channel ? 'R' : 'L') || reply[1] != 'S' ||
        reply[2] != 'N' || reply[3] != ':') return kMalformedSample;
    if (!vrx_controller_id(channel, &receiver.hands[channel])) return kUnconfirmedBinding;
    bool nonzero = false, distinct = false;
    for (unsigned i = 0; i < 13; ++i) {
        const auto c = reply[i+4];
        if (c < 0x21 || c > 0x7e || c == ':') return kMalformedSample;
        nonzero |= c != '0';
        distinct |= c != receiver.serial[1-channel][i];
    }
    if (!nonzero || !distinct) return kMalformedSample;
    for (unsigned i = 0; i < 13; ++i) receiver.serial[channel][i] = reply[i+4];
    receiver.serial[channel][13] = 0;
    return kOk;
}

int status_reply(VrxReceiver& receiver, const uint8_t* reply, uint32_t length) {
    if (length != kTagSize + 3) return kMalformedSample;
    for (uint32_t i = 0; i < kTagSize; ++i)
        if (reply[i] != kBondTag[i]) return kMalformedSample;
    const auto* fields = reply + kTagSize;
    if (fields[1] != ':' || (fields[0] != '0' && fields[0] != '1') ||
        (fields[2] != '0' && fields[2] != '1')) return kMalformedSample;

    for (unsigned i = 0; i < 2; ++i) {
        auto& hand = receiver.hands[i];
        const auto current = fields[i*2] == '1' ? kBound : kUnbound;
        // A targeted refresh must not suspend the other controller when its
        // reported state is unchanged. A genuine change invalidates the old ID.
        if (!(receiver.refresh_mask & (1u << i)) && hand.last_confirmed == current) continue;
        clear_serial(receiver, i);
        hand = {receiver.request, vrx_nordic_side(i), current, current == kBound,
                current == kUnbound, {}};
    }
    return kOk;
}

int address_reply(VrxReceiver& receiver, unsigned channel, const uint8_t* reply, uint32_t length) {
    if (length != 17 || reply[0] != (channel ? 'R' : 'L') || reply[1] != 'M' ||
        reply[2] != 'A' || reply[3] != 'C' || reply[4] != ':') return kMalformedSample;
    auto& hand = receiver.hands[channel];
    const auto& other = receiver.hands[1-channel];
    uint8_t address[6];
    bool nonzero = false, nonbroadcast = false, different = false;
    for (unsigned i = 0; i < 6; ++i) {
        const int hi = digit(reply[5+2*i]), lo = digit(reply[6+2*i]);
        if (hi < 0 || lo < 0) return kMalformedSample;
        address[i] = (hi << 4) | lo;
        nonzero |= address[i] != 0;
        nonbroadcast |= address[i] != 255;
        different |= address[i] != other.address[i];
    }
    if (!nonzero || !nonbroadcast || (!different && other.confirmed)) return kMalformedSample;
    for (unsigned i = 0; i < 6; ++i) hand.address[i] = address[i];
    hand.pending = 0;
    hand.confirmed = 1;
    return kOk;
}
}  // namespace

int vrx_begin_query(VrxReceiver* state, uint64_t request, VrxQuery query, uint32_t refresh_mask) {
    if (!state || !request) return kBadArgument;
    if (state->active != kNoQuery) return kBusy;
    if (request <= state->request) return kStaleInput;
    if (query == kReadBonds) {
        if (!refresh_mask || refresh_mask > 3) return kBadArgument;
        for (unsigned i = 0; i < 2; ++i) {
            if (!(refresh_mask & (1u << i))) continue;
            auto& hand = state->hands[i];
            clear_serial(*state, i);
            hand = {request, vrx_nordic_side(i), hand.last_confirmed, 0, 0, {}};
        }
    } else if ((query == kReadLeftSerial || query == kReadRightSerial) && !refresh_mask) {
        const unsigned channel = query == kReadRightSerial;
        if (!vrx_controller_id(channel, &state->hands[channel])) return kUnconfirmedBinding;
        clear_serial(*state, channel);
    } else if ((query == kReadLeft || query == kReadRight) && !refresh_mask) {
        auto& hand = state->hands[query == kReadRight];
        if (!hand.pending || hand.last_confirmed != kBound || hand.confirmed) return kUnconfirmedBinding;
        hand.request = request;
    } else {
        return kBadArgument;
    }
    state->active = query;
    state->request = request;
    state->refresh_mask = refresh_mask;
    return kOk;
}

int vrx_finish_query(VrxReceiver* state, uint64_t request, VrxReadback source,
                     const uint8_t* reply, uint32_t size) {
    if (!state || !request) return kBadArgument;
    if (state->request != request || state->active == kNoQuery) return kStaleInput;
    const auto query = state->active;
    state->active = kNoQuery;
    if (source != kFreshReply) return kUnconfirmedBinding;
    if (!reply || !size) return kMalformedSample;
    if (reply[size-1] == '\n') --size;
    if (query == kReadBonds) return status_reply(*state, reply, size);
    if (query == kReadLeftSerial || query == kReadRightSerial)
        return serial_reply(*state, query == kReadRightSerial, reply, size);
    return address_reply(*state, query == kReadRight, reply, size);
}

int vrx_paired_identity(const VrxReceiver* state, uint32_t channel, uint64_t binding_request,
                        VrxPairedControllerInfo* out) {
    if (!out) return kBadArgument;
    // Clear padding and opaque fields on reuse without a libc dependency.
    __builtin_memset_inline(out, 0, sizeof(*out));
    if (!state || channel > 1 || !binding_request) return kBadArgument;
    const auto& bond = state->hands[channel];
    if (bond.request != binding_request) return kStaleInput;
    const auto id = vrx_controller_id(channel, &bond);
    const auto hand = vrx_quest_hand_flags(channel, &bond);
    const auto& serial = state->serial[channel];
    if (!id || !hand || !serial[0]) return kUnconfirmedBinding;
    uint32_t count = 0;
    if (!vrx_nordic_leds(channel, &bond, &count) || count != 14) return kUnconfirmedBinding;
    // Only serial_reply populates this field, after checking format and uniqueness.
    for (unsigned i = 0; i < 13; ++i)
        if (!serial[i]) return kMalformedSample;
    if (serial[13]) return kMalformedSample;
    constexpr uint32_t kJedi = 1;
    constexpr uint32_t kConstellation = 1u << 9;
    out->type = kJedi;
    out->controller_id = id;
    for (unsigned i = 0; i < 13; ++i) out->serial[i] = serial[i];
    out->capabilities = hand | kConstellation;
    return kOk;
}

int vrx_validate_frame(const VrxHandStream* stream, const VrxHandFrame* frame,
                       const VrxReceiver* receiver) {
    if (!stream || !frame || !receiver || stream->cursor.channel > 1) return kBadArgument;
    const auto& cursor = stream->cursor;
    const auto& hand = stream->controls.hand;
    const auto c = cursor.channel;
    const auto& bond = receiver->hands[c];
    if (!frame->generation || frame->generation != cursor.session ||
        frame->generation != hand.generation || hand.retired) return kOldSession;
    if (!hand.binding_request || hand.binding_request != bond.request || !receiver->serial[c][0] ||
        stream->controls.owner != vrx_nordic_side(c) || !frame->controller_id ||
        frame->controller_id != vrx_controller_id(c, &bond) ||
        frame->quest_hand_flags != vrx_quest_hand_flags(c, &bond)) return kUnconfirmedBinding;
    for (unsigned i = 0; i < 6; ++i)
        if (hand.address[i] != bond.address[i]) return kUnconfirmedBinding;
    if (!frame->observation.receiver_ns || cursor.last_tick <= cursor.offset_ns ||
        frame->observation.receiver_ns != cursor.last_tick - cursor.offset_ns) return kStaleInput;
    return kOk;
}

int vrx_paired_live(const VrxReceiver* state, const VrxHandStream* stream, const VrxHandFrame* frame,
                    uint32_t connected_mask, VrxPairedControllerInfo* out) {
    if (!out) return kBadArgument;
    if (!state || !stream || !frame || stream->cursor.channel > 1 || (connected_mask & ~0x11u)) {
        __builtin_memset_inline(out, 0, sizeof(*out));
        return kBadArgument;
    }
    const uint32_t channel = stream->cursor.channel;
    const auto& hand = stream->controls.hand;
    const int rc = vrx_paired_identity(state, channel, hand.binding_request, out);
    if (rc != kOk) return rc;
    if (!(connected_mask & (channel ? 0x10u : 1u))) return kOldSession;
    const int status = vrx_validate_frame(stream, frame, state);
    if (status != kOk) return status;
    // S1154 JoystickInterfaceManager divides by 10. CMS consumes percent.
    // An invalid gauge reading is not a disconnect. Do not publish on error.
    const uint32_t level = frame->observation.battery;
    if (level > 10) return kMalformedSample;
    out->battery_percent = float(level * 10);
    out->connected = 1;
    return kOk;
}
