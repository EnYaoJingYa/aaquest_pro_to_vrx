#include "vrx_discovery.h"

namespace {
// Reading jsrequest before the SPI worker has an ACK consumes a zero
// word and returns this literal. It is not proof of failure or completion.
bool no_ack(const uint8_t* data, uint32_t size) {
    constexpr char empty[] = "no need to ack\n";
    if (!data || size != sizeof(empty)-1) return false;
    for (unsigned i = 0; i < size; ++i)
        if (data[i] != empty[i]) return false;
    return true;
}

// Only the response-requesting forms from libnordic_command.so. In the
// address command bit 0 selects the host, not the left controller.
int issue(VrxDiscovery& owner, VrxQuery query, uint32_t mask, VrxIdentityRequest& out) {
    auto& receiver = owner.receiver;
    const char* word = nullptr;
    switch (query) {
        case kReadBonds: word = "85000000\n"; break;
        case kReadLeft: word = "9b000002\n"; break;
        case kReadRight: word = "9b000004\n"; break;
        case kReadLeftSerial: word = "94000000\n"; break;
        case kReadRightSerial: word = "96000000\n"; break;
        default: return kBadArgument;
    }
    const auto result = vrx_begin_query(&receiver, receiver.request + 1, query, mask);
    if (result != kOk) return result;
    out.request = receiver.request;
    out.query = query;
    __builtin_memcpy_inline(out.text, word, 9);
    return kOk;
}

int advance(VrxDiscovery& owner, VrxIdentityRequest& next) {
    const auto& receiver = owner.receiver;
    for (unsigned n = 0; n < 2; ++n) {
        const unsigned c = owner.first ^ n;
        const auto& hand = receiver.hands[c];
        if (hand.pending) return issue(owner, c ? kReadRight : kReadLeft, 0, next);
        if (hand.confirmed && hand.last_confirmed == kBound && !receiver.serial[c][0])
            return issue(owner, c ? kReadRightSerial : kReadLeftSerial, 0, next);
    }
    return kOk;
}
}  // namespace

int vrx_discover(VrxDiscovery* owner, uint32_t mask, uint32_t first, VrxIdentityRequest* next) {
    if (!next) return kBadArgument;
    *next = {};
    if (!owner || first > 1 || !mask || mask > 3) return kBadArgument;
    if (owner->awaiting_late || owner->receiver.active != kNoQuery) return kBusy;
    if (owner->receiver.request > UINT64_MAX - 5) return kStaleInput;
    owner->first = first;
    return issue(*owner, kReadBonds, mask, *next);
}

int vrx_discover_reply(VrxDiscovery* owner, uint64_t request, VrxReadback source,
                       const uint8_t* reply, uint32_t size, VrxIdentityRequest* next) {
    if (!next) return kBadArgument;
    *next = {};
    if (!owner || !request) return kBadArgument;
    auto& receiver = owner->receiver;
    if (owner->awaiting_late || receiver.request != request || !receiver.active) return kStaleInput;
    if (source == kFreshReply && no_ack(reply, size)) return kNoSample;
    // Do not consume an untagged ACK from a different request on timeout.
    // Keep the original state for validation of a possible late response.
    VrxReceiver staged;
    __builtin_memcpy_inline(&staged, &receiver, sizeof(staged));
    int result = vrx_finish_query(&staged, request, source, reply, size);
    if (result != kOk) {
        owner->awaiting_late = 1;
        return result;
    }
    __builtin_memcpy_inline(&receiver, &staged, sizeof(staged));
    return advance(*owner, *next);
}

int vrx_discover_drain(VrxDiscovery* owner, uint64_t request, const uint8_t* reply, uint32_t size) {
    if (!owner || !request) return kBadArgument;
    auto& receiver = owner->receiver;
    if (!owner->awaiting_late || request != receiver.request || !receiver.active) return kStaleInput;
    if (no_ack(reply, size)) return kNoSample;
    VrxReceiver discarded;
    __builtin_memcpy_inline(&discarded, &receiver, sizeof(discarded));
    int result = vrx_finish_query(&discarded, request, kFreshReply, reply, size);
    if (result != kOk) return result;
    // A late reply releases the slot but provides no current identity.
    receiver.active = kNoQuery;
    owner->awaiting_late = 0;
    return kOk;
}

int vrx_inventory(const VrxDiscovery* owner, VrxInventory* out) {
    if (!out) return kBadArgument;
    __builtin_memset_inline(out, 0, sizeof(*out));
    if (!owner) return kBadArgument;
    const auto& receiver = owner->receiver;
    for (unsigned c = 0; c < 2; ++c) {
        const auto& hand = receiver.hands[c];
        if (!hand.request || !hand.confirmed || hand.pending || hand.side != vrx_nordic_side(c)) continue;
        if (hand.last_confirmed == kBound) {
            if (vrx_paired_identity(&receiver, c, hand.request, &out->records[out->count]) != kOk) continue;
            ++out->count;
        } else if (hand.last_confirmed != kUnbound) {
            continue;
        }
        out->resolved_mask |= 1u << c;
    }
    return out->resolved_mask == 3 ? kOk : kUnconfirmedBinding;
}
