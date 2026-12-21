#include "vrx_tracking_progress.h"
#include "../src/system_recovery/imu_library/source/vrx_imu_startup_rate.h"

// Inject faults into the production STOP branch after client validation.
namespace meta {
enum class StreamCommand { stop };
enum class Result { success, error };
}
#define __android_log_print(...) ((void)0)
struct StopFixture {
    struct Stream {
        bool active = true;
        int error = 0;
        void Report(const char*) {}
    } channel;
    struct Lock {
        bool held = true;
        void unlock() { held = false; }
    } streams;
    bool peer = false;
    int joins = 0, source_error_ = 0;
    bool HasActiveStream() { return channel.active || peer; }
    int StopWorker() { joins += streams.held ? 100 : 1; return source_error_; }
    meta::Result Stop() {
        auto* stream = &channel;
        streams.held = true;
        switch (meta::StreamCommand::stop) {
            // IMU STOP
        }
        return meta::Result::error;
    }
};

extern "C" int probe(void*, long, long, long, void*, unsigned scenario) {
    if (scenario == 36) {
        vrx::ControllerReference ref;
        if (!ref.Allows(0, 100) || !ref.Update(1, 110) || !ref.Blocked()) return 20;
        if (ref.Update(1, 120) || ref.Allows(1, 130)) return 21;
        if (!ref.Update(2, 140) || ref.Allows(2, 139) || ref.Allows(2, 140) ||
            !ref.Allows(2, 141) || ref.Allows(3, 141)) return 22;
        // Missed both edges while a hand was sleeping.
        if (!ref.Update(4, 160) || ref.Allows(4, 150) || !ref.Allows(4, 161)) return 23;
        return 0;
    }
    if (scenario == 37) {
        static_assert(vrx::IotFaultEpoch(0, 200, 210) == 0);
        static_assert(vrx::IotFaultEpoch(201, 200, 210) == 0);
        static_assert(vrx::IotFaultEpoch(100, 200, 190) == 0);
        static_assert(vrx::IotFaultEpoch(100, 200, 2701) == 0);
        return vrx::IotFaultEpoch(100, 200, 2700) != 100;
    }
    if (scenario >= 38) {
        vrx::TrackingProgress state;
        unsigned reports = 0;
        for (int i = 0; i <= 14; ++i) {
            double t = 58.63668 + i * 2;
            vrx::TrackingSample s{1, 3, t, t-0.01, -1, 9231+i*2048, true, false, true, 53120};
            switch (scenario) {
            case 39: s.frames = 0; break;
            case 40: s.iot_fault += i / 4; break;
            case 41: if (i % 4 == 0) s.iot_fault = 0; break;
            case 42: s.frames = i*60; break;
            case 43: s.imu = 9123; break;
            case 44: s.mount += i / 4; break;
            case 45: s.generation += i / 4; break;
            case 46: s.head -= 1; break;
            case 47: s.running = false; break;
            case 48: s.iot_fault = 0; break;
            case 49: if (i < 6) s.iot_fault = 0; break;
            }
            if (state.Observe(s)) {
                if (i != (scenario == 49 ? 11 : 5)) return 24;
                ++reports;
            }
        }
        if (reports != (scenario == 38 || scenario == 39 || scenario == 49)) return 25;
        if (scenario == 47) return state.frozen;
        if (!state.frozen) return 26;
        state.Observe({7,5,90,80,1,500,true,true});
        state.Observe({7,5,92,81,2,700,true,true});
        if (!state.frozen) return 27;
        state.Observe({7,5,94,93.99,63,2700,true,true});
        return state.frozen;
    }
    if (scenario >= 33) {
        StopFixture f;
        f.peer = scenario == 34;
        f.channel.error = scenario == 33 ? 0 : -EIO;
        f.source_error_ = scenario == 33 ? -EOVERFLOW : 0;
        if (f.Stop() != meta::Result::success || f.channel.active || f.channel.error ||
            f.streams.held || f.joins != (f.peer ? 0 : 1)) return 16;
        return f.Stop() != meta::Result::success || f.channel.active;
    }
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
    int reports = 0;
    if (scenario == 22) {
        return !vrx::ImuContinuity::Recoverable(-EOVERFLOW) ||
            vrx::ImuContinuity::Recoverable(-EACCES) ||
            !vrx::ImuContinuity::RetryStartup(-EOVERFLOW, 1, 100) ||
            vrx::ImuContinuity::RetryStartup(-EOVERFLOW, 5, 200);
    }
    if (scenario >= 23) {
        for (int i = 0; i <= 12; ++i) {
            vrx::TrackingSample s{2,3,89.75+2*i,89.63,401,14711,true,true};
            switch (scenario) {
            case 24: s.running = false; break;
            case 25: s.imu = 0; break;
            case 26: s.frames += i; break;
            case 27: s.mount += i / 4; break;
            case 28: s.head += i; break;
            case 29: s.generation += i / 4; break;
            case 30: s.frames = -1; break;
            case 31: s.imu += i / 4; break;
            case 32: s.frames = 0; break;
            }
            if (state.Observe(s)) {
                if (i != 5 || !state.stalled_inputs) return 15;
                ++reports;
            }
        }
        return reports != (scenario == 23);
    }
    if (scenario >= 11) {
        for (int i = 0; i <= 14; ++i) {
            const double now = 51.027 + 2*i;
            vrx::TrackingSample s{1,2,now,now-0.007,93,15817+i*2048,true,false,true};
            switch (scenario) {
            case 12: s.frames += i; break;
            case 13: s.frames = 0; break;
            case 14: s.imu = 100; break;
            case 15: s.running = false; break;
            case 16: s.generation += i / 4; break;
            case 17: s.mount += i / 4; break;
            case 18: s.head -= 2; break;
            case 19: s.frames = -1; break;
            case 20: s.dump += 6*i; break;
            case 21: s.head = 0; break;
            }
            if (state.Observe(s)) {
                if (i != 5) return 11;
                ++reports;
            }
            if (scenario == 11 && !state.frozen) return 12;
        }
        if (reports != (scenario == 11)) return 13;
        state.Observe({1,2,81,80.99,300,48000,true,true});
        state.Observe({1,2,83,82.99,360,50000,true,true});
        return state.frozen ? 14 : 0;
    }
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
        case 9: s.imu = -1; break;
        }
        if (state.Observe(s)) {
            if (i != 4) return 1;
            ++reports;
        }
    }
    if (reports != (scenario == 0)) return 2;
    if (state.frozen != (scenario == 0 || scenario == 2 || scenario == 3 || scenario == 9)) return 3;
    if (scenario) return 0;
    state.Observe({});
    for (int i = 1; i <= 8; ++i)
        if (state.Observe({3,4,double(i*2),1,i,i,true,true}) != (i == 4)) return 4;
    state.Observe({3,4,18,17.99,9,9,true,true});
    return state.frozen ? 5 : 0;
}
