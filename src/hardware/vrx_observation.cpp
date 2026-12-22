#include "vrx_observation.h"
#include "factory_geometry.h"

namespace {
constexpr uint32_t kWidth = 640;
constexpr uint32_t kHeight = 480;
constexpr uint32_t kRowBytes = 2 * kWidth / 4 * 5;
constexpr uint32_t kPlane = kWidth * kHeight;

bool disjoint(const void* a, uint64_t size_a, const void* b, uint64_t size_b) {
    const auto x = reinterpret_cast<uintptr_t>(a);
    const auto y = reinterpret_cast<uintptr_t>(b);
    return x < y ? y - x >= size_a : x - y >= size_b;
}

bool valid_stereo(const uint8_t* src, uint64_t bytes, uint32_t stride, uint32_t row_bytes,
                  uint8_t* first, uint8_t* second, uint64_t capacity) {
    const auto used = uint64_t(stride) * (kHeight - 1) + row_bytes;
    return src && first && second && stride >= row_bytes && bytes >= used && capacity >= kPlane &&
           disjoint(first, kPlane, second, kPlane) && disjoint(first, kPlane, src, used) &&
           disjoint(second, kPlane, src, used);
}

void unpack(const uint8_t* packed, uint8_t* y8) {
    // MIPI RAW10 stores four high bytes then the packed two low bits per pixel.
    for (uint32_t x = 0; x < kWidth; x += 4, packed += 5) {
        y8[x] = packed[0];
        y8[x+1] = packed[1];
        y8[x+2] = packed[2];
        y8[x+3] = packed[3];
    }
}
}  // namespace

int vrx_decode_controller_imu(const uint8_t* packet, uint32_t size, uint64_t receiver_tick,
                              VrxControllerSample* sample) {
    if (!sample) return kBadArgument;
    *sample = {};
    if (!packet || size != 26) return kBadArgument;
    // S1154 nordic_thread_main 0x7898..0x78c0 extracts bits 189..192.
    const uint32_t format = (packet[23] >> 5) | ((packet[24] & 1u) << 3);
    if (format > 1) return kUnknownImuFormat;
    // Preserve the exact binary32 coefficients in formatIMU for each variant.
    constexpr float accel_scale[] = {0x1.3fd0d0p-8f, 0x1.39999ap-7f};
    constexpr float gyro_scale[] = {0x1.4044f2p-9f, 0x1.16faf0p-9f};
    const auto axis = [packet](unsigned offset) {
        const int value = packet[offset] | (int(packet[offset + 1]) << 8);
        return float(value < 32768 ? value : value - 65536);
    };
    for (unsigned i = 0; i < 3; ++i) {
        sample->accel[i] = axis(8 + 2*i) * accel_scale[format];
        sample->gyro[i] = axis(14 + 2*i) * gyro_scale[format];
    }
    sample->format = format;
    sample->source_tag = packet[0];
    sample->receiver_tick = (receiver_tick & ~uint64_t(255)) | packet[1];
    return kOk;
}

int vrx_split_raw10(const uint8_t* src, uint64_t bytes, uint32_t stride,
                    uint8_t* first, uint8_t* second, uint64_t capacity_each) {
    if (!valid_stereo(src, bytes, stride, kRowBytes, first, second, capacity_each)) return kBadArgument;
    for (uint32_t row = 0; row < kHeight; ++row) {
        const auto* line = src + uint64_t(row) * stride;
        unpack(line, first + row * kWidth);
        unpack(line + kRowBytes / 2, second + row * kWidth);
    }
    return kOk;
}

int vrx_split_y8(const uint8_t* src, uint64_t bytes, uint32_t stride,
                 uint8_t* first, uint8_t* second, uint64_t capacity_each) {
    if (!valid_stereo(src, bytes, stride, 2*kWidth, first, second, capacity_each)) return kBadArgument;
    for (uint32_t row = 0; row < kHeight; ++row) {
        const auto* line = src + uint64_t(row) * stride;
        for (uint32_t x = 0; x < kWidth; ++x) {
            first[row*kWidth+x] = line[x];
            second[row*kWidth+x] = line[x+kWidth];
        }
    }
    return kOk;
}

