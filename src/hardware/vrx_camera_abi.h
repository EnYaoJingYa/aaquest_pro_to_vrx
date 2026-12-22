#pragma once

#include "vrx_sensor_types.h"
#include "vrx_queue_signal.h"

#include <array>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <string>

#include <fmq/MessageQueue.h>

namespace vendor::oculus::hardware::sensors::V1_0 {
using ::android::hardware::hidl_array;
using ::android::hardware::hidl_handle;
using ::android::hardware::hidl_string;
using ::android::hardware::hidl_vec;
using ::android::hardware::MQDescriptor;
using ::android::hardware::kSynchronizedReadWrite;
using ::android::sp;

enum class StreamCommand : uint32_t { start = 0, stop = 1, release = 2 };
enum class FrameType : uint32_t;
enum class UtilityFrequency : uint32_t { hz50 = 0, hz60 = 1 };
enum class MipiClockRate : uint32_t;
enum class CameraSyncMode : uint32_t;
enum class Resolution : uint32_t;

struct ICameraStream;
struct ICameraStreamControlTarget : IBase {};
struct ICameraProviderClient : IBase {};

struct IMuxModeTransitionCallback : IBase {
    virtual Return<void> handleMuxModeTransitionResult(uint8_t, uint16_t, Result) = 0;
};

struct IFrameConfigCallback : IBase {
    virtual Return<void> handleCameraConfigUpdate(const struct MuxState&) = 0;
};

struct ChannelSettings {
    hidl_vec<uint32_t> channels;
};
static_assert(sizeof(ChannelSettings) == 16);

struct PurposeMetadata {
    hidl_vec<uint32_t> camera_ids;
    hidl_vec<uint32_t> stream_types;
};
static_assert(sizeof(PurposeMetadata) == 32);
static_assert(offsetof(PurposeMetadata, stream_types) == 16);

struct CameraProperties {
    uint32_t camera_id;
    hidl_string name;
    hidl_string detail;
};
static_assert(sizeof(CameraProperties) == 40);
static_assert(offsetof(CameraProperties, name) == 8);
static_assert(offsetof(CameraProperties, detail) == 24);

struct CameraRangeF {
    double minimum;
    double maximum;
    double step;
};
static_assert(sizeof(CameraRangeF) == 24);

// Original SensorService buildCameraConfigurationList (v74 RVA 0x63a70).
// The opaque field is preserved because HIDL transport serializes the complete
// 120-byte record.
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
static_assert(sizeof(CameraConfigurationRecord) == 120);
static_assert(offsetof(CameraConfigurationRecord, width) == 8);
static_assert(offsetof(CameraConfigurationRecord, format) == 20);
static_assert(offsetof(CameraConfigurationRecord, orientation) == 44);
static_assert(offsetof(CameraConfigurationRecord, exposure_range) == 56);
static_assert(offsetof(CameraConfigurationRecord, gain_range) == 80);
static_assert(offsetof(CameraConfigurationRecord, scale) == 104);
static_assert(offsetof(CameraConfigurationRecord, tail) == 112);

struct CameraStreamConfiguration {
    hidl_vec<CameraConfigurationRecord> cameras;
    double frame_rate_hz;
};
static_assert(sizeof(CameraStreamConfiguration) == 24);
static_assert(offsetof(CameraStreamConfiguration, frame_rate_hz) == 16);

struct MuxChannelRecord {
    hidl_string name;
    hidl_vec<uint8_t> slots;
    hidl_vec<uint32_t> stream_types;
};
struct MuxMetadataRecord {
    hidl_string field0;
    hidl_vec<uint8_t> field16;
};
struct MuxMode {
    hidl_string name;
    hidl_string configuration;
    hidl_vec<MuxChannelRecord> purposes;
    hidl_vec<MuxChannelRecord> control_purposes;
    hidl_vec<MuxMetadataRecord> illuminations;
};
struct MuxState {
    uint8_t mode_index;
    uint8_t reserved1;
    uint16_t mode_sequence_id;
    uint32_t reserved4;
    double cycle_rate_hz;
    MuxMode mode;
    hidl_vec<CameraConfigurationRecord> cameras;
};
static_assert(sizeof(MuxChannelRecord) == 48);
static_assert(sizeof(MuxMetadataRecord) == 32);
static_assert(sizeof(MuxMode) == 80 && offsetof(MuxMode, purposes) == 32);
static_assert(sizeof(MuxState) == 112 && offsetof(MuxState, mode) == 16);
static_assert(offsetof(MuxState, cameras) == 96);

// BnHwCameraStream reads 168 bytes and no embedded buffers for this argument.
struct alignas(8) ExposureGainSettings {
    std::array<std::byte, 168> bytes;
};
static_assert(sizeof(ExposureGainSettings) == 168);

struct ImageBufferHandle {
    hidl_handle metadata;
    hidl_handle graphics;
};
struct ImageMetadataBufferHandle {
    hidl_handle metadata;
};
struct CameraMetadata {
    uint32_t camera_id;
    uint32_t stream_type;
    hidl_vec<ImageBufferHandle> image_buffers;
    hidl_vec<ImageMetadataBufferHandle> metadata_buffers;
};
struct CameraStreamMetadata {
    hidl_vec<CameraMetadata> cameras;
};
static_assert(sizeof(ImageBufferHandle) == 32);
static_assert(offsetof(ImageBufferHandle, graphics) == 16);
static_assert(sizeof(ImageMetadataBufferHandle) == 16);
static_assert(sizeof(CameraMetadata) == 40);
static_assert(offsetof(CameraMetadata, image_buffers) == 8);
static_assert(offsetof(CameraMetadata, metadata_buffers) == 24);
static_assert(sizeof(CameraStreamMetadata) == 16);

// Pinned v74 CameraStream FrameSet wire layout. Keep the name FrameSet so the
// descriptor type agrees with the donor generated transport.
struct alignas(8) Frame {
    uint32_t camera_id;
    uint32_t buffer_id;
    uint32_t stream_type;
    uint32_t frame_type;
    uint8_t mode_index;
    uint8_t slot_index;
    std::array<std::byte, 2> reserved18;
    uint32_t frame_tag;
    double exposure_seconds;
    double gain;
    double rolling_shutter_readout_seconds;
    uint64_t capture_tracking_ns;
    uint64_t capture_processing_ns;
    uint64_t arrival_processing_ns;
    uint64_t reserved72;
    std::array<std::byte, 8> illumination_metadata;
};
struct alignas(8) FrameSet {
    uint64_t packet_id;
    uint32_t frame_type;
    uint8_t mode_index;
    uint8_t slot_index;
    uint16_t mode_sequence_id;
    std::array<Frame, 10> frames;
    uint8_t frame_count;
    std::array<std::byte, 7> padding;
};
struct alignas(8) FrameSetRecycleInfo {
    uint64_t packet_id;
    uint32_t frame_type;
    uint32_t reserved;
};
static_assert(sizeof(Frame) == 88);
static_assert(offsetof(Frame, frame_type) == 12);
static_assert(offsetof(Frame, frame_tag) == 20);
static_assert(offsetof(Frame, exposure_seconds) == 24);
static_assert(offsetof(Frame, gain) == 32);
static_assert(offsetof(Frame, rolling_shutter_readout_seconds) == 40);
static_assert(offsetof(Frame, capture_tracking_ns) == 48);
static_assert(offsetof(Frame, capture_processing_ns) == 56);
static_assert(offsetof(Frame, arrival_processing_ns) == 64);
static_assert(sizeof(FrameSet) == 904);
static_assert(offsetof(FrameSet, frames) == 16);
static_assert(offsetof(FrameSet, frame_count) == 896);
static_assert(sizeof(FrameSetRecycleInfo) == 16);

using CameraFrameDescriptor = MQDescriptor<FrameSet, kSynchronizedReadWrite>;
using CameraRecycleDescriptor = MQDescriptor<FrameSetRecycleInfo, kSynchronizedReadWrite>;

// Original transport slots 0x68..0xc0. Every virtual slot is part of the
// generated BnHwCameraStream contract and must preserve this order.
struct ICameraStream : IBase {
    using MetadataCallback = std::function<void(Result, const CameraStreamMetadata&)>;
    using PrepareCallback =
        std::function<void(Result, const CameraRecycleDescriptor&, const FmqConfig&)>;
    using ConfigurationCallback =
        std::function<void(Result, const CameraStreamConfiguration&)>;
    using ConfigUpdateCallback = std::function<void(Result, const MuxState&)>;

