#include "vrx_controller_provider.h"
#include "vrx_haptics.h"
#include <android/log.h>
#include <cmath>

namespace {
using namespace vendor::oculus::hardware::sensors::V1_0;

Result result(vrx::ControllerClients::Status status) {
    using Status = vrx::ControllerClients::Status;
    switch (status) {
        case Status::ok: return Result::success;
        case Status::bad_client: return Result::invalid_client;
        case Status::bad_descriptor: return Result::invalid_request;
        case Status::full:
        case Status::link_error: return Result::error;
    }
    return Result::error;
}

class ControllerStreamingClient final : public IControllerStreamingClient {
    std::weak_ptr<vrx::NordicSession> owner;
    std::weak_ptr<vrx::ControllerEndpoints> endpoints;
    const uint64_t cookie;

    static Return<void> unavailable() {
        // These v74 methods have no operation result. BnHw calls
        // return_status::assertOk (enable at 0xe1d4c) before writing the
        // reply. Reject stale requests without reporting an IPC failure.
        __android_log_write(ANDROID_LOG_WARN, "VrxController", "Ignored inactive stream request");
        return {};
    }

    Return<bool> haptic(const ControllerAddr& addr, uint32_t duration_ms, uint8_t intensity) {
        auto session = owner.lock();
        if (!session || !session->haptic(cookie, addr.value, duration_ms, intensity)) return false;
        return true;
    }

public:
    ControllerStreamingClient(const std::shared_ptr<vrx::NordicSession>& session,
                              const std::shared_ptr<vrx::ControllerEndpoints>& board, uint64_t id)
        : owner(session), endpoints(board), cookie(id) {}

    Return<void> dispose() override {
        auto session = owner.lock();
        if (!session || !session->clients.dispose(cookie)) return unavailable();
        return {};
    }

    Return<void> getCalibrationData(const ControllerAddr& addr, uint8_t policy,
                                    vrx::CalibrationReply reply) override {
        auto session = owner.lock();
        auto board = endpoints.lock();
        vrx::ControllerBinding before, after;
        VrxControllerCalibration data{};
        vrx::CalibrationSource source = vrx::CalibrationSource::cached;
        if (!session || !board || policy > 1 || !session->clients.owns(cookie) ||
            !session->catalog()->resolve(addr.value, before) ||
            !board->calibration(before, policy, data, source) ||
            !session->catalog()->resolve(addr.value, after) ||
            after.channel != before.channel || after.epoch != before.epoch ||
            after.receiver.hands[after.channel].request != before.receiver.hands[before.channel].request ||
            !session->clients.owns(cookie)) {
            reply({});
            return {};
        }
        vrx::replyCalibration(after.receiver, after.channel, addr.value, policy, source, &data, reply);
        return {};
    }

    Return<void> enable(const ControllerAddr& addr) override {
        auto session = owner.lock();
        vrx::ControllerBinding binding;
        if (!session || !session->catalog()->resolve(addr.value, binding) ||
            !session->clients.enable(cookie, binding)) return unavailable();
        return {};
    }

    Return<void> disable(const ControllerAddr& addr) override {
        auto session = owner.lock();
        if (!session || !session->clients.disable(cookie, addr.value)) return unavailable();
        return {};
    }

