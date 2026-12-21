// Exercise the actual PoseGateway clock correlation on Android/AArch64.
#include "vrx_controller_pose_bridge.h"
#include "vrx_controller_prediction_time.h"

// The isolated emulator executable is linked without libc.
extern "C" void* memcpy(void* dst, const void* src, size_t n) {
    for (size_t i = 0; i < n; ++i)
        static_cast<unsigned char*>(dst)[i] = static_cast<const unsigned char*>(src)[i];
    return dst;
}

extern "C" int probe(void* data, uint64_t first, uint64_t last, uint64_t now,
                     uint64_t* measurement, uint64_t mode) {
    if (mode == 4) {
        *measurement = vrx::PredictorRequestNs(static_cast<const uint8_t*>(data), first);
        return *measurement ? 0 : -1;
    }
    if (mode == 3) {
        vrx::PoseEvidence e{};
        int result = vrx::ReadPoseEvidence(data, vrx::controller_pose_bytes, first, e);
        *measurement = e.capture_ns;
        auto* out = static_cast<float*>(data) + 21;
        out[0] = e.x;
        out[1] = e.y;
        out[2] = e.z;
        out[3] = e.quality;
        out[4] = e.status;
        return result;
    }
    const int64_t first_cursor = mode == 5 ? 0 : mode == 6 ? 100 : 99;
    const int64_t cursor = mode == 1 ? 1 : mode == 0 ? 0 : first_cursor;
    const int64_t offset = mode == 2 ? 1000000 : 0;
    const int64_t a[7] = {int64_t(first), 2, 1, first_cursor, 0, 0, int64_t(now)-500000};
    const int64_t b[7] = {int64_t(last), 2, mode == 7 ? 0 : 1, cursor, offset, offset, int64_t(now)};
    const int64_t result = vrx::CorrelatePoseClock(a, b, 80000000);
    if (result <= 0) return int(result);
    *measurement = result;
    return 0;
}
