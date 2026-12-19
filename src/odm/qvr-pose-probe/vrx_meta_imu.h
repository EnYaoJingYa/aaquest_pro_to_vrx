#pragma once

#include "vrx_android_imu.h"
#include "vrx_meta_imu_packet.h"
#include <android/hidl/base/1.0/IBase.h>
#include <hidl/MQDescriptor.h>
#include <hidl/HidlTransportSupport.h>

#include <array>
#include <cstddef>
#include <memory>

namespace vendor::oculus::hardware::sensors::V1_0 {
using ::android::hardware::Return;
using ::android::hardware::hidl_handle;
using ::android::hardware::hidl_string;
using ::android::hardware::hidl_vec;
using ::android::sp;
using ::android::hidl::base::V1_0::IBase;

// Recovered from the pinned v74 generated transport, not from NDK interfaces.
enum class Result : int32_t { success = 0, error = 1, invalid_client = 2 };
enum class StreamCommand : uint32_t { start = 0, stop = 1, release = 2 };

// Keep unverified field semantics opaque. Only a validated codec may fill these
// records; Android ASensorEvent must never be memcpy'd into this wire format.
struct alignas(8) ImuData { ::vrx::MetaImuPacket bytes; };
struct MotionSensorProperties {
    hidl_string field0;
    hidl_string field1;
    hidl_string field2;
    hidl_string field3;
    float sample_rate;
};
struct MotionStreamProperties { uint32_t field0_millihz; uint32_t field1_millihz; };
struct FmqConfig {
    hidl_handle event_handle;
    uint32_t read_notification;
    uint32_t write_notification;
};
struct ISensorClient : IBase {};
using ImuDescriptor = ::android::hardware::MQDescriptor<ImuData,
    ::android::hardware::kSynchronizedReadWrite>;

struct IImu : IBase {
    using PropertiesCallback = std::function<void(Result, const MotionSensorProperties&)>;
    virtual Return<void> getProperties(PropertiesCallback callback) = 0;
    virtual Return<Result> prepareStream(const ImuDescriptor&, const sp<ISensorClient>&,
                                         const FmqConfig&) = 0;
    virtual Return<Result> streamControl(const sp<ISensorClient>&, StreamCommand) = 0;
    virtual Return<Result> configureStream(const MotionStreamProperties&) = 0;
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
    ::android::status_t registerAsService(const std::string& name);
};
static_assert(sizeof(ImuData) == 72 && alignof(ImuData) == 8);
static_assert(sizeof(MotionSensorProperties) == 72);
static_assert(offsetof(MotionSensorProperties, sample_rate) == 64);
static_assert(sizeof(MotionStreamProperties) == 8);
static_assert(sizeof(FmqConfig) == 24 && offsetof(FmqConfig, read_notification) == 16);
static_assert(offsetof(FmqConfig, write_notification) == 20);
} // namespace vendor::oculus::hardware::sensors::V1_0

namespace vrx {
namespace meta = ::vendor::oculus::hardware::sensors::V1_0;

// A codec supplies paired physical samples, calibrated axes and the measured
// observation times. The endpoint applies the host-clock wire contract.
class MetaImuCodec {
public:
    virtual ~MetaImuCodec() = default;
    virtual int Properties(meta::MotionSensorProperties&) const = 0;
    // Resolve one client's request to an actual acquisition period. Zero
    // fields select the hardware defaults. Do not mutate the running codec.
    virtual int Configure(const meta::MotionStreamProperties&, int32_t& source_period_us) const = 0;
    virtual void Reset() = 0;
    // 1 = one complete measurement, 0 = need another sensor sample, <0 = error.
    virtual int Measure(const AndroidImuSample&, MetaHostImuMeasurement&) noexcept = 0;
};

// The endpoint owns the codec and the acquisition thread. The creator must
// supply a verified codec; nullptr is rejected before HIDL registration.
::android::sp<meta::IImu> CreateMetaImuProvider(std::unique_ptr<MetaImuCodec> codec);
} // namespace vrx
