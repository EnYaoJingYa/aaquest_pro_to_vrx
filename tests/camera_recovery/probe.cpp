// Test doubles for the SDK and queue. Production methods are included by the test.
#define __android_log_print(...) ((void)0)
#define EIO 5
#define EINVAL 22
#define EAGAIN 11
#define EALREADY 114
#define EBUSY 16
using uint64_t = unsigned long long;
static uint64_t clock_ms = 0;
uint64_t IotClockMs() { return clock_ms; }
// FIRST_FRAME
int tracking_transition;
constexpr unsigned stable_publications = 90;
namespace std { struct lock_guard { explicit lock_guard(int&) {} }; }
struct Flag {
    bool value = false;
    bool load() const { return value; }
};
struct MetaCameraFmqSource {
    struct Queue {
        int result = 1, fault = 0;
        bool writable = true;
        unsigned checks = 0, late = 0;
        bool EmptyAndWritable() { return writable && !fault && (!late || ++checks != late); }
        int DrainReturned() { return result; }
        int Fault() { return fault; }
    } queue;
    Queue* channel_ = &queue;
    MetaCameraFmqSource* source_ = this;
    MetaCameraFmqSource* bridge_ = this;
    struct Slot { MetaCameraFmqSource* capture; } slots_[1]{{this}};
    struct Config {
        int connection, tolerance_ns;
        bool watch_iot_progress = false;
        struct { unsigned output_rate_hz = 30; } binding;
    } config_{};
    unsigned healthy_pairs = 0;
    void HealthyPair() {
        // BUDGET
    }
    int control_ = 0, error_ = 0, native = -EIO, reopen = 0;
    unsigned capture_reopens_ = 0, starts = 0, stops = 0, release_reopens = 0;
    unsigned committed_since_start_ = 0, returned_since_start_ = 0;
    int publication_ = 0;
    IotPublicationProgress progress_{};
    uint64_t fault_since_ms_ = 0;
    bool iot_start_failed_ = false;
    unsigned signals = 0;
    void SignalIotStall(uint64_t now) { fault_since_ms_ = now; ++signals; }
    bool accepting_ = true, disconnected_ = false;
    Flag stop_requested_;
    int LastError() { return native; }
    int StopLocked() { ++stops; accepting_ = false; return 0; }
    int StartLocked() {
        ++starts; native = 0; committed_since_start_ = 0; accepting_ = !reopen;
        progress_ = {};
        returned_since_start_ = 0;
        return reopen;
    }
    void Fail(int e) { error_ = e; accepting_ = false; }
    void Fail(const char*, int e) { Fail(e); }
    bool release_failed = true;
    bool ReleaseFailed() { return release_failed; }
    int BeginThread() { return 0; }
    void EndThread() {}
    void Stop() { ++stops; }
    int Start(int, int) { ++starts; return reopen; }
    int DrainReturned();
    void Color(int status, bool stalled = false) {
        int transient_count = 0;
        do {
            // COLOR
        } while (false);
    }
};
// NATIVE

struct GpuProbe {
    using size_t = unsigned;
    enum { GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_EXTERNAL_OES,
           GL_FRAMEBUFFER_COMPLETE, GL_TEXTURE0, GL_TRIANGLE_STRIP };
    struct { unsigned framebuffer, program, vertex_array; } state{};
    int in[2]{1, 2}, out[2]{3, 4};
    unsigned submitted = 0, waited = 0, target = 0;
    void glBindFramebuffer(int, int) {}
    void glUseProgram(int) {}
    void glActiveTexture(int) {}
    void glBindVertexArray(int) {}
    void glFramebufferTexture2D(int, int, int, int id, int) { target = id; }
    int glCheckFramebufferStatus(int) { return target == 0 ? -1 : GL_FRAMEBUFFER_COMPLETE; }
    void glBindTexture(int, int) {}
    void glDrawArrays(int, int, int) { ++submitted; }
    void glFinish() { ++waited; }
    int Draw() {
        // DRAWS
        return status;
    }
};