int vrx_map_tick(const VrxClockWindow* clock, uint64_t session, uint64_t tick, uint64_t* ns) {
    if (!ns) return kBadArgument;
    *ns = 0;
    if (!clock || !session) return kBadArgument;
    if (clock->session != session) return kOldSession;
    const uint64_t mask = clock->counter_mask;
    if (!mask || (mask & (mask + 1)) || (clock->tick0 | clock->tick1 | tick) > mask ||
        clock->ns1 <= clock->ns0) return kBadArgument;
    // Only interpolate between two measured synchronization points. A gap
    // of half a counter period or more cannot resolve wrap versus reset.
    const uint64_t span = (clock->tick1 - clock->tick0) & mask;
    const uint64_t offset = (tick - clock->tick0) & mask;
    const uint64_t duration = clock->ns1 - clock->ns0;
    if (!span || span > mask/2 || offset > span) return kClockRange;
    // A nanosecond counter overflows a 64-bit product after only 4.295 s.
    // The result always fits since offset <= span. Avoid a compiler runtime
    // dependency for the rare long interval in this freestanding component.
    const __uint128_t product = __uint128_t(offset) * duration;
    uint64_t remainder = product >> 64;
    uint64_t scaled = uint64_t(product);
    if (!remainder) {
        scaled /= span;
    } else {
        // remainder < span <= UINT64_MAX/2, so the next bit fits.
        for (unsigned i = 0; i < 64; ++i) {
            remainder = (remainder << 1) | (scaled >> 63);
            scaled <<= 1;
            if (remainder >= span) {
                remainder -= span;
                scaled |= 1;
            }
        }
    }
    *ns = clock->ns0 + scaled;
    return kOk;
}

int vrx_acquire(VrxLease* lease, uint64_t session, uint64_t sequence, uint64_t acquired_ns,
                uint32_t readers) {
    if (!lease || !session || !sequence || !acquired_ns || !readers) return kBadArgument;
    if (lease->pending || lease->returning) return kBusy;
    if (session < lease->session || (session == lease->session && sequence <= lease->sequence))
        return kStaleInput;
    *lease = {session, sequence, acquired_ns, readers, 0};
    return kOk;
}

int vrx_release(VrxLease* lease, uint64_t session, uint64_t sequence, uint32_t reader,
                uint32_t* release_driver) {
    if (!release_driver) return kBadArgument;
    *release_driver = 0;
    if (!lease || !reader || (reader & (reader - 1))) return kBadArgument;
    if (lease->session != session || lease->sequence != sequence) return kOldSession;
    if (!(lease->pending & reader)) return kAlreadyReturned;
    lease->pending &= ~reader;
    if (!lease->pending) {
        lease->returning = 1;
        *release_driver = 1;
    }
    return kOk;
}

int vrx_returned(VrxLease* lease, uint64_t session, uint64_t sequence) {
    if (!lease) return kBadArgument;
    if (lease->session != session || lease->sequence != sequence) return kOldSession;
    if (!lease->returning) return kAlreadyReturned;
    lease->returning = 0;
    lease->acquired_ns = 0;
    return kOk;
}

