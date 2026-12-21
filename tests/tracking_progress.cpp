#include <cstdint>
#include <cerrno>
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
    if (scenario == 22) {
        return !vrx::ImuContinuity::Recoverable(-EOVERFLOW) ||
            vrx::ImuContinuity::Recoverable(-EACCES) ||
            !vrx::ImuContinuity::RetryStartup(-EOVERFLOW, 1, 100) ||
            vrx::ImuContinuity::RetryStartup(-EOVERFLOW, 5, 200);
    }
    return -EINVAL;
}
