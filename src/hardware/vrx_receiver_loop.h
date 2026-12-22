#pragma once
#include "vrx_nordic_session.h"

namespace vrx {
// The receiver owns the sample clock. Device-specific conversion may only
// supply the channels whose calibration and timing are actually available.
struct ReceiverPayload {
    ButtonMetadata buttons{};
    HandImuData imu{};
    bool have_buttons = false;
    bool have_imu = false;
};

struct ReceiverEncoder {
    virtual ~ReceiverEncoder() = default;
    virtual void encode(unsigned channel, const VrxHandFrame& sample, ReceiverPayload& out) = 0;
};

struct HandReport {
    uint64_t opened = 0, detached = 0, samples = 0, early = 0, deferred = 0;
    uint64_t inputs = 0, inertial = 0, invalid = 0, missing_buttons = 0, missing_imu = 0;
    uint64_t queue_full = 0, wake_pending = 0, invalid_state = 0;
    uint64_t cancelled = 0;
    int error = kOk;
};

struct ReceiverReport {
    enum class End { cancelled, invalid, start_failed, clock_error, channels_failed, wait_error, control, suspended };
    End end = End::invalid;
    NordicSession::Result start = NordicSession::Result::no_inventory;
    NordicSession::Result stop = NordicSession::Result::ok;
    HandReport hands[2]{};
    uint64_t batches = 0, backlog_batches = 0, pending_flushes = 0;
    bool stopped = false;
    bool notifications_drained = false;
};
}  // namespace vrx
