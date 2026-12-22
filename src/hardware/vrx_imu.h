#pragma once
#include <stdint.h>

// SSC emits hardware counter ticks. Receipt is sampled on CLOCK_MONOTONIC.
struct VrxMotion {
    uint64_t ticks;
    uint64_t received_ns;
    float axis[3];
};

struct VrxImuAnchor {
    uint64_t before_ns;
    uint64_t ticks;
    uint64_t after_ns;
    uint64_t frequency;
};

// v74 IImu synchronized FMQ element, including the original event metadata.
struct VrxImuPacket {
    uint64_t tracking_ns;
    uint64_t processing_ns;
    uint64_t received_ns;
    uint64_t flags;
    uint64_t frame_id;
    float temperature;
    float acceleration[3];
    float angular_rate[3];
    uint32_t reserved;
};
static_assert(sizeof(VrxImuPacket) == 72);
static_assert(__builtin_offsetof(VrxImuPacket, acceleration) == 44);
static_assert(__builtin_offsetof(VrxImuPacket, angular_rate) == 56);

struct VrxImuPair {
    VrxImuAnchor clock;
    VrxMotion accel_before;
    VrxMotion accel_after;
    VrxMotion gyro;
    VrxMotion temperature;
    uint64_t max_gap_ticks;
    uint64_t max_temperature_ticks;
};

extern "C" int vrx_pair_imu(const VrxImuPair* sample, VrxImuPacket* output);
extern "C" int vrx_imu_live(uint64_t now_ns, uint64_t previous_capture_ns, int failed);