int vrx_validate_cycle(const VrxCapture* frames, uint32_t count, uint64_t session,
                       uint64_t max_midpoint_skew_ns, VrxSide side, const VrxPulse* pulse,
                       uint64_t* common_overlap_ns) {
    if (!common_overlap_ns) return kBadArgument;
    *common_overlap_ns = 0;
    if (!frames || count != 4 || !session) return kBadArgument;
    const uint32_t purpose = frames[0].purpose;
    if (purpose != kEnvironment && purpose != kRing) return kBadArgument;
    if (purpose == kEnvironment && (pulse || side != kNoSide)) return kBadArgument;
    if (purpose == kRing && side != kLeft && side != kRight) return kBadArgument;
    uint64_t earliest = UINT64_MAX, latest = 0;
    uint64_t begin = 0, end = UINT64_MAX;
    uint32_t remaining = kGrayMask;
    for (int i = 0; i < 4; ++i) {
        const auto& f = frames[i];
        if (f.session != session) return kOldSession;
        if (f.camera >= 32 || !(remaining & (1u << f.camera))) return kCameraMismatch;
        remaining &= ~(1u << f.camera);
        if (f.end_ns <= f.start_ns) return kBadArgument;
        if (f.cycle != frames[0].cycle || f.purpose != purpose) return kUnsynchronized;
        const uint64_t midpoint = f.start_ns + (f.end_ns - f.start_ns) / 2;
        if (midpoint < earliest) earliest = midpoint;
        if (midpoint > latest) latest = midpoint;
        if (f.start_ns > begin) begin = f.start_ns;
        if (f.end_ns < end) end = f.end_ns;
    }
    if (latest - earliest > max_midpoint_skew_ns) return kUnsynchronized;
    if (end <= begin) return kUnsynchronized;
    if (purpose == kRing) {
        if (!pulse) return kNoSample;
        if (pulse->session != session) return kOldSession;
        if (pulse->side != side || pulse->cycle != frames[0].cycle) return kUnsynchronized;
        if (pulse->end_ns <= pulse->start_ns) return kBadArgument;
        if (pulse->start_ns > begin) begin = pulse->start_ns;
        if (pulse->end_ns < end) end = pulse->end_ns;
        if (end <= begin) return kNoPulseOverlap;
    }
    *common_overlap_ns = end - begin;
    return kOk;
}

namespace {
bool confirmed_for(const VrxBond* bond, uint32_t channel) {
    if (!bond || !bond->request || bond->pending || bond->confirmed != 1 ||
        bond->side == kNoSide || vrx_nordic_side(channel) != bond->side) return false;
    bool nonzero = false, nonbroadcast = false;
    for (auto b : bond->address) {
        nonzero |= b != 0;
        nonbroadcast |= b != 255;
    }
    if (bond->last_confirmed == kUnbound) return !nonzero;
    return bond->last_confirmed == kBound && nonzero && nonbroadcast;
}
}  // namespace

int vrx_update_hand(VrxHand* state, const VrxInput* input, const VrxBond* bond, VrxEdges* out) {
    if (!out) return kBadArgument;
    *out = {};
    if (!state || !input || !input->generation || !input->sample_ns) return kBadArgument;
    if (input->generation < state->generation ||
        (input->generation == state->generation && input->sample_ns <= state->sample_ns))
        return kStaleInput;
    const bool same_side = bond && bond->side != kNoSide && bond->side == vrx_nordic_side(input->channel);
    if (same_side && bond->request < state->binding_request) return kStaleInput;
    if (same_side) state->binding_request = bond->request;
    const bool confirmed = confirmed_for(bond, input->channel);
    const bool bound = confirmed && bond->last_confirmed == kBound;
    // A successful MAC read cannot identify packets already queued before
    // re-pairing. Cancel once, then require a newly opened receiver cursor.
    if (state->generation != input->generation) {
        state->retired = 0;
        for (auto& b : state->address) b = 0;
    }
    if (confirmed && !bound) state->retired = 1;
    if (bound && !state->retired) {
        bool known = false, changed = false;
        for (unsigned i = 0; i < 6; ++i) {
            known |= state->address[i] != 0;
            changed |= state->address[i] != bond->address[i];
        }
        if (known && changed) state->retired = 1;
        else if (!known)
            for (unsigned i = 0; i < 6; ++i) state->address[i] = bond->address[i];
    }
    const bool valid_state = input->online <= 1 && input->sleeping <= 1;
    const bool active = bound && !state->retired && valid_state && input->online && !input->sleeping;
    if (input->generation != state->generation || !active || !state->active) {
        out->cancel = state->delivered;
        state->delivered = 0;
        state->suppressed = active ? input->buttons : 0;
    }
    state->generation = input->generation;
    state->sample_ns = input->sample_ns;
    state->active = active;
    out->active = active;
    if (!confirmed) return kUnconfirmedBinding;
    if (bound && state->retired) return kOldSession;
    if (!valid_state) return kMalformedSample;
    if (active) {
        // Holding the activation key across packets must not select the focused icon.
        state->suppressed &= input->buttons;
        const uint32_t next = input->buttons & ~state->suppressed;
        out->down = next & ~state->delivered;
        out->up = state->delivered & ~next;
        state->delivered = next;
    }
    return kOk;
}

