// Test doubles for the SDK and queue. Production methods are included by the test.
#define __android_log_print(...) ((void)0)
#define EIO 5
#define EINVAL 22
#define EAGAIN 11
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
        int DrainReturned() { return result; }
        int Fault() { return fault; }
    } queue;
    Queue* channel_ = &queue;
    MetaCameraFmqSource* source_ = this;
    MetaCameraFmqSource* bridge_ = this;
    struct Slot { MetaCameraFmqSource* capture; } slots_[1]{{this}};
    struct Config {
        int connection, tolerance_ns;
        struct { unsigned output_rate_hz = 30; } binding;
    } config_{};
    unsigned healthy_pairs = 0;
    void HealthyPair() {
        // BUDGET
    }
    int control_ = 0, error_ = 0, native = -EIO, reopen = 0;
    unsigned capture_reopens_ = 0, starts = 0, stops = 0, release_reopens = 0;
    unsigned committed_since_start_ = 0, returned_since_start_ = 0;
    bool accepting_ = true, disconnected_ = false;
    Flag stop_requested_;
    int LastError() { return native; }
    int StopLocked() { ++stops; accepting_ = false; return 0; }
    int StartLocked() { ++starts; native = 0; committed_since_start_ = 0; accepting_ = !reopen; return reopen; }
    void Fail(int e) { error_ = e; accepting_ = false; }
    void Fail(const char*, int e) { Fail(e); }
    bool ReleaseFailed() { return true; }
    int BeginThread() { return 0; }
    void EndThread() {}
    void Stop() { ++stops; }
    int Start(int, int) { ++starts; return reopen; }
    int DrainReturned();
    void Color(int status) {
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
    return 99;
}
