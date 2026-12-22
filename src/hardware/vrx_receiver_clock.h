#pragma once

#include "vrx_observation.h"
#include <time.h>

// Read once for both hands. Return an error instead of substituting a
// wall-clock value when one of the clock reads fails.
inline bool vrx_sample_receiver_clock(VrxReceiverClock& out) {
    timespec a{}, b{}, c{};
    if (clock_gettime(CLOCK_MONOTONIC, &a) || clock_gettime(CLOCK_BOOTTIME, &b) ||
        clock_gettime(CLOCK_MONOTONIC, &c)) return false;
    const auto ns = [](timespec t) { return uint64_t(t.tv_sec)*1000000000 + t.tv_nsec; };
    out = {ns(a), ns(b), ns(c)};
    return true;
}