extern "C" int probe(void*, long, long, long, void*, unsigned scenario) {
    MetaCameraFmqSource s;
    switch (scenario) {
    case 1:
        if (s.DrainReturned() != 1 || s.starts != 1 || s.stops != 1) return 1;
        return s.DrainReturned() != 1 || s.starts != 1 || !s.accepting_;
    case 2:
        for (int i = 0; i < 3; ++i) {
            s.native = -EIO;
            if (s.DrainReturned() != 1) return 2;
        }
        return s.starts != 2 || s.accepting_ || s.error_ != -EIO;
    case 3:
        s.accepting_ = false;
        return s.DrainReturned() != 1 || s.starts || s.stops;
    case 4:
        s.queue.result = -71;
        return s.DrainReturned() != -71 || s.error_ != -71 || s.starts;
    case 5:
        s.native = -22;
        return s.DrainReturned() != 1 || s.error_ != -22 || s.starts;
    case 6:
        s.Color(-1);
        return s.starts != 1 || s.stops != 1 || s.error_;
    case 7:
        s.stop_requested_.value = true;
        s.Color(-1);
        return s.starts || s.stops;
    case 8:
        for (int i = 0; i < 3; ++i) s.Color(-1);
        return s.starts != 2 || s.error_ != -1;
    case 9:
        s.queue.fault = -71;
        s.Color(-1);
        return s.starts || s.error_ != -1;
    case 10:
        s.reopen = -16;
        if (s.DrainReturned() != 1 || s.error_ != -16) return 3;
        return s.DrainReturned() != 1 || s.starts != 1;
    }
    if (scenario == 11 || scenario == 12) {
        GpuProbe gpu;
        if (scenario == 12) gpu.out[1] = 0;
        int result = gpu.Draw();
        if (gpu.waited != 1) return 4;
        return scenario == 11 ? (result != 0 || gpu.submitted != 2)
                              : (result != -EIO || gpu.submitted != 1);
    }
    if (scenario == 13) {
        s.Color(-1);
        s.Color(-1);
        for (int i = 0; i < 29; ++i) s.HealthyPair();
        if (s.release_reopens != 2) return 5;
        s.HealthyPair();
        s.Color(-1);
        return s.error_ || s.starts != 3 || s.release_reopens != 1;
    }
    if (scenario == 14) {
        s.DrainReturned();
        s.native = NativeTrackingRead(-22, true, "current");
        s.DrainReturned();
        if (s.starts != 2 || !s.accepting_ || s.error_) return 6;
        s.committed_since_start_ = 89;
        s.native = NativeTrackingRead(-22, true, "acquire");
        s.DrainReturned();
        return s.starts != 2 || s.error_ != -EIO;
    }
    if (scenario == 15) {
        if (NativeTrackingRead(-22, false, "state") != -22 ||
                NativeTrackingRead(-71, true, "rings") != -71) return 7;
        s.queue.fault = -71;
        s.native = NativeTrackingRead(-22, true, "release");
        s.DrainReturned();
        return s.starts != 0 || s.accepting_;
    }
    if (scenario == 16) {
        s.capture_reopens_ = 2;
        s.committed_since_start_ = 90;
        s.returned_since_start_ = 89;
        s.DrainReturned();
        return s.starts != 1 || !s.accepting_ || s.capture_reopens_ != 1;
    }
    if (scenario == 17) {
        return StalledReader(false, -11, 1000) || StalledReader(true, -105, 1000) ||
               StalledReader(true, -11, 449) || !StalledReader(true, -11, 450);
    }
    if (scenario == 18) {
        return StalledReader(false, -11, 2999) || !StalledReader(false, -11, 3000) ||
               StalledReader(false, -105, 9000);
    }
    if (scenario == 19) {
        s.capture_reopens_ = 2;
        s.committed_since_start_ = 90;
        s.DrainReturned();
        return s.starts != 0 || s.accepting_;
    }
    if (scenario == 20) {
        uint64_t a = 100000000, b = 100106337;
        return !ExposureCenter(a, 4040806, 105000000) || !ExposureCenter(b, 3828132, 105000000)
            || a != 102020403 || a != b || !TrackingSpreadValid(a, a + 99999)
            || TrackingSpreadValid(a, a + 100000) || TrackingSpreadValid(a + 1, a);
    }
    if (scenario == 21) {
        uint64_t a = ~0ULL - 1;
        return ExposureCenter(a, 6, ~0ULL) || ExposureCenter(a, 0, ~0ULL)
            || ExposureCenter(a, 2, 1000) || a != ~0ULL - 1;
    }
    if (scenario == 22) {
        const int poll = CurrentFrameStatus(-5, -1);
        return poll != -EAGAIN || StalledReader(true, poll, 30) ||
            !StalledReader(true, poll, 450) || CurrentFrameStatus(-5, 1) != -EIO ||
            CurrentFrameStatus(-8, -1) != -8 || CurrentFrameStatus(0, 1) ||
            NativeTrackingRead(-5, true, "release") != -EIO ||
            NativeTrackingRead(-5, true, "acquire") != -EIO;
    }
    if (scenario == 23) {
        ColorDeadline d;
        if (d.Expired(-11,false,0) || d.Expired(-11,true,3500) ||
            d.Expired(-11,false,3600) || d.Expired(0,false,5800) ||
            d.Expired(-11,false,6000) || d.Expired(-11,false,8999) ||
            !d.Expired(-11,false,9000) || d.Expired(-11,false,9001)) return 3;
        s.release_failed = false;
        s.Color(-11, true);
        return s.starts != 1 || s.stops != 1 || s.error_;
    }
    if (scenario >= 24 && scenario <= 32) {
        s.native = 0;
        s.queue.result = 0;
        s.config_.watch_iot_progress = scenario != 25;
        if (scenario == 26) s.queue.writable = false;
        if (scenario == 27) s.committed_since_start_ = 1;
        if (scenario == 29) s.queue.fault = -71;
        if (scenario == 30) s.queue.late = 5; // owned at final, serialized check
        if (scenario == 31 || scenario == 32) {
            s.capture_reopens_ = 2;
            s.native = -EIO;
            s.committed_since_start_ = scenario == 32;
            clock_ms = 3400;
            s.DrainReturned();
            return s.starts || s.error_ != -EIO || bool(s.fault_since_ms_) != (scenario == 31);
        }
        for (unsigned i = 0; i <= (scenario == 30 ? 3u : 16u); ++i) {
            clock_ms = 500 + i * (scenario == 28 ? 1200 : 1000);
            if (s.DrainReturned()) return 11;
            if (scenario == 24 && (s.starts != (i < 3 ? 0u : i < 7 ? 1u : 2u) ||
                    bool(s.fault_since_ms_) != (i >= 11))) return 12;
        }
        if (scenario != 24) return s.starts || s.stops || s.signals;
        s.committed_since_start_ = 1;
        s.DrainReturned();
        return s.error_ || !s.accepting_ || s.fault_since_ms_ || s.stops != 2;
    }
    if (scenario >= 33 && scenario <= 39) {
        s.config_.watch_iot_progress = scenario != 39;
        s.native = s.queue.result = 0;
        s.committed_since_start_ = 6102;
        s.returned_since_start_ = scenario == 38 ? 89 : 90;
        if (scenario >= 37) s.capture_reopens_ = 2;
        for (unsigned i = 0; i <= 50; ++i) {
            clock_ms = 100 + i * 10;
            if (scenario == 34 && !(i % 4)) ++s.committed_since_start_;
            if (scenario == 35) s.queue.writable = i != 44;
            if (scenario == 36 && i == 45) ++s.committed_since_start_;
            if (s.DrainReturned() || (i < 45 && s.starts)) return 13;
        }
        const unsigned expected = scenario == 33 || scenario == 37;
        return s.starts != expected || s.stops != expected || !s.accepting_
            || s.signals || s.error_ || (expected && s.capture_reopens_ != 1);
    }
    return 99;
}