    virtual Return<void> getMetadata(MetadataCallback) = 0;
    virtual Return<Result> writeSessionOcalData(
        const hidl_string&, const hidl_vec<uint8_t>&) = 0;
    virtual Return<void> prepareStream(const sp<ISensorClient>&, const CameraFrameDescriptor&,
                                       const FmqConfig&, PrepareCallback) = 0;
    virtual Return<void> getConfiguration(const sp<ISensorClient>&,
                                          ConfigurationCallback) = 0;
    virtual Return<void> setConfigUpdateHandling(
        const sp<ISensorClient>&, const sp<IFrameConfigCallback>&,
        ConfigUpdateCallback) = 0;
    virtual Return<Result> streamControl(const sp<ISensorClient>&, StreamCommand) = 0;
    virtual Return<Result> startOverridingExposureSettings(const sp<ISensorClient>&) = 0;
    virtual Return<Result> stopOverridingExposureSettings(const sp<ISensorClient>&) = 0;
    virtual Return<void> setExposureGain(const sp<ISensorClient>&,
                                         const ExposureGainSettings&) = 0;
    virtual Return<void> setPhaseOffset(uint64_t) = 0;
    virtual Return<Result> setCameraSyncMode(CameraSyncMode) = 0;
    virtual Return<Result> setResolution(const hidl_vec<Resolution>&) = 0;

