#pragma once
#include <array>
#include <cerrno>
#include <cstdint>

namespace vrx {
// The 1154 rings advance at about 976.7 us. Once both sensors have
// arrived, target the next publication rather than sleeping a full ms
// from the end of processing. Use a bounded probe for a late sibling.
constexpr uint64_t DirectPollDelayNs(uint64_t gyro, uint64_t accel, uint64_t now) {
    constexpr uint64_t period = 976'563;
    constexpr uint64_t probe = period / 4;
    if (!gyro || !accel || gyro > now || accel > now) return probe;
    const auto oldest = gyro < accel ? gyro : accel;
    const auto age = now - oldest;
    if (age >= period || period - age < probe) return probe;
    return period - age;
}

// Lenovo direct channels sometimes deliver the first few events as a burst.
// Judge a complete recent window on each sensor, never synthesize samples.
class StartupRate {
    static constexpr unsigned window = 24;
    std::array<uint64_t, window> captures_{};
    unsigned count_ = 0;
public:
    constexpr bool Observe(uint64_t ns) {
        if (count_ && ns <= Last()) return false;
        captures_[count_++ % window] = ns;
        return true;
    }
    constexpr uint64_t Last() const {
        return count_ ? captures_[(count_ - 1) % window] : 0;
    }
    constexpr uint64_t Period() const {
        const unsigned n = count_ < window ? count_ : window;
        return n < 2 ? 0 : (Last() - captures_[(count_ - n) % window]) / (n - 1);
    }
    constexpr bool Slow() const { return count_ >= 6 && Period() >= 10'000'000; }
    constexpr bool Native() const {
        return count_ >= window && Period() >= 900'000 && Period() <= 1'100'000;
    }
    constexpr bool ReadyWith(const StartupRate& other) const {
        const auto a = Last(), b = other.Last();
        return Native() && other.Native() && (a > b ? a - b : b - a) <= 2'200'000;
    }
};

// Keep the real FMQ subscription across an Android direct-report rate
// transition. A gap invalidates interpolation even if the counter advances.
class ImuContinuity {
    std::array<uint64_t, 2> last_{};
public:
    // Check the source counters independently. The FMQ may be full even
    // while both physical channels continue to produce fresh observations.
    constexpr unsigned QuietChannels(uint64_t start, uint64_t now) const {
        constexpr uint64_t limit = 250'000'000ULL;
        unsigned mask = 0;
        for (unsigned i = 0; i < 2; ++i) {
            const auto sample = last_[i] > start ? last_[i] : start;
            if (start && now >= sample && now - sample >= limit) mask |= 1u << i;
        }
        return mask;
    }
    struct Timing {
        unsigned gyros{}, gaps{}, late{}, pairs{}, late_pairs{};
        uint64_t max_pair_ns{};
        constexpr void Pair(uint64_t capture, uint64_t arrival) {
            const auto delay = arrival - capture;
            ++pairs;
            late_pairs += delay > 3'500'000;
            if (delay > max_pair_ns) max_pair_ns = delay;
        }
    } timing{};

    constexpr int Check(bool gyro, uint64_t ns) {
        auto& previous = last_[gyro ? 0 : 1];
        if (!ns || ns <= previous) return -ESTALE;
        if (previous && ns - previous >= 10'000'000) return -ERANGE;
        previous = ns;
        return 0;
    }
    constexpr int Observe(bool gyro, uint64_t ns, uint64_t arrival) {
        if (arrival < ns) return -ESTALE;
        const auto previous = last_[0];
        const auto result = Check(gyro, ns);
        if (result || !gyro) return result;
        ++timing.gyros;
        timing.gaps += previous && ns - previous > 1'464'844;
        timing.late += arrival - ns > 3'500'000;
        return 0;
    }
    static constexpr bool Recoverable(int error) {
        return error == -ESTALE || error == -ERANGE || error == -ETIMEDOUT ||
               error == -EOVERFLOW;
    }
    static constexpr bool RetryStartup(int status, unsigned attempts, int64_t elapsed_ms) {
        // Reserve 250 ms for the next native rate window and 50 ms for backoff.
        return Recoverable(status) && attempts < 5 && elapsed_ms >= 0 && elapsed_ms <= 900;
    }
};
}  // namespace vrx
