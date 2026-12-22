#include "vrx_nordic_session.h"

namespace vrx {
namespace {
using IO = IdentityPort::Result;
using ResultCode = NordicSession::PairResult;

// S1154 JoystickInterfaceManager.handleBind and handleUnbind.
constexpr uint64_t kPollNs = 500'000'000;

struct Command {
    const char* word[2];
    const char* reply;
};

// Raw command arguments are channel numbers, not the bond mask, MAC
// selector or optical geometry index. No caller-supplied payload.
constexpr Command kBind{{"83000000\n", "83000001\n"}, "requestType:3 ack:1\n"};
constexpr Command kForget{{"84000000\n", "84000001\n"}, "requestType:4 ack:1\n"};
constexpr Command kClose{{"99000000\n", "99000001\n"}, "requestType:25 ack:1\n"};

bool matches(const uint8_t* data, int bytes, const char* expected) {
    return bytes > 0 && size_t(bytes) == __builtin_strlen(expected) &&
           !__builtin_memcmp(data, expected, bytes);
}

unsigned channel(NordicSession::QuestSlot slot) {
    switch (slot) {
        case NordicSession::QuestSlot::right: return 1;
        case NordicSession::QuestSlot::left: return 0;
    }
    return 2;  // rejected before any port access
}

ResultCode failure(IO result) {
    if (result == IO::io_error) return ResultCode::io_error;
    if (result == IO::timed_out || result == IO::late_discarded) return ResultCode::timed_out;
    return ResultCode::bad_reply;
}
}  // namespace

bool NordicSession::accepts(const PairRequest& request) {
    // A channel-only bind must not weaken an address or serial filter.
    return channel(request.slot) < 2 && request.timeout_ms > 0 && request.timeout_ms <= INT32_MAX &&
           request.address == -1 && !request.serial_bytes && (request.model == -1 || request.model == 1);
}

NordicSession::PairResult NordicSession::beginPair(const PairRequest& request, uint64_t token,
                                                   uint64_t now, uint64_t query_ns) {
    const uint64_t requested = uint64_t(request.timeout_ms) * 1'000'000;
    return prepareForeground(request, 0, token, now, query_ns,
                             requested < kPairWindowNs ? requested : kPairWindowNs);
}

NordicSession::PairResult NordicSession::forget(QuestSlot slot, uint64_t id, uint64_t token,
                                                 uint64_t now, uint64_t query_ns) {
    if (!id) return PairResult::invalid;
    return prepareForeground({slot}, id, token, now, query_ns, kPairWindowNs);
}

NordicSession::PairResult NordicSession::prepareForeground(const PairRequest& request, uint64_t expected,
                                                            uint64_t token, uint64_t now,
                                                            uint64_t query_ns, uint64_t window_ns) {
    if (!window_ns || window_ns > kPairWindowNs || (!expected && !accepts(request))) return PairResult::invalid;
    const unsigned c = channel(request.slot);
    if (c > 1 || !token || !query_ns || query_ns > kPairWindowNs) return PairResult::invalid;
    if (started || pairing() || port->occupied()) return PairResult::busy;
    if (token <= pair.token) return PairResult::stale;
    if (!verified) return PairResult::no_inventory;
    const auto& r = receiver();
    if (expected && vrx_controller_id(c, &r.hands[c]) != expected) return PairResult::changed;
    if (!management.begin(token, now, expected, window_ns)) return PairResult::busy;
    pair = {};
    pair.channel = c;
    pair.token = token;
    pair.last = pair.started = now;
    pair.budget = query_ns;
    pair.window = window_ns;
    pair.expected = expected;
    pair.forgetting = expected != 0;
    if (expected) __builtin_memcpy(pair.serial, r.serial[c], sizeof(pair.serial));
    verified = false;
    catalog()->hold(1u << c);
    return scanPair(PairStep::preflight);
}

NordicSession::PairResult NordicSession::finishPair(PairResult result) {
    if ((result == PairResult::paired || result == PairResult::wake ||
         result == PairResult::forgotten || result == PairResult::cancelled) &&
        port->reconcile(1u << pair.channel) != IO::complete) result = PairResult::bad_reply;
    if (result == PairResult::paired) {
        const auto& r = receiver();
        const auto c = pair.channel;
        VrxPairedControllerInfo record{};
        if (vrx_paired_identity(&r, c, r.hands[c].request, &record) != kOk ||
            record.controller_id != pair.expected ||
            __builtin_memcmp(r.serial[c], pair.serial, sizeof(pair.serial))) {
            result = PairResult::changed;
            management.clear();
        } else {
            management.publish(record, pair.last);
        }
    } else if (result == PairResult::forgotten) {
        management.removed(pair.last);
    } else {
        management.clear();
    }
    pair.step = PairStep::idle;
    verified = result == PairResult::paired || result == PairResult::wake ||
               result == PairResult::forgotten || result == PairResult::cancelled;
    return result;
}

NordicSession::PairResult NordicSession::scanPair(PairStep step) {
    pair.step = step;
    const auto result = port->begin(1u << pair.channel, pair.channel, pair.last, pair.budget);
    if (result == IO::waiting) return PairResult::waiting;
    if (!port->occupied()) return finishPair(failure(result));
    pair.outcome = failure(result);
    return pair.outcome;
}

NordicSession::PairResult NordicSession::sendPair(PairStep step, pairing::CommandGate* gate) {
    const auto check = port->emptySlot();
    if (check != IO::complete) return finishPair(failure(check));
    if (gate && !gate->commit(step == PairStep::remove)) return finishPair(PairResult::cancelled);
    const auto& cmd = step == PairStep::open ? kBind : step == PairStep::remove ? kForget : kClose;
    pair.step = step;
    pair.sent = pair.last;
    if (port->submit(cmd.word[pair.channel]) != IO::waiting) {
        // An uncertain write still owns the reply slot. Never retry it.
        pair.outcome = PairResult::io_error;
        return pair.outcome;
    }
    return PairResult::waiting;
}

NordicSession::PairResult NordicSession::pollPair(uint64_t token, uint64_t now, bool cancel) {
    return pollForeground(token, now, cancel, nullptr);
}

NordicSession::PairResult NordicSession::pollForeground(uint64_t token, uint64_t now, bool cancel,
                                                        pairing::CommandGate* gate) {
    if (!pairing() || token != pair.token) return PairResult::stale;
    if (now < pair.last) return PairResult::invalid;
    pair.last = now;
    const auto step = pair.step;
    const bool removing = pair.forgetting;
    if (pair.outcome == PairResult::waiting || pair.outcome == PairResult::paired) {
        if (now - pair.started >= pair.window) pair.outcome = PairResult::timed_out;
        else if ((cancel || !management.attached()) && (!removing || step == PairStep::preflight))
            pair.outcome = PairResult::cancelled;
    }
    const auto pending = PairResult::waiting;
    if (step == PairStep::interval) {
        if (pair.outcome != pending)
            return removing ? finishPair(pair.outcome) : sendPair(PairStep::close);
        if (now - pair.sent < kPollNs) return pending;
        return scanPair(PairStep::readback);
    }
    if (step == PairStep::open || step == PairStep::remove || step == PairStep::close) {
        const auto& cmd = step == PairStep::open ? kBind : step == PairStep::remove ? kForget : kClose;
        uint8_t reply[40];
        const int n = port->readSlot(reply);
        // The kernel prints the opcode and ACK bit only. Even a matching
        // response has no channel or identity. Drain it before any new IO.
        const bool expired = now - pair.sent >= pair.budget;
        if (expired && pair.outcome != PairResult::io_error && pair.outcome != PairResult::bad_reply)
            pair.outcome = PairResult::timed_out;
        if (!matches(reply, n, cmd.reply)) {
            if (matches(reply, n, "no need to ack\n")) return expired ? pair.outcome : pending;
            pair.outcome = n < 0 ? PairResult::io_error : PairResult::bad_reply;
            return pair.outcome;
        }
        if (step == PairStep::close) return scanPair(PairStep::final_scan);
        if (step == PairStep::open && pair.outcome != pending) return sendPair(PairStep::close);
        if (step == PairStep::remove && pair.outcome != pending) return finishPair(pair.outcome);
        pair.step = PairStep::interval;
        pair.sent = now;
        return pending;
    }

    const auto result = port->poll(now);
    if (result == IO::waiting) return pending;
    if (result != IO::complete) {
        if (result != IO::late_discarded) pair.outcome = failure(result);
        if (port->occupied()) return pair.outcome;  // drain on subsequent polls
        if (step == PairStep::readback && !removing) return sendPair(PairStep::close);
        return finishPair(pair.outcome);
    }

    const unsigned c = pair.channel;
    const auto& r = receiver();
    const auto id = vrx_controller_id(c, &r.hands[c]);
    const bool same = id == pair.expected &&
                      !__builtin_memcmp(pair.serial, r.serial[c], sizeof(pair.serial));
    if (step == PairStep::preflight) {
        if (pair.outcome != pending) return finishPair(pair.outcome);
        if (!removing && id) return finishPair(PairResult::wake);
        if (removing && !same) return finishPair(PairResult::changed);
        // Preflight can span multiple reads. Never open a pairing window
        // or remove a controller for an abandoned foreground request.
        if (!management.attached()) return finishPair(PairResult::cancelled);
        return sendPair(removing ? PairStep::remove : PairStep::open, gate);
    }
    if (step == PairStep::final_scan) {
        if (pair.outcome == PairResult::paired && !same) return finishPair(PairResult::changed);
        return finishPair(pair.outcome);
    }
    if (removing) {
        if (pair.outcome != pending) return finishPair(pair.outcome);
        if (!id) return finishPair(PairResult::forgotten);
        if (!same) return finishPair(PairResult::changed);
    } else {
        if (pair.outcome != pending) return sendPair(PairStep::close);
        if (id) {
            pair.expected = id;
            __builtin_memcpy(pair.serial, r.serial[c], sizeof(pair.serial));
            pair.outcome = PairResult::paired;
            return sendPair(PairStep::close);
        }
    }
    pair.step = PairStep::interval;
    pair.sent = now;
    return pending;
}
}  // namespace vrx