    // No Touch-specific commands are forwarded to Lenovo firmware.
    Return<bool> controlInputADCStreaming(const ControllerAddr&, bool) override { return false; }
    Return<bool> setLedOntime(const ControllerAddr&, uint32_t) override { return false; }
    Return<bool> setLedConfig(const ControllerLedConfig&) override { return false; }
    Return<void> getLedConfig(const ControllerAddr&, LedCallback reply) override {
        reply({}, false);
        return {};
    }
    Return<bool> setTransmitPowerBoost(int8_t) override { return false; }
    Return<bool> setSimpleHaptics(const ControllerAddr& addr, uint8_t intensity) override {
        return haptic(addr, intensity ? vrx::ControllerHaptics::kSimplePulseMs : 0u, intensity);
    }
    Return<bool> setMultiSimpleHaptics(const ControllerAddr&, const Intensities&) override { return false; }
    Return<bool> setBufferedHaptics(const ControllerAddr& addr, double duration_seconds,
                                    uint8_t amplitude, bool,
                                    const hidl_vec<uint8_t>&) override {
        if (!std::isfinite(duration_seconds) || duration_seconds < 0.0 ||
            duration_seconds > 3.1) return false;
        uint32_t duration_ms = 0;
        if (amplitude && duration_seconds > 0.0) {
            // The S1154 command takes 100 ms quanta. Round up so a positive
            // buffered request is not silently shortened below one quantum.
            const int quanta = int(std::ceil(duration_seconds * 10.0 - 1e-9));
            if (quanta < 1 || quanta > 31) return false;
            duration_ms = uint32_t(quanta) * vrx::ControllerHaptics::kQuantumMs;
        }
        return haptic(addr, duration_ms, amplitude);
    }
    Return<bool> appendBufferedHaptics(const ControllerAddr&, uint8_t,
                                       const hidl_vec<uint8_t>&) override { return false; }
    Return<bool> appendPCMHaptics(const ControllerAddr&, const hidl_vec<int8_t>&) override { return false; }
    Return<bool> setForceFeedbackProfile(const ControllerAddr&, const Profile&, uint8_t) override {
        return false;
    }
    Return<bool> setThumbstickMaxADCRange(const ControllerAddr&, const ThumbstickADCRange&) override {
        return false;
    }
    Return<void> getThumbstickMaxADCRange(const ControllerAddr&, RangeCallback reply) override {
        reply({}, false);
        return {};
    }
    Return<bool> resetThumbstickMaxADCRange(const ControllerAddr&) override { return false; }
    Return<bool> setThumbstickDeadzone(const ControllerAddr&, float) override { return false; }
    Return<void> getThumbstickDeadzone(const ControllerAddr&, DeadzoneCallback reply) override {
        reply(0.0f, false);
        return {};
    }
    Return<bool> resetThumbstickDeadzone(const ControllerAddr&) override { return false; }
    Return<bool> sleepController(const ControllerAddr&) override { return false; }
    Return<bool> wakeController(const ControllerAddr&) override { return false; }
};

class ControllerManagementClient final : public IControllerManagementClient {
    std::weak_ptr<vrx::NordicSession> owner;
    const uint64_t token;

    void release() {
        if (auto session = owner.lock()) session->management.dispose(token);
    }
    ManagementResult consume(const ControllerAddr& addr, bool remove) {
        auto session = owner.lock();
        if (!session) return ManagementResult::error;
        return session->management.confirm(token, addr.value, remove);
    }

public:
    ControllerManagementClient(const std::shared_ptr<vrx::NordicSession>& session, uint64_t operation)
        : owner(session), token(operation) {}
    ~ControllerManagementClient() override { release(); }
    Return<void> dispose() override { release(); return {}; }
    Return<void> getAdvertisingControllers(Callback reply) override {
        auto session = owner.lock();
        AdvertisingControllerInfo record{};
        Advertising list;
        if (session && session->management.scan(token, record)) {
            list.resize(1);
            list[0] = record;
        }
        // Never hold the window mutex across a Binder callback.
        reply(list);
        return {};
    }
    Return<ManagementResult> pairController(const ControllerAddr& addr) override {
        return consume(addr, false);
    }
    Return<ManagementResult> unpairController(const ControllerAddr& addr) override {
        return consume(addr, true);
    }
    // The Lenovo controller is outside Meta's device maintenance protocol.
    Return<ManagementResult> enterDMM(const ControllerAddr&) override { return ManagementResult::error; }
    Return<ManagementResult> exitDMM(const ControllerAddr&) override { return ManagementResult::error; }
    Return<ManagementResult> updateFirmware(const ControllerAddr&, ControllerType,
                                             const FWUpdateCallbackConfig&) override {
        return ManagementResult::error;
    }
};

class ControllerProvider final : public IControllerProvider {
    std::shared_ptr<vrx::NordicSession> session;
    std::shared_ptr<vrx::ControllerEndpoints> endpoints;

public:
    ControllerProvider(std::shared_ptr<vrx::NordicSession> owner,
                       std::shared_ptr<vrx::ControllerEndpoints> board)
        : session(std::move(owner)), endpoints(std::move(board)) {}

    Return<void> getPairedControllers(vrx::ControllerCatalog::Callback reply) override {
        session->catalog()->getPairedControllers(reply);
        return {};
    }