int vrx_controls(VrxControlState* state, const VrxNordicObservation* event, const VrxBond* bond,
                 uint32_t channel, uint64_t generation, VrxControls* out) {
    if (!out) return kBadArgument;
    *out = {};
    const VrxSide side = vrx_nordic_side(channel);
    if (!state || !event || !generation || !event->receiver_ns || side == kNoSide ||
        (state->owner != kNoSide && state->owner != side)) return kBadArgument;
    // ShadowCreatorDevice maps the four physical switches by handedness.
    // Trigger and squeeze are VALUE events. Touch never implies a press.
    const bool left = side == kLeft;
    const uint32_t raw = event->buttons;
    if (raw & ~15u) return kMalformedSample;
    const uint32_t keys = ((raw & 1) ? (left ? kMenu : kSystem) : 0u) |
                          ((raw & 2) ? (left ? kX : kB) : 0u) |
                          ((raw & 4) ? (left ? kY : kA) : 0u) |
                          ((raw & 8) ? kStick : 0u);
    const float* axes = event->analog;
    for (unsigned i = 0; i < 4; ++i) {
        // The S1154 HAL expands unsigned nibbles into floats. Reject values
        // outside the consumer range instead of generating a negative press.
        if (!(axes[i] >= 0.f && axes[i] <= (i < 2 ? 15.f : 10.f)) ||
            float(unsigned(axes[i])) != axes[i]) return kMalformedSample;
    }
    const bool activating = !state->hand.active || state->hand.generation != generation;
    const VrxInput input{generation, event->receiver_ns, keys, channel, 1, 0};
    const int status = vrx_update_hand(&state->hand, &input, bond, &out->edges);
    if (status != kOk || !out->edges.active) return status;
    state->owner = side;
    const auto stick = [](float raw_axis) {
        const float value = (raw_axis / 15.f - .5f) * 2.f;
        return __builtin_fabsf(value) < .1f ? 0.f : value;
    };
    out->x = stick(axes[0]);
    out->y = stick(axes[1]);
    const uint32_t held = (axes[2] < 10.f ? 1u : 0u) | (axes[3] < 10.f ? 2u : 0u);
    if (activating) state->blocked_axes = held;
    state->blocked_axes &= held;
    if (!(state->blocked_axes & 1u)) out->squeeze = (10.f - axes[2]) / 10.f;
    if (!(state->blocked_axes & 2u)) out->trigger = (10.f - axes[3]) / 10.f;
    return kOk;
}

const VrxLed* vrx_nordic_leds(uint32_t channel, const VrxBond* bond, uint32_t* count) {
    if (!count) return nullptr;
    *count = 0;
    if (!confirmed_for(bond, channel) || bond->last_confirmed != kBound) return nullptr;
    *count = kNumLeds;
    return bond->side == kLeft ? kLeftLeds : kRightLeds;
}

uint32_t vrx_quest_hand_flags(uint32_t channel, const VrxBond* bond) {
    // v74 ControllerGlue::assignSlot assigns Right=0 and Left=1. The Nordic
    // rings have the opposite order. No hand information on missing identity.
    if (!confirmed_for(bond, channel) || bond->last_confirmed != kBound) return 0;
    return (1u << 6) | (bond->side == kLeft ? 1u << 5 : 1u << 4);
}

