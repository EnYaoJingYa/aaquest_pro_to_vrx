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
enum class Result : int32_t { success = 0, error = 1, invalid_client = 2, invalid_request = 3, no_change = 4 };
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
    static sp<IImu> tryGetService(const std::string& name, bool getStub);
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
    // Confirm a real temperature observation can be read before advertising
    // a started stream. -EAGAIN means the asynchronous source is warming up.
    virtual int CheckReady() noexcept = 0;
    // 1 = one complete measurement, 0 = need another sensor sample, <0 = error.
    virtual int Measure(const AndroidImuSample&, MetaHostImuMeasurement&) noexcept = 0;
    // Drain only physical records already bracketed by samples in this epoch.
    // This is internal to the codec/provider pair, not an IImu transport slot.
    virtual int DrainReady(MetaHostImuMeasurement&) noexcept = 0;

    template<class Publish>
    int Submit(const AndroidImuSample& sample, Publish publish) noexcept {
        MetaHostImuMeasurement measurement{};
        int status = Measure(sample, measurement);
        while (status == 1) {
            const int result = publish(measurement);
            if (result) return result;
            status = DrainReady(measurement);
        }
        return status > 0 ? -EPROTO : status;
    }
};

enum class VrxImuBiasTreatment : uint32_t {
    unspecified = 0,
    raw = 1,
    subtract_android_estimate = 2,
};

struct VrxMetaImuBinding {
    meta::MotionSensorProperties properties;
    meta::MotionStreamProperties native_rate;
    int32_t source_period_us;
    // Upper limit for interpolation across adjacent physical accel samples.
    uint64_t max_accel_gap_ns;
    std::array<double, 9> device_from_android;
    // Chosen only after reconciling the consumer's factory/online calibration
    // with the actual Android uncalibrated stream. No implicit default.
    VrxImuBiasTreatment bias_treatment = VrxImuBiasTreatment::unspecified;
    // Provide a valid ICM4x6xx temperature for this host-monotonic capture
    // time, or -EAGAIN while the corresponding sensor data is unavailable.
    // The callback runs on the acquisition thread and must not block.
    std::shared_ptr<void> temperature_context;
    int (*read_temperature_c)(void*, uint64_t, float&) noexcept = nullptr;
};

std::unique_ptr<MetaImuCodec> CreateVrxMetaImuCodec(VrxMetaImuBinding binding);
::android::sp<meta::IImu> CreateVrxMetaImuProvider(VrxMetaImuBinding binding);
void BindVrxSscImuTemperature(VrxMetaImuBinding& binding);

// The endpoint owns the codec and the acquisition thread. The creator must
// supply a verified codec; nullptr is rejected before HIDL registration.
::android::sp<meta::IImu> CreateMetaImuProvider(std::unique_ptr<MetaImuCodec> codec);
} // namespace vrx
