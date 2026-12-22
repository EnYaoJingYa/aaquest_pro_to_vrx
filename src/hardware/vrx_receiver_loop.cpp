#include "vrx_pair_channel.h"
#include "vrx_receiver_clock.h"

#include <time.h>

namespace vrx {
namespace {
using End = ReceiverReport::End;

// Limit both cancellation latency and the time spent on one clock anchor.
// Give both hands one turn before draining a second sample from either.
constexpr unsigned rounds = 32;

void retire(NordicSession& owner, unsigned c, HandReport& stats, int error) {
    stats.error = error;
    if (const auto* stream = owner.stream(c)) {
        VrxEdges edges{};
        owner.retireHand(c, stream->cursor.session, edges);
        if (edges.cancel) ++stats.cancelled;
    }
}

// Returns true only if another record can be checked with this anchor.
bool consume(NordicSession& owner, unsigned c, const VrxReceiverClock& clock,
             ReceiverEncoder* encoder, HandReport& stats) {
    if (!owner.stream(c)) {
        const int result = owner.startHand(c, clock);
        if (result == kBusy) ++stats.deferred;
        else if (result == kOk) ++stats.opened;
        else stats.error = result;
        return false;
    }

    VrxHandFrame frame{};
    Delivery state{};
    const int result = owner.read(c, clock, frame, state);
    if (frame.controls.edges.cancel) ++stats.cancelled;
    if (result == kNoSample) return false;
    if (result == kBeforeStart) { ++stats.early; return true; }
    if (result == kBusy) { ++stats.deferred; return false; }
    if (result == kOldSession && !owner.stream(c)) {
        // A signed -1 in one ring closes that hand. Re-arm the empty
        // cursor while the radio is still listening, before its next IRQ.
        ++stats.detached;
        const int open = owner.startHand(c, clock);
        if (open == kOk) ++stats.opened;
        else if (open == kBusy) ++stats.deferred;
        else stats.error = open;
        return false;
    }
    if (result != kOk) {
        retire(owner, c, stats, result);
        return false;
    }
    ++stats.samples;
    if (state != Delivery::delivered && state != Delivery::unchanged) ++stats.invalid_state;
    ReceiverPayload payload{};
    // Link and battery already went to the catalog and state queues.
    // Missing calibration/timing must never be replaced by sample markers.
    if (encoder) encoder->encode(c, frame, payload);
    if (!payload.have_buttons) ++stats.missing_buttons;
    if (!payload.have_imu) ++stats.missing_imu;
    if (!payload.have_buttons && !payload.have_imu) return true;

    const StreamSample sample{frame.generation, frame.observation.receiver_ns,
                              payload.have_buttons ? &payload.buttons : nullptr,
                              payload.have_imu ? &payload.imu : nullptr};
    Dispatch sent{};
    const int rc = owner.publish(c, frame, sample, sent);
    if (rc != kOk) {
        retire(owner, c, stats, rc);
        return false;
    }
    stats.inputs += sent.input;
    stats.inertial += sent.imu;
    stats.invalid += sent.invalid;
    stats.queue_full += sent.full;
    stats.wake_pending += sent.pending;
    return true;
}
}  // namespace

ReceiverReport pairing::Channel::runReceiver(int stop_fd, uint64_t interval_ns, ReceiverEncoder* encoder) {
    ReceiverReport report;
    if (!session) return report;
    std::unique_lock running(session->runner, std::try_to_lock);
    if (!running || closed || session->pairing() || stop_fd < 0 || !interval_ns) return report;
    auto& owner = *session;
    const timespec immediate{};
    const timespec interval{time_t(interval_ns / 1000000000), long(interval_ns % 1000000000)};
    int initial;
    // Keep the notification readable if resume fails and control returns to idle.
    do { initial = wait(stop_fd, &immediate, false); } while (initial == -2);
    if (initial != 0) {
        shutdown();
        report.end = initial > 0 ? End::cancelled : End::wait_error;
        return report;
    }
    report.start = owner.resume();
    if (report.start != NordicSession::Result::ok) {
        report.end = End::start_failed;
        // Only these failures can have started the S1154 worker. Do not
        // stop a session belonging to an earlier caller on a busy result.
        if (report.start != NordicSession::Result::binding_mismatch &&
            report.start != NordicSession::Result::driver_error) return report;
    } else {
        unsigned active = 0;
        for (unsigned c = 0; c < 2; ++c)
            if (owner.receiver().hands[c].last_confirmed == kBound) active |= 1u << c;
        unsigned first = 0;
        while (active) {
            // Only a confirmed foreground change can request the SPI slot.
            // No command is sent until pause and a new inventory have completed.
            if (advance(0) == Result::waiting) {
                report.end = End::control;
                break;
            }
            VrxReceiverClock clock{};
            if (!vrx_sample_receiver_clock(clock)) { report.end = End::clock_error; break; }
            ++report.batches;
            unsigned pending = active;
            for (unsigned i = 0; pending && i < rounds; ++i) {
                for (unsigned order = 0; order < 2; ++order) {
                    const auto c = first ^ order;
                    if (!(pending & (1u << c))) continue;
                    auto& hand = report.hands[c];
                    // vrx_read_hand retires the cursor on a clock error.
                    // Save its bounds first to distinguish a forward suspend
                    // offset from invalid sampling or a backward jump.
                    const auto* previous = owner.stream(c);
                    const bool suspended = previous && clock.before_ns &&
                        clock.after_ns >= clock.before_ns && clock.boot_ns >= previous->cursor.last_boot_ns &&
                        clock.boot_ns > clock.after_ns &&
                        clock.boot_ns - clock.after_ns > previous->cursor.upper_ns;
                    if (!consume(owner, c, clock, encoder, hand)) pending &= ~(1u << c);
                    if (hand.error == kClockRange) {
                        report.end = suspended ? End::suspended : End::clock_error;
                        active = pending = 0;
                        break;
                    }
                    if (hand.error != kOk) active &= ~(1u << c);
                }
            }
            first ^= 1;
            if (!owner.clients.flush()) ++report.pending_flushes;
            if (!active) {
                if (report.end == End::invalid) report.end = End::channels_failed;
                break;
            }
            if (pending) ++report.backlog_batches;
            const int stop = wait(stop_fd, pending ? &immediate : &interval);
            if (stop == -2) continue;
            if (stop != 0) {
                shutdown();
                report.end = stop > 0 ? End::cancelled : End::wait_error;
                break;
            }
        }
    }
    VrxEdges edges[2]{};
    report.stop = owner.pause(edges);
    report.stopped = report.stop == NordicSession::Result::ok;
    for (unsigned c = 0; c < 2; ++c)
        if (edges[c].cancel) ++report.hands[c].cancelled;
    report.notifications_drained = owner.clients.flush();
    return report;
}
}  // namespace vrx