uint64_t vrx_controller_id(uint32_t channel, const VrxBond* bond) {
    if (!confirmed_for(bond, channel) || bond->last_confirmed != kBound) return 0;
    // Preserve the number shown by S1154. Do not include a transient ring
    // number or generation, and never read past the six address bytes.
    uint64_t id = 0;
    for (auto byte : bond->address) id = (id << 8) | byte;
    return id;
}

int vrx_start_hand(VrxHandStream* stream, const void* mapping, uint64_t bytes, uint32_t channel,
                   uint64_t generation, const VrxReceiver* receiver, const VrxReceiverClock* clock) {
    if (!stream || !receiver || channel > 1 || !generation) return kBadArgument;
    auto& controls = stream->controls;
    if (controls.owner != kNoSide && controls.owner != vrx_nordic_side(channel)) return kBadArgument;
    if (stream->cursor.session) return kBusy;
    const auto& bond = receiver->hands[channel];
    if (generation <= controls.hand.generation ||
        bond.request < controls.hand.binding_request) return kStaleInput;
    if (!confirmed_for(&bond, channel) || bond.last_confirmed != kBound) return kUnconfirmedBinding;
    const int rc = vrx_open_nordic(mapping, bytes, generation, channel, &stream->cursor, clock);
    if (rc != kOk) return rc;
    controls = {};
    controls.owner = bond.side;
    controls.hand.generation = generation;
    controls.hand.binding_request = bond.request;
    for (unsigned i = 0; i < 6; ++i) controls.hand.address[i] = bond.address[i];
    return kOk;
}

int vrx_stop_hand(VrxHandStream* stream, uint64_t generation, VrxEdges* edges) {
    if (!edges) return kBadArgument;
    *edges = {};
    if (!stream || !generation) return kBadArgument;
    if (stream->cursor.session != generation) return kOldSession;
    auto& hand = stream->controls.hand;
    edges->cancel = hand.delivered;
    hand.delivered = 0;
    hand.active = 0;
    hand.retired = 1;
    stream->cursor.session = 0;
    return kOk;
}

int vrx_read_hand(VrxHandStream* stream, const void* mapping, uint64_t bytes, uint64_t generation,
                  const VrxReceiver* receiver, VrxHandFrame* out, const VrxReceiverClock* clock) {
    if (!out) return kBadArgument;
    *out = {};
    if (!stream || !generation || !receiver || stream->cursor.channel > 1) return kBadArgument;
    if (stream->cursor.session != generation) return kOldSession;
    const unsigned channel = stream->cursor.channel;
    auto& hand = stream->controls.hand;
    const auto& bond = receiver->hands[channel];
    if (bond.request < hand.binding_request) return kStaleInput;
    hand.binding_request = bond.request;
    // A disconnect can be the last producer update. Never wait for a new
    // event to cancel an action held across a disconnect or rebind.
    int rc = kOk;
    if (!confirmed_for(&bond, channel)) rc = kUnconfirmedBinding;
    else if (bond.last_confirmed != kBound) rc = kOldSession;
    else {
        for (unsigned i = 0; i < 6; ++i)
            if (hand.address[i] != bond.address[i]) rc = kOldSession;
    }
    if (rc == kOk)
        rc = vrx_next_nordic(mapping, bytes, generation, &stream->cursor, &out->observation, clock);
    if (rc == kNoSample || rc == kBusy || rc == kBeforeStart) return rc;
    if (rc != kOk) {
        vrx_stop_hand(stream, generation, &out->controls.edges);
        return rc;
    }
    out->quest_hand_flags = vrx_quest_hand_flags(channel, &bond);
    out->controller_id = vrx_controller_id(channel, &bond);
    out->generation = generation;
    out->control_status = vrx_controls(&stream->controls, &out->observation, &bond,
                                       channel, generation, &out->controls);
    if (out->control_status != kOk) {
        // Invalid pressure must not terminate the inertial stream or generate
        // a release click. Re-arm switches and axes on the next valid event.
        out->controls.edges.cancel = hand.delivered;
        hand.delivered = 0;
        hand.active = 0;
    }
    out->held_buttons = hand.delivered;
    return kOk;
}
