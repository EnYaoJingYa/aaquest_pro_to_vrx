#pragma once

#include "vrx_meta_imu.h"
#include "vrx_meta_camera_endpoint.h"
#include <string_view>
#include <variant>

namespace vendor::oculus::hardware::sensors::V1_0 {
// Only the IBase prefix of these handles is used here. The stream itself has
// a complete declaration and endpoint in vrx_meta_camera_endpoint.h/.cpp.
struct ICameraStreamControlTarget : IBase {};
struct ICameraProviderClient : IBase {};
struct IMuxModeTransitionCallback : IBase {
    virtual Return<void> handleMuxModeTransitionResult(uint8_t, uint16_t, Result) = 0;
};
struct ChannelSettings { hidl_vec<uint32_t> channels; };
struct FrameRateSettings;
struct PurposeMetadata {
    hidl_vec<uint32_t> camera_ids;
    hidl_vec<uint32_t> stream_types;
};
static_assert(sizeof(ChannelSettings) == 16 && sizeof(PurposeMetadata) == 32);
static_assert(offsetof(PurposeMetadata, stream_types) == 16);
enum class FrameType : uint32_t;
// v74 trackingfidelityservice maps 50 Hz to 0 and 60 Hz to 1.
enum class UtilityFrequency : uint32_t { hz50 = 0, hz60 = 1 };
enum class MipiClockRate : uint32_t;

struct CameraProperties {
    uint32_t camera_id;
    hidl_string name;
    hidl_string detail;
};
static_assert(sizeof(CameraProperties) == 40);
static_assert(offsetof(CameraProperties, name) == 8);
static_assert(offsetof(CameraProperties, detail) == 24);

// Method order is pinned to the original v74 BnHwCameraProvider virtual calls
// at offsets 0x68..0xf0, in eight-byte steps. IBase behavior and the interface
// hash are provided by the unmodified donor transport library.
struct ICameraProvider : IBase {
    using PropertiesCallback = std::function<void(Result, const hidl_vec<CameraProperties>&)>;
    using CalibrationCallback = std::function<void(Result, const hidl_handle&)>;
    using TransitionCallback = std::function<void(Result, uint16_t)>;
    using ChannelsCallback = std::function<void(const ChannelSettings&)>;
    using ConfigCallback = std::function<void(Result, const hidl_string&)>;
    using PurposeCallback = std::function<void(Result, const PurposeMetadata&)>;
    virtual Return<void> getProperties(PropertiesCallback) = 0;
    virtual Return<void> getCalibrationData(uint32_t, CalibrationCallback) = 0;
    virtual Return<void> applyMuxModeByName(const hidl_string&, const hidl_string&, TransitionCallback) = 0;
    virtual Return<void> applyMuxMode(const hidl_string&, uint8_t, TransitionCallback) = 0;
    virtual Return<void> registerMuxModeTransitionCallback(const sp<ICameraProviderClient>&,
        const hidl_string&, const sp<IMuxModeTransitionCallback>&) = 0;
    virtual Return<sp<ICameraStream>> getStream(FrameType) = 0;
    virtual Return<sp<ICameraStream>> getStreamByPurpose(const hidl_string&, const hidl_string&) = 0;
    virtual Return<sp<ICameraStreamControlTarget>> getStreamController(
        const hidl_string&, const hidl_string&) = 0;
    virtual Return<Result> controlStreams(const hidl_vec<sp<ICameraStreamControlTarget>>&,
        StreamCommand) = 0;
    virtual Return<UtilityFrequency> getUtilityFrequency() = 0;
    virtual Return<void> setUtilityFrequency(UtilityFrequency, TransitionCallback) = 0;
    virtual Return<Result> setMipiClockRate(const hidl_string&, MipiClockRate) = 0;
    virtual Return<void> getChannels(ChannelsCallback) = 0;
    virtual Return<Result> setChannels(const ChannelSettings&) = 0;
    virtual Return<Result> setFrameRate(const FrameRateSettings&) = 0;
    virtual Return<bool> getRawImageMode() = 0;
    virtual Return<void> getCameraMuxModeConfig(ConfigCallback) = 0;
    virtual Return<void> getPurposeMetadata(const hidl_string& purpose, const hidl_string& system,
                                           PurposeCallback) = 0;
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
    static sp<ICameraProvider> tryGetService(const std::string& name, bool getStub);
    ::android::status_t registerAsService(const std::string& name);
};
} // namespace vendor::oculus::hardware::sensors::V1_0

namespace vrx {
// A concrete hardware backend must enumerate actual available camera systems,
// provide reviewed physical calibration and own complete stream endpoints.
// No default backend or synthetic provider is installed by this component.
class MetaCameraProviderBackend {
public:
    virtual ~MetaCameraProviderBackend() = default;
    virtual int Properties(meta::hidl_vec<meta::CameraProperties>& output) = 0;
    virtual int Calibration(uint32_t camera_id, meta::hidl_handle& output) = 0;
    virtual ::android::sp<meta::ICameraStream> Stream(meta::FrameType) = 0;
    virtual ::android::sp<meta::ICameraStream> StreamByPurpose(
        const meta::hidl_string& system, const meta::hidl_string& purpose) = 0;
    virtual int ReadPurposeMetadata(const meta::hidl_string& system,
                                   const meta::hidl_string& purpose, meta::PurposeMetadata&) = 0;
    virtual ::android::sp<meta::ICameraStreamControlTarget> Controller(
        const meta::hidl_string& system, const meta::hidl_string& purpose) = 0;
    virtual int Control(const meta::hidl_vec<::android::sp<meta::ICameraStreamControlTarget>>&,
                        meta::StreamCommand) = 0;
    // These getters have no Result/error field in the original contract.
    // Require actual backend snapshots instead of a guessed zero value or a
    // local transport exception (which the generated Bn wrapper asserts on).
    virtual meta::UtilityFrequency UtilityFrequency() const = 0;
    virtual meta::Result SetUtilityFrequency(meta::UtilityFrequency requested) const = 0;
    virtual bool RawImageMode() const = 0;
    virtual meta::ChannelSettings Channels() const = 0;
    virtual int CameraMuxCatalog(meta::hidl_string& output) const = 0;
    using MuxSelection = std::variant<uint8_t, std::string_view>;
    struct MuxUpdate {
        uint16_t sequence = 0;
        uint8_t index = 0;
        std::array<std::shared_ptr<WorldMux::Observer>, 32> observers{};
        std::array<::android::sp<meta::IMuxModeTransitionCallback>, 8> subscribers{};
    };
    virtual meta::Result SelectMuxMode(const meta::hidl_string& system, MuxSelection mode,
                                       MuxUpdate& update) = 0;
    virtual void RegisterMuxCallback(const ::android::sp<meta::ICameraProviderClient>&,
        const meta::hidl_string&, const ::android::sp<meta::IMuxModeTransitionCallback>&) = 0;
};

::android::sp<meta::ICameraProvider> CreateMetaCameraProvider(
    std::unique_ptr<MetaCameraProviderBackend> backend);
} // namespace vrx