    // S1154 does not expose the Touch radio configuration protocol.
    Return<bool> setWirelessFreqBlocklist(const ControllerWirelessFreqBlocklist&) override {
        return false;
    }
    Return<void> getWirelessFreqBlocklist(BlocklistCallback reply) override {
        reply({}, false);
        return {};
    }
    Return<bool> clearWirelessFreqBlocklist() override { return false; }
    Return<bool> setWirelessFreqBlocklists(const ControllerWirelessFreqBlocklists&) override {
        return false;
    }
    Return<void> getWirelessFreqBlocklists(BlocklistsCallback reply) override {
        reply({}, false);
        return {};
    }
    Return<bool> clearWirelessFreqBlocklists() override { return false; }
    Return<bool> setMaxHostTxPower(int8_t) override { return false; }
    Return<void> getHostInfo(HostCallback reply) override {
        // Same empty record as the Quest 2 radio read with no data
        // (0x9dce4..0x9def0). Never authorize a Touch device on this path.
        reply({});
        return {};
    }
    Return<bool> allowDevice(const SecureDeviceInfo&) override { return false; }
    Return<sp<IControllerManagementClient>> getManagementClient() override {
        // The standard HIDL call has no request identity. It cannot take
        // another caller's pending operation, even if it gets here first.
        return sp<IControllerManagementClient>(new ControllerManagementClient(session, 0));
    }
    Return<sp<IControllerStreamingClient>> getStreamingClient(const sp<ISensorClient>& token) override {
        return session->clients.streamingClient(token, [&](uint64_t cookie) {
            return sp<IControllerStreamingClient>(new ControllerStreamingClient(session, endpoints, cookie));
        });
    }

    Return<Result> prepareStateStream(const vrx::StateDescriptor& queue,
            const sp<ISensorClient>& token, const FmqConfig& config) override {
        return result(session->clients.prepareStateStream(queue, token, config));
    }
    Return<Result> prepareCurlStream(const vrx::Descriptor<CurlData>&,
            const sp<ISensorClient>&, const FmqConfig&) override {
        return Result::invalid_request;
    }
    Return<Result> prepareImuStream(const vrx::HandImuDescriptor& queue,
            const sp<ISensorClient>& token, const FmqConfig& config) override {
        return result(session->clients.prepareImuStream(queue, token, config));
    }
    Return<Result> prepareInputStream(const vrx::ButtonDescriptor& queue,
            const sp<ISensorClient>& token, const FmqConfig& config) override {
        return result(session->clients.prepareInputStream(queue, token, config));
    }
    Return<Result> preparePrecisionPadStream(const vrx::Descriptor<PrecisionPadData>&,
            const sp<ISensorClient>&, const FmqConfig&) override {
        return Result::invalid_request;
    }
    Return<Result> prepareMultiTouchStream(const vrx::Descriptor<MultiTouchData>&,
            const sp<ISensorClient>&, const FmqConfig&) override {
        return Result::invalid_request;
    }
    Return<Result> prepareStylusStream(const vrx::Descriptor<StylusData>&,
            const sp<ISensorClient>&, const FmqConfig&) override {
        return Result::invalid_request;
    }
    Return<Result> prepareStatsStream(const vrx::Descriptor<WirelessDeviceStats>&,
            const sp<ISensorClient>&, const FmqConfig&) override {
        return Result::invalid_request;
    }
    Return<Result> preparePoseStream(const vrx::Descriptor<PoseInput>&,
            const sp<ISensorClient>&, const FmqConfig&) override {
        return Result::invalid_request;
    }
    Return<Result> prepareInputADCStream(const vrx::Descriptor<ControllerInputADCData>&,
            const sp<ISensorClient>&, const FmqConfig&) override {
        return Result::invalid_request;
    }
    Return<Result> prepareCollisionEventStream(const vrx::Descriptor<ControllerCollisionEvent>&,
            const sp<ISensorClient>&, const FmqConfig&) override {
        return Result::invalid_request;
    }
    Return<Result> prepareAlertsStream(const vrx::Descriptor<ControllerAlerts>&,
            const sp<ISensorClient>&, const FmqConfig&) override {
        return Result::invalid_request;
    }
    Return<Result> prepareHidInputStream(const vrx::Descriptor<HidInput>&,
            const sp<ISensorClient>&, const FmqConfig&) override {
        return Result::invalid_request;
    }
};
}  // namespace

namespace vrx {
android::sp<sensors::IControllerManagementClient> takeManagementClient(
        const std::shared_ptr<NordicSession>& session, uint64_t operation) {
    if (!session || !session->management.claim(operation)) return nullptr;
    return new ControllerManagementClient(session, operation);
}

android::sp<sensors::IControllerProvider> createControllerProvider(
        std::shared_ptr<NordicSession> session, std::shared_ptr<ControllerEndpoints> endpoints) {
    if (!session || !session->catalog() || !endpoints) return nullptr;
    return new ControllerProvider(std::move(session), std::move(endpoints));
}
}  // namespace vrx
