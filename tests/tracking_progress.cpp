#include "vrx_tracking_progress.h"
#include "../src/system_recovery/imu_library/source/vrx_imu_startup_rate.h"

extern "C" int probe(void*, long, long, long, void*, unsigned scenario) {
    if (scenario == 10) {
        vrx::ImuContinuity q{};
        constexpr uint64_t start = 1'000'000'000, t = start + 250'000'000;
        if (q.QuietChannels(start, t-1) || q.QuietChannels(start,t) != 3) return 6;
        if (q.Observe(true,t,t) || q.QuietChannels(start,t) != 2) return 7;
        if (q.Observe(false,t+1,t+1) || q.QuietChannels(start,t+1)) return 8;
        if (q.QuietChannels(start,t+250'000'000) != 1 || q.QuietChannels(start,t-1)) return 9;
        return 0;
    }
    vrx::TrackingProgress state{};
    int requests = 0;
    for (int i = 1; i <= 18; ++i) {
        vrx::TrackingSample s{1, 2, double(2*i+75), 74.76, i*60, i*2000, true, true};
        switch (scenario) {
        case 1: s.head += i; break;
        case 2: s.frames = -1; break;
        case 3: s.imu = 1; break;
        case 4: s.mount = 0; break;
        case 5: s.generation = i; break;
        case 6: s.running = false; break;
        case 7: s.dump *= 4; break;
        case 8: s.valid = false; break;
        }
        if (state.Observe(s, scenario != 9)) {
            if (i != 4) return 1;
            ++requests;
        }
    }
    if (requests != (scenario == 0)) return 2;
    if (state.frozen != (scenario == 0 || scenario == 2 || scenario == 3 || scenario == 9)) return 3;
    if (scenario) return 0;
    state.Observe({}, true);
    for (int i = 1; i <= 8; ++i)
        if (state.Observe({3,4,double(i*2),1,i,i,true,true}, true)) return 4;
    state.Observe({3,4,18,17,9,9,true,true}, true);
    return state.frozen ? 5 : 0;
}
