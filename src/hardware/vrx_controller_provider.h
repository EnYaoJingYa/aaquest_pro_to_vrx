#pragma once
#include "vrx_nordic_session.h"
#include "vrx_streaming_client.h"

namespace vendor::oculus::hardware::sensors::V1_0 {
// Only descriptor references cross the unsupported stream slots. These
// records have no producer on the board and must never be dereferenced.
struct CurlData;
struct PrecisionPadData;
struct MultiTouchData;
struct StylusData;
struct WirelessDeviceStats;
struct PoseInput;
struct ControllerInputADCData;
struct ControllerCollisionEvent;
struct ControllerAlerts;
struct HidInput;
// v74 has no status field in this reply. Never supply a Touch identity.
struct SecureHostInfo { uint32_t id; uint8_t opaque[16]; };
static_assert(sizeof(SecureHostInfo) == 20);
struct SecureDeviceInfo;
struct ControllerWirelessFreqBlocklist { uint32_t mask; };
struct ControllerWirelessFreqBlocklists { hidl_vec<ControllerWirelessFreqBlocklist> lists; };
static_assert(sizeof(ControllerWirelessFreqBlocklist) == 4);
static_assert(sizeof(ControllerWirelessFreqBlocklists) == 16);


struct IControllerProvider : IBase {
    static sp<IControllerProvider> tryGetService(const std::string& name, bool stub);
    ::android::status_t registerAsService(const std::string& name);
    using BlocklistCallback = std::function<void(const ControllerWirelessFreqBlocklist&, bool)>;
    using BlocklistsCallback = std::function<void(const ControllerWirelessFreqBlocklists&, bool)>;
    using HostCallback = std::function<void(const SecureHostInfo&)>;
    virtual Return<void> getPairedControllers(vrx::ControllerCatalog::Callback) = 0;
    virtual Return<bool> setWirelessFreqBlocklist(const ControllerWirelessFreqBlocklist&) = 0;
    virtual Return<void> getWirelessFreqBlocklist(BlocklistCallback) = 0;
    virtual Return<bool> clearWirelessFreqBlocklist() = 0;
    virtual Return<bool> setWirelessFreqBlocklists(const ControllerWirelessFreqBlocklists&) = 0;
    virtual Return<void> getWirelessFreqBlocklists(BlocklistsCallback) = 0;
    virtual Return<bool> clearWirelessFreqBlocklists() = 0;
    virtual Return<bool> setMaxHostTxPower(int8_t) = 0;
    virtual Return<void> getHostInfo(HostCallback) = 0;
    virtual Return<bool> allowDevice(const SecureDeviceInfo&) = 0;
    virtual Return<sp<IControllerManagementClient>> getManagementClient() = 0;
    virtual Return<sp<IControllerStreamingClient>> getStreamingClient(const sp<ISensorClient>&) = 0;
    virtual Return<Result> prepareStateStream(const vrx::StateDescriptor&,
        const sp<ISensorClient>&, const FmqConfig&) = 0;
    virtual Return<Result> prepareCurlStream(const vrx::Descriptor<CurlData>&,
        const sp<ISensorClient>&, const FmqConfig&) = 0;
    virtual Return<Result> prepareImuStream(const vrx::HandImuDescriptor&,
        const sp<ISensorClient>&, const FmqConfig&) = 0;
    virtual Return<Result> prepareInputStream(const vrx::ButtonDescriptor&,
        const sp<ISensorClient>&, const FmqConfig&) = 0;
    virtual Return<Result> preparePrecisionPadStream(const vrx::Descriptor<PrecisionPadData>&,
        const sp<ISensorClient>&, const FmqConfig&) = 0;
    virtual Return<Result> prepareMultiTouchStream(const vrx::Descriptor<MultiTouchData>&,
        const sp<ISensorClient>&, const FmqConfig&) = 0;
    virtual Return<Result> prepareStylusStream(const vrx::Descriptor<StylusData>&,
        const sp<ISensorClient>&, const FmqConfig&) = 0;
    virtual Return<Result> prepareStatsStream(const vrx::Descriptor<WirelessDeviceStats>&,
        const sp<ISensorClient>&, const FmqConfig&) = 0;
    virtual Return<Result> preparePoseStream(const vrx::Descriptor<PoseInput>&,
        const sp<ISensorClient>&, const FmqConfig&) = 0;
    virtual Return<Result> prepareInputADCStream(const vrx::Descriptor<ControllerInputADCData>&,
        const sp<ISensorClient>&, const FmqConfig&) = 0;
    virtual Return<Result> prepareCollisionEventStream(const vrx::Descriptor<ControllerCollisionEvent>&,
        const sp<ISensorClient>&, const FmqConfig&) = 0;
    virtual Return<Result> prepareAlertsStream(const vrx::Descriptor<ControllerAlerts>&,
        const sp<ISensorClient>&, const FmqConfig&) = 0;
    virtual Return<Result> prepareHidInputStream(const vrx::Descriptor<HidInput>&,
        const sp<ISensorClient>&, const FmqConfig&) = 0;
    Return<void> interfaceChain(interfaceChain_cb callback) override;
    Return<void> debug(const hidl_handle&, const hidl_vec<hidl_string>&) override;
    Return<void> interfaceDescriptor(interfaceDescriptor_cb callback) override;
    Return<void> getHashChain(getHashChain_cb callback) override;
    Return<void> setHALInstrumentation() override;
    Return<bool> linkToDeath(const sp<::android::hardware::hidl_death_recipient>&, uint64_t) override;
    Return<void> ping() override;
    Return<void> getDebugInfo(getDebugInfo_cb callback) override;
    Return<void> notifySyspropsChanged() override;
    Return<bool> unlinkToDeath(const sp<::android::hardware::hidl_death_recipient>&) override;
};
}  // namespace vendor::oculus::hardware::sensors::V1_0

namespace vrx {
namespace sensors = ::vendor::oculus::hardware::sensors::V1_0;

// No measured per-controller calibration is available from the bond inventory.
struct ControllerEndpoints {
    virtual ~ControllerEndpoints() = default;
    // The board supplies measured data only. The stream handler validates
    // binding and cache policy again after this potentially slow call.
    virtual bool calibration(const ControllerBinding&, uint8_t, VrxControllerCalibration&,
                             CalibrationSource&) { return false; }
};

// Local control thread only, between beginPair/forget and the first poll.
// Hand this object to the originating request. The operation counter never
// crosses the public controller provider interface.
android::sp<sensors::IControllerManagementClient> takeManagementClient(
    const std::shared_ptr<NordicSession>& session, uint64_t operation);

android::sp<sensors::IControllerProvider> createControllerProvider(
    std::shared_ptr<NordicSession> session, std::shared_ptr<ControllerEndpoints> endpoints);
}  // namespace vrx
