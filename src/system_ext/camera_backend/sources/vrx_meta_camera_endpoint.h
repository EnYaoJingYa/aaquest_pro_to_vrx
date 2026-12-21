#pragma once

#include "vrx_meta_camera_fmq_source.h"
#include "vrx_camera_slots.h"
#include <atomic>
#include <memory>
#include <mutex>

namespace vendor::oculus::hardware::sensors::V1_0 {
struct MuxState;
struct IFrameConfigCallback : IBase {
    virtual Return<void> handleCameraConfigUpdate(const MuxState&) = 0;
};
enum class CameraSyncMode : uint32_t;
enum class Resolution : uint32_t;

// Original SensorService buildCameraConfigurationList (v74 RVA 0x63a70).
// ERS IDs and dimensions describe each output image, not the composite Lenovo
// stereo frame. Leave the undecoded subrecords untouched by this declaration.
struct CameraRangeF { double minimum; double maximum; double step; };
struct CameraConfigurationRecord {
    uint32_t camera_id;
    uint32_t stream_type;
    uint32_t width;
    uint32_t height;
    uint32_t stride;
    uint16_t format;
    std::array<std::byte, 22> format_fields;
    uint32_t orientation;
    uint32_t field48;
    uint32_t field52;
    CameraRangeF exposure_range;
    CameraRangeF gain_range;
    double scale;
    std::array<std::byte, 8> tail;
};
struct CameraStreamConfiguration {
    hidl_vec<CameraConfigurationRecord> cameras;
    double frame_rate_hz = 0;
};
// v74 SyncbossV2CameraSystem::updateMuxState and the HIDL parcel writers.
struct MuxChannelRecord {
    hidl_string name;
    hidl_vec<uint8_t> slots;
    hidl_vec<uint32_t> stream_types;
};
struct MuxMetadataRecord { hidl_string field0; hidl_vec<uint8_t> field16; };
struct MuxMode {
    hidl_string name;
    hidl_string configuration;
    hidl_vec<MuxChannelRecord> purposes;
    hidl_vec<MuxChannelRecord> control_purposes;
    hidl_vec<MuxMetadataRecord> illuminations;
};
struct MuxState {
    uint8_t mode_index = 0;
    uint8_t reserved1 = 0;
    uint16_t mode_sequence_id = 0;
    uint32_t reserved4 = 0;
    double cycle_rate_hz = 0;
    MuxMode mode;
    hidl_vec<CameraConfigurationRecord> cameras;
};
// BnHwCameraStream reads 168 bytes and no embedded buffers for this argument.
struct alignas(8) ExposureGainSettings { std::array<std::byte, 168> bytes; };
static_assert(sizeof(CameraStreamConfiguration) == 24);
static_assert(offsetof(CameraStreamConfiguration, frame_rate_hz) == 16);
static_assert(sizeof(CameraConfigurationRecord) == 120);
static_assert(sizeof(CameraRangeF) == 24);
static_assert(offsetof(CameraConfigurationRecord, camera_id) == 0);
static_assert(offsetof(CameraConfigurationRecord, stream_type) == 4);
static_assert(offsetof(CameraConfigurationRecord, width) == 8);
static_assert(offsetof(CameraConfigurationRecord, height) == 12);
static_assert(offsetof(CameraConfigurationRecord, stride) == 16);
static_assert(offsetof(CameraConfigurationRecord, format) == 20);
static_assert(offsetof(CameraConfigurationRecord, orientation) == 44);
static_assert(offsetof(CameraConfigurationRecord, exposure_range) == 56);
static_assert(offsetof(CameraConfigurationRecord, gain_range) == 80);
static_assert(offsetof(CameraConfigurationRecord, scale) == 104);
static_assert(offsetof(CameraConfigurationRecord, tail) == 112);
static_assert(sizeof(ExposureGainSettings) == 168);
static_assert(sizeof(MuxChannelRecord) == 48 && sizeof(MuxMetadataRecord) == 32);
static_assert(sizeof(MuxMode) == 80 && offsetof(MuxMode, purposes) == 32);
static_assert(offsetof(MuxState, mode_sequence_id) == 2 && offsetof(MuxState, cycle_rate_hz) == 8);
static_assert(sizeof(MuxState) == 112 && offsetof(MuxState, mode) == 16);
static_assert(offsetof(MuxState, cameras) == 96);

using CameraFrameDescriptor = ::vrx::MetaFrameSetQueue::Descriptor;
using CameraRecycleDescriptor = ::vrx::MetaFrameSetRecycleQueue::Descriptor;

// Original transport slots 0x68..0xc0. Do not reduce a returned stream object
// to an IBase-only placeholder: BnHwCameraStream invokes all these slots.
struct ICameraStream : IBase {
    using MetadataCallback = std::function<void(Result, const CameraStreamMetadata&)>;
    using PrepareCallback = std::function<void(Result, const CameraRecycleDescriptor&, const FmqConfig&)>;
    using ConfigurationCallback = std::function<void(Result, const CameraStreamConfiguration&)>;
    using ConfigUpdateCallback = std::function<void(Result, const MuxState&)>;
    virtual Return<void> getMetadata(MetadataCallback) = 0;
    virtual Return<Result> writeSessionOcalData(const hidl_string&, const hidl_vec<uint8_t>&) = 0;
    virtual Return<void> prepareStream(const sp<ISensorClient>&, const CameraFrameDescriptor&,
                                       const FmqConfig&, PrepareCallback) = 0;
    virtual Return<void> getConfiguration(const sp<ISensorClient>&, ConfigurationCallback) = 0;
    virtual Return<void> setConfigUpdateHandling(const sp<ISensorClient>&,
        const sp<IFrameConfigCallback>&, ConfigUpdateCallback) = 0;
    virtual Return<Result> streamControl(const sp<ISensorClient>&, StreamCommand) = 0;
    virtual Return<Result> startOverridingExposureSettings(const sp<ISensorClient>&) = 0;
    virtual Return<Result> stopOverridingExposureSettings(const sp<ISensorClient>&) = 0;
    virtual Return<void> setExposureGain(const sp<ISensorClient>&, const ExposureGainSettings&) = 0;
    virtual Return<void> setPhaseOffset(uint64_t) = 0;
    virtual Return<Result> setCameraSyncMode(CameraSyncMode) = 0;
    virtual Return<Result> setResolution(const hidl_vec<Resolution>&) = 0;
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
} // namespace vendor::oculus::hardware::sensors::V1_0

namespace vrx {
inline constexpr uint8_t kVrxIotModeIndex = 0;
inline constexpr char kVrxIotModeName[] = "handTracking";
inline constexpr char kVrxCombinedModeName[] = "handsAndControllers";

// Both modes use the same physical cameras. Publish the logical index and
// transition sequence as one word across IOT, hands, MR and controller FMQs.
struct WorldMux {
    struct Observer {
        ::android::sp<meta::IFrameConfigCallback> callback;
        meta::MuxState initial;
    };
    std::atomic<uint32_t> active{0};
    std::mutex mutex;
    std::array<std::weak_ptr<Observer>, 32> observers{};

