#include "vrx_controller_calibration.h"
#include <math.h>
#include <stdio.h>
#include <string.h>

namespace {
using Vec = float[3];

float dot(const Vec& a, const Vec& b) {
    return a[0]*b[0] + a[1]*b[1] + a[2]*b[2];
}

bool normalize(Vec& v) {
    float norm = sqrtf(dot(v, v));
    if (!(norm > 0) || !__builtin_isfinite(norm)) return false;
    for (float& x : v) x /= norm;
    return true;
}

// S1154 ImuModel::calc_ring_normal_center uses emitters 2, 6 and 10.
// The positive-Y convention is in the controller frame, unrelated to world up.
bool ring_axis(const VrxLed* leds, Vec& axis) {
    Vec u, v;
    for (int i = 0; i < 3; ++i) {
        u[i] = leds[6].position_m[i] - leds[2].position_m[i];
        v[i] = leds[10].position_m[i] - leds[6].position_m[i];
    }
    axis[0] = u[1]*v[2] - u[2]*v[1];
    axis[1] = u[2]*v[0] - u[0]*v[2];
    axis[2] = u[0]*v[1] - u[1]*v[0];
    if (axis[1] < 0) for (float& x : axis) x = -x;
    return normalize(axis);
}

// S1154 adjusts each emission direction toward its own pole by ten degrees.
// This changes visibility only. Never apply it to positions, the IMU or grip.
bool emission_normal(const Vec& axis, const Vec& input, Vec& result) {
    Vec n = {input[0], input[1], input[2]};
    if (!normalize(n)) return false;
    const float projection = dot(n, axis);
    Vec tangent;
    for (int i = 0; i < 3; ++i) tangent[i] = axis[i] - projection*n[i];
    if (!normalize(tangent)) return false;
    constexpr float cosine = 0.98480772972f, sine = 0.17364817858f;
    for (int i = 0; i < 3; ++i)
        result[i] = cosine*n[i] + (projection > 0 ? sine : -sine)*tangent[i];
    return normalize(result);
}

bool usable_matrix(const double (&cal)[12]) {
    // The first nine entries must span all three axes.
    double det = cal[0]*(cal[4]*cal[8]-cal[5]*cal[7])
               - cal[1]*(cal[3]*cal[8]-cal[5]*cal[6])
               + cal[2]*(cal[3]*cal[7]-cal[4]*cal[6]);
    return __builtin_isfinite(det) && det != 0;
}

struct Writer {
    char* dst;
    size_t capacity;
    size_t used = 0;

    template<class... T> bool append(const char* fmt, T... values) {
        int n = snprintf(dst + used, capacity - used, fmt, values...);
        if (n < 0 || size_t(n) >= capacity - used) return false;
        used += size_t(n);
        return true;
    }

    template<typename T, size_t N> bool numbers(const T (&values)[N]) {
        for (size_t i = 0; i < N; ++i) {
            if (!__builtin_isfinite(float(values[i])) ||
                !append("%s%.9g", i ? "," : "", double(values[i]))) return false;
        }
        return true;
    }
};

bool serialize(Writer& out, const VrxControllerCalibration& cal, const VrxLed* leds) {
    if (!out.append("%s", "{\"TrackedObject\":{\"SerialNumber\":\"")) return false;
    for (int i = 0; i < 13; ++i) {
        unsigned char c = cal.serial[i];
        if (c < 0x21 || c > 0x7e || !out.append("%s%c", (c == '"' || c == '\\') ? "\\" : "", c))
            return false;
    }
    if (!out.append("%s", "\",\"AccCalibration\":[") || !out.numbers(cal.accel) ||
        !out.append("%s", "],\"GyroCalibration\":[") || !out.numbers(cal.gyro) ||
        !out.append("%s", "],\"ImuPosition\":[") || !out.numbers(cal.imu_m) ||
        !out.append("%s", "],\"Lensing\":{\"Model0\":[4,") || !out.numbers(cal.lens) ||
        !out.append("%s", "]},\"ModelPoints\":{")) return false;
    Vec axis;
    if (!ring_axis(leds, axis)) return false;
    // Preserve the physical order even for Point10..Point13. The stock parser
    // will accept gaps, so never serialize a filtered set of visible LEDs.
    for (unsigned i = 0; i < 14; ++i) {
        Vec normal;
        if (!emission_normal(axis, leds[i].normal, normal)) return false;
        if (!out.append("%s\"Point%u\":[", i ? "," : "", i) ||
            !out.numbers(leds[i].position_m) || !out.append("%s", ",") ||
            !out.numbers(normal) ||
            !out.append(",%.9g,%.9g,0]", cal.visible_deg, cal.reliable_deg)) return false;
    }
    return out.append("%s", "}}}");
}
}  // namespace

int vrx_controller_calibration(const VrxReceiver* receiver, uint32_t channel,
                               const VrxControllerCalibration& cal, char* text, size_t capacity) {
    if (!text || !capacity) return kBadArgument;
    text[0] = 0;
    VrxPairedControllerInfo info;
    int status = vrx_paired_identity(receiver, channel, cal.request, &info);
    if (status != kOk) return status;
    if (cal.address != info.controller_id || memcmp(cal.serial, info.serial, sizeof(info.serial)))
        return kUnconfirmedBinding;
    uint32_t count = 0;
    const VrxLed* leds = vrx_nordic_leds(channel, &receiver->hands[channel], &count);
    if (!leds || count != 14) return kUnconfirmedBinding;
    if (!usable_matrix(cal.accel) || !usable_matrix(cal.gyro)) return kMalformedSample;
    if (!(cal.reliable_deg > 0 && cal.reliable_deg <= cal.visible_deg && cal.visible_deg <= 180))
        return kMalformedSample;
    Writer out{text, capacity};
    if (!serialize(out, cal, leds)) {
        text[0] = 0;
        return kMalformedSample;
    }
    return kOk;
}
