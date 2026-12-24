#include "vrx_pair_service.h"
#include "vrx_input_encoder.h"
#include <android/log.h>
#include <hidl/HidlTransportSupport.h>
#include <hwbinder/ProcessState.h>
#include <errno.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <chrono>
#include <sys/signalfd.h>
#include <unistd.h>

namespace {
constexpr char tag[] = "VrxController";
// Bounds for reading individual command replies, independent of the stock
// 500 ms bind-state cadence and the foreground user's pairing window.
constexpr uint64_t poll_ns = 10'000'000;
// Match the receiver worker's 5 ms empty-ring wait (S1154 0x7c4c).
constexpr uint64_t observation_ns = 5'000'000;
constexpr uint64_t command_ns = 1'000'000'000;

int fail(int stage, const char* operation, int status) {
    __android_log_print(ANDROID_LOG_ERROR, tag, "%s failed (%d)", operation, status);
    return stage;
}

int waitForInventory(uint32_t started, int stop_fd, vrx::ShadowInventory* inventory) {
    using namespace vrx;
    auto next_log = std::chrono::steady_clock::time_point{};
    for (;;) {
        const int status = shadowInventory(inventory);
        if (!status) return 0;
        // The factory receiver caches bound serials but exposes a MAC only
        // after that radio answers. "invalid MAC" from a fully started,
        // unchanged bound mask is therefore a pending physical wake, not
        // permission to synthesize an identity or publish a partial inventory.
        bool complete_serials = inventory->mask == started;
        for (unsigned side = 0; side < 2; ++side) {
            if (inventory->mask & (side ? 16u : 1u))
                complete_serials = complete_serials && inventory->serial[side][0] != 0;
        }
        if (status != -1 || !complete_serials) return status;
        const auto now = std::chrono::steady_clock::now();
        if (now >= next_log) {
            __android_log_print(
                ANDROID_LOG_WARN, tag,
                "INordic inventory pending (-1): bound serials valid, waiting for active controller");
            next_log = now + std::chrono::seconds(2);
        }
        pollfd signal{stop_fd, POLLIN, 0};
        const int ready = poll(&signal, 1, 500);
        if (ready > 0) return -ECANCELED;
        if (ready < 0 && errno != EINTR) return -errno;
    }
}

int serve(int stop_fd) {
    using namespace vrx;
    using namespace vrx::pairing;
    // The receiver thread must never enter the hwbinder pool. Configure it
    // before loading the factory HAL client, which also uses hwbinder.
    android::hardware::configureRpcThreadpool(4, false);
    android::hardware::ProcessState::self()->startThreadPool();
    auto api = NordicApi::load();
    if (!api.memory || !api.start || !api.stop) return fail(2, "Nordic client", -1);
    IdentityPort::Open port{};
    std::shared_ptr<NordicSession> owner = NordicSession::create(api, &port);
    if (!owner) return fail(3, port == IdentityPort::Open::ready ? "Nordic mapping" : "SPI", int(port));

    // The Shadowcreator HAL constructs its libnordic_command helper lazily in
    // Nordic_Start. Querying INordic before this call therefore returns -1 even
    // when the receiver is powered and bound. Start is the receiver's formal
    // owner transition: negative results remain failures, and a positive mask
    // also wakes the original worker thread.
    const int started = api.start();
    __android_log_print(ANDROID_LOG_INFO, tag, "INordic start state=%d", started);
    if (started < 0) return fail(4, "INordic start", started);

    ShadowInventory inventory;
    const int inventory_status = waitForInventory(uint32_t(started), stop_fd, &inventory);
    if (inventory_status == -ECANCELED) return 0;
    if (inventory_status) return fail(4, "INordic inventory", inventory_status);
    if (uint32_t(started) != inventory.mask)
        return fail(4, "INordic inventory changed", started);
    if (!owner->adoptInventory(inventory)) return fail(4, "INordic inventory rejected", -1);
    // Both interfaces must see the very same inventory, including first
    // boot with zero bonds. Never replace another live provider.
    using Provider = sensors::IControllerProvider;
    if (Provider::tryGetService("default", false)) return fail(5, "provider already running", -1);
    auto provider = createControllerProvider(owner, std::make_shared<ControllerEndpoints>());
    if (!provider) return fail(5, "controller inventory", -1);
    auto registration = provider->registerAsService("default");
    if (registration != android::OK) return fail(5, "IControllerProvider", registration);
    android::sp<Channel> channel = new Channel(owner);
    const auto status = registerService(channel);
    if (status != android::OK) return fail(6, "IPairing", status);
    __android_log_print(ANDROID_LOG_INFO, tag, "IControllerProvider and IPairing registered, inventory confirmed");

    using End = ControlReport::End;
    ControllerInputEncoder input;
    auto report = channel->run(stop_fd, poll_ns, command_ns, observation_ns, &input);
    if (report.end == End::drain_pending) {
        __android_log_print(ANDROID_LOG_WARN, tag, "stopping with pending receiver reply");
        // Retain the same command owner. Never start a new transaction or
        // reopen the radio to clear an untagged acknowledgment.
        report = channel->runIdle(stop_fd, poll_ns, command_ns);
    }
    return report.end == End::stopped ? 0 : fail(7, "receiver loop", int(report.end));
}
}  // namespace

int main() {
    sigset_t mask;
    sigemptyset(&mask);
    sigaddset(&mask, SIGTERM);
    sigaddset(&mask, SIGINT);
    int rc = pthread_sigmask(SIG_BLOCK, &mask, nullptr);
    if (rc) return fail(1, "signal mask", rc);
    const int stop = signalfd(-1, &mask, SFD_CLOEXEC | SFD_NONBLOCK);
    if (stop < 0) return fail(1, "stop descriptor", errno);
    rc = serve(stop);
    close(stop);
    // No C++ static destruction while the hwbinder pool can still run.
    _exit(rc);
}