    static void Describe(meta::MuxState& state, uint32_t word) {
        state.mode_index = static_cast<uint8_t>(word);
        state.mode_sequence_id = static_cast<uint16_t>(word >> 8);
        state.mode.name = state.mode_index ? kVrxCombinedModeName : kVrxIotModeName;
    }
};
struct MetaExposureGainPair { double duration; double gain; };
struct MetaExposureGainRequest {
    uint32_t count;
    std::array<MetaExposureGainPair, 10> cameras;
};
// Exact original count/ten-pair record layout, without assuming that Lenovo
// uses the same units or gain encoding as Syncboss. Leaves output on failure.
int DecodeMetaExposureGain(const meta::ExposureGainSettings& input, uint32_t expected_sensors,
                          MetaExposureGainRequest& output) noexcept;
// Reject contradictory camera IDs, image geometry or formats before exposing
// a configuration to the original consumer. Does not infer optical calibration,
// orientation, gain units, hardware ranges or unsupported fields.
int ValidateMetaCameraConfiguration(const meta::CameraStreamConfiguration& configuration,
    const MetaCameraFmqSourceConfig& source,
    std::span<const MetaCameraImageLayout> layouts) noexcept;
struct MetaCameraEndpointConfig {
    std::shared_ptr<WorldMux> world_mux;
    MetaCameraFmqSourceConfig source;
    // Only the iot producer may submit native exposure controls on this rig.
    std::string world_purpose;
    // The active native rate takes precedence when the platform read it.
    std::optional<uint32_t> native_frame_rate_hz;
    // Exact logical stream name used by the original Meta CameraStream. It
    // is distinct from the enumerated Lenovo source name.
    std::string original_stream_name;
    // The source contains the effective ERS bindings. Layouts are in the same
    // order, from the physical buffers exported by this endpoint.
    std::function<int(const MetaCameraFmqSourceConfig&, std::span<const MetaCameraImageLayout>,
                      meta::CameraStreamConfiguration&)> read_configuration;
    // The original method returns void. Reject and log invalid requests before
    // writing. A failure after submitting native controls stops the source
    // because the stream may have been partially updated.
    // Converts physical units and the paired-camera request. The endpoint
    // sends the result through its OWN acquisition client, not a second SDK
    // client with unrelated control rights or lifetime.
    std::function<int(const MetaExposureGainRequest&,
                      std::span<QvrNativeExposureGain>)> encode_exposure_gain;
};

int ReadMetaCameraConfiguration(const MetaCameraEndpointConfig& config,
    std::span<const MetaCameraImageLayout> layouts, meta::CameraStreamConfiguration& output);

// One actual consumer per endpoint. A provider must supply separate endpoints
// for simultaneous independent consumers. This endpoint owns the capture,
// persistent image pool, transport, return worker and Binder death cleanup.
// Physical encoding/configuration callbacks must not reenter this endpoint.
int CreateMetaCameraEndpoint(MetaCameraEndpointConfig config,
                            ::android::sp<meta::ICameraStream>& output,
                            std::shared_ptr<MetaCameraFmqSource>* physical_source = nullptr);
} // namespace vrx
