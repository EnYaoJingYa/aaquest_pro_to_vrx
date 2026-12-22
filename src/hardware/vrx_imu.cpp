#include "vrx_imu.h"

namespace {
constexpr uint64_t hz = 19200000;
constexpr uint64_t max_age_ns = 100000000;

bool valid(const VrxMotion& sample) {
    return sample.ticks && sample.received_ns && __builtin_isfinite(sample.axis[0])
        && __builtin_isfinite(sample.axis[1]) && __builtin_isfinite(sample.axis[2]);
}

uint64_t later(uint64_t a, uint64_t b) { return a > b ? a : b; }
}  // namespace

// A second consumer may join only while the physical capture still supplies
// measurements inside the same age limit used to admit gyro samples.
int vrx_imu_live(uint64_t now_ns, uint64_t previous_capture_ns, int failed) {
    return !failed && previous_capture_ns && now_ns >= previous_capture_ns &&
           now_ns - previous_capture_ns <= max_age_ns;
}

int vrx_pair_imu(const VrxImuPair* sample, VrxImuPacket* output) {
    if (!sample || !output) return -1;
    const auto& clock = sample->clock;
    const auto& a = sample->accel_before;
    const auto& b = sample->accel_after;
    const auto& g = sample->gyro;
    const auto& t = sample->temperature;
    if (!valid(a) || !valid(b) || !valid(g) || !valid(t)) return -2;
    if (clock.frequency != hz || !clock.before_ns || clock.after_ns < clock.before_ns ||
        clock.after_ns - clock.before_ns > 50000 || clock.ticks < b.ticks ||
        clock.ticks - g.ticks > hz * max_age_ns / 1000000000) return -3;
    if (!sample->max_gap_ticks || a.ticks > g.ticks || b.ticks < g.ticks ||
        b.ticks - a.ticks > sample->max_gap_ticks) return -4;
    if (!sample->max_temperature_ticks || t.ticks > g.ticks ||
        g.ticks - t.ticks > sample->max_temperature_ticks) return -5;

    // Use the same counter origin for the two axes. The host receipt is
    // separate and may follow acquisition by the bracketing interval.
    const uint64_t anchor = clock.before_ns + (clock.after_ns - clock.before_ns) / 2;
    const uint64_t age = ((clock.ticks - g.ticks) * 625 + 6) / 12;
    if (anchor <= age || anchor - age > g.received_ns) return -6;
    const uint64_t receipt = later(later(a.received_ns, b.received_ns), later(g.received_ns, t.received_ns));
    if (receipt > clock.after_ns) return -7;
    const double ratio = a.ticks == b.ticks ? 0.0 : double(g.ticks-a.ticks) / double(b.ticks-a.ticks);
    VrxImuPacket packet{anchor-age, anchor-age, receipt, 0, UINT64_MAX, t.axis[0], {}, {}, 0};
    // S1154 trinity sensor_orientation. Factory bias, scale and gyro
    // alignment belong to the calibration consumed by Quest, exactly once.
    constexpr unsigned index[] = {1, 0, 2};
    for (unsigned row = 0; row < 3; ++row) {
        const unsigned k = index[row];
        const float sign = row == 1 ? -1.0f : 1.0f;
        packet.acceleration[row] = sign * float(double(a.axis[k]) + ratio * (double(b.axis[k])-a.axis[k]));
        packet.angular_rate[row] = sign * g.axis[k];
    }
    *output = packet;
    return 0;
}
