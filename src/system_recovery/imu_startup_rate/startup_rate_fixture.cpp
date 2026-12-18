#include "vrx_imu_startup_rate.h"

#include <cstddef>
#include <cstdint>

// Freestanding fixture only: no Android service or sensor calls.
extern "C" void* memset(void* destination, int value, std::size_t count) {
    auto* cursor = static_cast<unsigned char*>(destination);
    for (std::size_t i = 0; i < count; ++i) cursor[i] = static_cast<unsigned char>(value);
    return destination;
}

extern "C" int VrxStartupRateFixture(const uint64_t* left, unsigned left_count,
                                     const uint64_t* right, unsigned right_count,
                                     uint64_t* output) {
    if (!left || !right || !output || left_count > 64 || right_count > 64) return -EINVAL;
    vrx::StartupRate a, b;
    unsigned rejected = 0;
    for (unsigned i = 0; i < left_count; ++i) rejected += !a.Observe(left[i]);
    for (unsigned i = 0; i < right_count; ++i) rejected += !b.Observe(right[i]);
    output[0] = a.Period();
    output[1] = b.Period();
    output[2] = static_cast<uint64_t>(a.Native()) | (static_cast<uint64_t>(b.Native()) << 1)
                | (static_cast<uint64_t>(a.Slow()) << 2) | (static_cast<uint64_t>(b.Slow()) << 3)
                | (static_cast<uint64_t>(a.ReadyWith(b)) << 4);
    output[3] = rejected;
    output[4] = a.Last();
    output[5] = b.Last();
    return 0;
}
