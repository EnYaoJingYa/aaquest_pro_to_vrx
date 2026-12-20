// Exercise the actual PoseGateway clock correlation on Android/AArch64.
#include "vrx_controller_pose_bridge.h"

extern "C" int probe(void*, uint64_t first, uint64_t last, uint64_t now,
                     uint64_t* measurement, uint64_t mode) {
    const int64_t cursor = mode == 1 ? 1 : 0;
    const int64_t offset = mode == 2 ? 1000000 : 0;
    const int64_t a[7] = {int64_t(first), 2, 1, 99, 0, 0, int64_t(now)-500000};
    const int64_t b[7] = {int64_t(last), 2, 1, cursor, offset, offset, int64_t(now)};
    const int64_t result = vrx::CorrelatePoseClockWindow(a, b, 80000000, 35000000);
    if (result <= 0) return -1;
    *measurement = result;
    return 0;
}
