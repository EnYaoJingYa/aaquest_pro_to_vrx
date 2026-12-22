#include "vrx_observation.h"

namespace {
bool rigid(const double* m) {
    for (int k = 0; k < 12; ++k)
        if (!__builtin_isfinite(m[k])) return false;
    for (int i = 0; i < 3; ++i) {
        for (int j = i; j < 3; ++j) {
            double dot = 0;
            for (int k = 0; k < 3; ++k) dot += m[4*i+k] * m[4*j+k];
            if (!__builtin_isfinite(dot) || __builtin_fabs(dot - (i == j)) > 1e-6) return false;
        }
    }
    const double det = m[0]*(m[5]*m[10] - m[6]*m[9]) - m[1]*(m[4]*m[10] - m[6]*m[8])
                     + m[2]*(m[4]*m[9] - m[5]*m[8]);
    return __builtin_fabs(det - 1) <= 1e-6;
}
}  // namespace

int vrx_display_from_camera(const VrxRigInput* input, double out[12]) {
    if (!input || !out) return kBadArgument;
    const auto* imu = input->imu_optical_from_reference;
    const auto* display = input->imu_graphics_from_display;
    const auto* camera = input->camera_optical_from_reference;
    if (!rigid(imu) || !rigid(display) || !rigid(camera)) return kBadArgument;

    // inv(display) * optical_to_graphics * imu * inv(camera).
    // Keep both translations, including the lever arm of the reference lens.
    double relative[12];
    for (int i = 0; i < 3; ++i) {
        const double sign = i == 0 ? 1.0 : -1.0;
        double offset = sign * imu[4*i+3] - display[4*i+3];
        for (int j = 0; j < 3; ++j) {
            double dot = 0;
            for (int k = 0; k < 3; ++k) dot += imu[4*i+k] * camera[4*j+k];
            relative[4*i+j] = sign * dot;
            offset -= relative[4*i+j] * camera[4*j+3];
        }
        relative[4*i+3] = offset;
    }
    double result[12];
    for (int i = 0; i < 3; ++i) {
        for (int j = 0; j < 4; ++j) {
            double dot = 0;
            for (int k = 0; k < 3; ++k) dot += display[4*k+i] * relative[4*k+j];
            result[4*i+j] = dot;
        }
    }
    if (!rigid(result)) return kBadArgument;
    for (int i = 0; i < 12; ++i) out[i] = result[i];
    return kOk;
}
