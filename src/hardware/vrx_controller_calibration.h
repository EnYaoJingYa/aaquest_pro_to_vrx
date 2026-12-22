#pragma once
#include "vrx_observation.h"
#include <stddef.h>

// All fields must already be in the same S1154 body frame as the LED array.
// The caller owns the measured coefficients. No Quest CAD defaults are used.
struct VrxControllerCalibration {
    uint64_t address;
    uint64_t request;
    char serial[16];
    double accel[12];
    double gyro[12];
    double imu_m[3];
    double lens[4];
    double visible_deg;
    double reliable_deg;
};

// Emits a complete NUL-terminated v74 TrackedObject or an empty string on failure.
// The transport status and cache policy are owned by the streaming client.
int vrx_controller_calibration(const VrxReceiver* receiver, uint32_t channel,
                               const VrxControllerCalibration& calibration, char* text, size_t capacity);
