// Lenovo 1154 QVR session for a bounded SCTRL coexistence test. No Meta
// broker client, camera buffers, pairing, haptics or pose publication here.
#include "vrx_tracking_session.h"
#include "vrx_qvr_head.h"
#include <array>
#include <charconv>
#include <cstring>
#include <time.h>
#include <android/log.h>
#include <cstddef>
#include <cstdint>
#include <dlfcn.h>
#include <memory>
#include <sys/system_properties.h>

namespace {
using Client = vrx::QvrClient;
struct Functions {
    Client* (*create)();
    void (*release)(Client*);
    void (*status_callback)();
    int (*get_vr_mode)(Client*);
    int (*start_vr_mode)(Client*);
    int (*stop_vr_mode)(Client*);
    int (*get_tracking_mode)(Client*, uint32_t*, uint32_t*);
    int (*set_tracking_mode)(Client*, uint32_t);
    void (*reserved[2])();
    int (*get_param)(Client*, const char*, uint32_t*, char*);
    void (*reserved2[2])();
    vrx::ReadQvrHead read_head;
};
struct Api { uint32_t version; const Functions* functions; };
static_assert(offsetof(Api, functions) == 8 && offsetof(Functions, get_vr_mode) == 0x18);
static_assert(offsetof(Functions, start_vr_mode) == 0x20 && offsetof(Functions, set_tracking_mode) == 0x38);
constexpr char tag[] = "VrxControllerSession";
static_assert(offsetof(Functions, get_param) == 0x50 && offsetof(Functions, read_head) == 0x68);
uint64_t now_ns() {
    timespec t{};
    return clock_gettime(CLOCK_MONOTONIC, &t) ? 0 : uint64_t(t.tv_sec) * 1000000000 + t.tv_nsec;
}
std::optional<int64_t> tracker_offset(const Functions& f, Client* c) {
    int64_t value[2]{};
    uint64_t begin = now_ns(), end = 0;
    for (int i = 0; i < 2; ++i) {
        std::array<char, 96> text{};
        uint32_t size = text.size();
        if (f.get_param(c, i ? "tracker-android-offset-ns" : "tracker-current-time-ns",
                        &size, text.data())) return {};
        if (!i) end = now_ns();
        text.back() = 0;
        auto* limit = text.data() + std::strlen(text.data());
        auto result = std::from_chars(text.data(), limit, value[i]);
        if (result.ec != std::errc{} || result.ptr != limit) return {};
    }
    auto check = vrx::QvrTimestampToMonotonic(value[0], value[1]);
    if (!begin || value[0] <= 0 || !check || *check < begin || *check > end) return {};
    return value[1];
}
bool on(const char* key) {
    char value[PROP_VALUE_MAX]{};
    return __system_property_get(key, value) == 1 && value[0] == '1';
}
bool requested() {
    return on("debug.vrx.ctrl_session");
}
}

int main() {
    using namespace std::chrono_literals;
    if (!requested()) {
        __android_log_write(ANDROID_LOG_WARN, tag, "not requested or HMT inactive");
        return 1;
    }
    auto* lib = dlopen("/vendor/lib64/libqvrservice_client.qti.so", RTLD_NOW | RTLD_LOCAL);
    if (!lib) {
        __android_log_print(ANDROID_LOG_ERROR, tag, "client load: %s", dlerror());
        return 2;
    }
    const auto get = reinterpret_cast<const Api* (*)()>(dlsym(lib, "getQvrServiceClientInstance"));
    const auto* api = get ? get() : nullptr;
    if (!api || api->version != 8 || !api->functions) return 3;
    const auto& f = *api->functions;
    if (!f.create || !f.release || !f.get_vr_mode || !f.start_vr_mode || !f.stop_vr_mode ||
        !f.get_tracking_mode || !f.set_tracking_mode || !f.read_head || !f.get_param) return 4;
    std::unique_ptr<Client, decltype(f.release)> client(f.create(), f.release);
    if (!client) return 5;
    uint32_t current = 0, supported = 0;
    const int mode = f.get_vr_mode(client.get());
    const int query = f.get_tracking_mode(client.get(), &current, &supported);
    __android_log_print(ANDROID_LOG_INFO, tag, "initial=%d query=%d tracking=%u supported=%u",
                        mode, query, current, supported);
    if (query || mode != 4 || !(supported & 2) || !requested()) return 6;
    vrx::TrackingDiagnosticSession<Functions, Client> session(f, client.get(), current);
    int status = session.SelectPositional();
    if (!status) status = requested() ? session.Start() : -1;
    __android_log_print(ANDROID_LOG_INFO, tag, "start=%d mode=%d", status, f.get_vr_mode(client.get()));
    const auto deadline = std::chrono::steady_clock::now() + 24s;
    bool running = false;
    unsigned distinct = 0, tracked = 0, fresh = 0, reversed = 0;
    uint64_t previous = 0;
    auto next = std::chrono::steady_clock::now();
    std::optional<int64_t> offset;
    while (!status && requested() && std::chrono::steady_clock::now() < deadline) {
        const int state = f.get_vr_mode(client.get());
        if (state == 2 && !running) {
            running = true;
            __android_log_write(ANDROID_LOG_INFO, tag, "QVR running");
        } else if (state != 2 && running) {
            status = -2;
            break;
        }
        if (!running) {
            std::this_thread::sleep_for(100ms);
            continue;
        }
        if (std::chrono::steady_clock::now() >= next) {
            offset = tracker_offset(f, client.get());
            __android_log_print(ANDROID_LOG_INFO, tag,
                "head distinct=%u tracked=%u fresh=%u reversed=%u clock=%d",
                distinct, tracked, fresh, reversed, offset.has_value());
            next = std::chrono::steady_clock::now() + 1s;
        }
        vrx::QvrHeadSample pose{};
        if (!vrx::ReadQvrHeadSnapshot(f.read_head, client.get(), pose) && pose.timestamp) {
            if (pose.timestamp < previous) ++reversed;
            if (pose.timestamp > previous) {
                previous = pose.timestamp;
                ++distinct;
                if (vrx::ValidQvrHead6Dof(pose)) {
                    ++tracked;
                    const auto capture = offset ? vrx::QvrTimestampToMonotonic(previous, *offset) : std::nullopt;
                    const auto now = now_ns();
                    if (capture && *capture <= now && now - *capture <= 50000000) ++fresh;
                }
            }
        }
        std::this_thread::sleep_for(5ms);
    }
    const bool restored = session.Restore();
    const auto& cleanup = session.Cleanup();
    __android_log_print(ANDROID_LOG_INFO, tag,
        "active=%d status=%d stop=%d restored=%d state_restored=%d final=%d",
        running, status, cleanup.stop_result, restored, cleanup.state_restored, f.get_vr_mode(client.get()));
    return restored && running && !status && fresh >= 2 && !reversed ? 0 : 7;
}