    Return<void> interfaceChain(interfaceChain_cb callback) override;
    Return<void> debug(const hidl_handle&, const hidl_vec<hidl_string>&) override;
    Return<void> interfaceDescriptor(interfaceDescriptor_cb callback) override;
    Return<void> getHashChain(getHashChain_cb callback) override;
    Return<void> setHALInstrumentation() override;
    Return<bool> linkToDeath(const sp<::android::hardware::hidl_death_recipient>&,
                             uint64_t) override;
    Return<void> ping() override;
    Return<void> getDebugInfo(getDebugInfo_cb callback) override;
    Return<void> notifySyspropsChanged() override;
    Return<bool> unlinkToDeath(
        const sp<::android::hardware::hidl_death_recipient>&) override;
};

struct FrameRateSettings;

// Method order is pinned to the original v74 BnHwCameraProvider virtual calls.
// IBase behavior and the interface hash come from the unmodified donor
// transport library.
struct ICameraProvider : IBase {
    using PropertiesCallback =
        std::function<void(Result, const hidl_vec<CameraProperties>&)>;
    using CalibrationCallback = std::function<void(Result, const hidl_handle&)>;
    using TransitionCallback = std::function<void(Result, uint16_t)>;
    using ChannelsCallback = std::function<void(const ChannelSettings&)>;
    using ConfigCallback = std::function<void(Result, const hidl_string&)>;
    using PurposeCallback =
        std::function<void(Result, const PurposeMetadata&)>;

    virtual Return<void> getProperties(PropertiesCallback) = 0;
    virtual Return<void> getCalibrationData(uint32_t, CalibrationCallback) = 0;
    virtual Return<void> applyMuxModeByName(
        const hidl_string&, const hidl_string&, TransitionCallback) = 0;
    virtual Return<void> applyMuxMode(
        const hidl_string&, uint8_t, TransitionCallback) = 0;
    virtual Return<void> registerMuxModeTransitionCallback(
        const sp<ICameraProviderClient>&, const hidl_string&,
        const sp<IMuxModeTransitionCallback>&) = 0;
    virtual Return<sp<ICameraStream>> getStream(FrameType) = 0;
    virtual Return<sp<ICameraStream>> getStreamByPurpose(
        const hidl_string&, const hidl_string&) = 0;
    virtual Return<sp<ICameraStreamControlTarget>> getStreamController(
        const hidl_string&, const hidl_string&) = 0;
    virtual Return<Result> controlStreams(
        const hidl_vec<sp<ICameraStreamControlTarget>>&, StreamCommand) = 0;
    virtual Return<UtilityFrequency> getUtilityFrequency() = 0;
    virtual Return<void> setUtilityFrequency(
        UtilityFrequency, TransitionCallback) = 0;
    virtual Return<Result> setMipiClockRate(
        const hidl_string&, MipiClockRate) = 0;
    virtual Return<void> getChannels(ChannelsCallback) = 0;
    virtual Return<Result> setChannels(const ChannelSettings&) = 0;
    virtual Return<Result> setFrameRate(const FrameRateSettings&) = 0;
    virtual Return<bool> getRawImageMode() = 0;
    virtual Return<void> getCameraMuxModeConfig(ConfigCallback) = 0;
    virtual Return<void> getPurposeMetadata(
        const hidl_string& purpose, const hidl_string& system,
        PurposeCallback) = 0;

    Return<void> interfaceChain(interfaceChain_cb callback) override;
    Return<void> debug(const hidl_handle&, const hidl_vec<hidl_string>&) override;
    Return<void> interfaceDescriptor(interfaceDescriptor_cb callback) override;
    Return<void> getHashChain(getHashChain_cb callback) override;
    Return<void> setHALInstrumentation() override;
    Return<bool> linkToDeath(const sp<::android::hardware::hidl_death_recipient>&,
                             uint64_t) override;
    Return<void> ping() override;
    Return<void> getDebugInfo(getDebugInfo_cb callback) override;
    Return<void> notifySyspropsChanged() override;
    Return<bool> unlinkToDeath(
        const sp<::android::hardware::hidl_death_recipient>&) override;

    static sp<ICameraProvider> tryGetService(const std::string& name, bool getStub);
    ::android::status_t registerAsService(const std::string& name);
};
}  // namespace vendor::oculus::hardware::sensors::V1_0
