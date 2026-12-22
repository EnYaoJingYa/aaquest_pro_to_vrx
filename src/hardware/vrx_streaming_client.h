#pragma once
#include "vrx_calibration_reply.h"
#include "vrx_sensor_types.h"

namespace vendor::oculus::hardware::sensors::V1_0 {
struct IDisposable : IBase { virtual Return<void> dispose() = 0; };
struct ControllerAddr { uint64_t value; };
struct ControllerLedConfig { uint8_t bytes[8]; };
struct ThumbstickADCRange { uint8_t bytes[8]; };
struct SimpleHapticIntensity { uint8_t bytes[2]; };
struct ForceFeedbackProfilePoint { uint8_t bytes[8]; };

struct IControllerStreamingClient : IDisposable {
    using LedCallback = std::function<void(const ControllerLedConfig&, bool)>;
    using RangeCallback = std::function<void(const ThumbstickADCRange&, bool)>;
    using DeadzoneCallback = std::function<void(float, bool)>;
    using Intensities = ::android::hardware::hidl_array<SimpleHapticIntensity, 6>;
    using Profile = ::android::hardware::hidl_array<ForceFeedbackProfilePoint, 15>;
    virtual Return<void> getCalibrationData(const ControllerAddr&, uint8_t, vrx::CalibrationReply) = 0;
    virtual Return<void> enable(const ControllerAddr&) = 0;
    virtual Return<void> disable(const ControllerAddr&) = 0;
    virtual Return<bool> controlInputADCStreaming(const ControllerAddr&, bool) = 0;
    virtual Return<bool> setLedOntime(const ControllerAddr&, uint32_t) = 0;
    virtual Return<bool> setLedConfig(const ControllerLedConfig&) = 0;
    virtual Return<void> getLedConfig(const ControllerAddr&, LedCallback) = 0;
    virtual Return<bool> setTransmitPowerBoost(int8_t) = 0;
    virtual Return<bool> setSimpleHaptics(const ControllerAddr&, uint8_t) = 0;
    virtual Return<bool> setMultiSimpleHaptics(const ControllerAddr&, const Intensities&) = 0;
    virtual Return<bool> setBufferedHaptics(const ControllerAddr&, double, uint8_t, bool,
                                            const hidl_vec<uint8_t>&) = 0;
    virtual Return<bool> appendBufferedHaptics(const ControllerAddr&, uint8_t, const hidl_vec<uint8_t>&) = 0;
    virtual Return<bool> appendPCMHaptics(const ControllerAddr&, const hidl_vec<int8_t>&) = 0;
    virtual Return<bool> setForceFeedbackProfile(const ControllerAddr&, const Profile&, uint8_t) = 0;
    virtual Return<bool> setThumbstickMaxADCRange(const ControllerAddr&, const ThumbstickADCRange&) = 0;
    virtual Return<void> getThumbstickMaxADCRange(const ControllerAddr&, RangeCallback) = 0;
    virtual Return<bool> resetThumbstickMaxADCRange(const ControllerAddr&) = 0;
    virtual Return<bool> setThumbstickDeadzone(const ControllerAddr&, float) = 0;
    virtual Return<void> getThumbstickDeadzone(const ControllerAddr&, DeadzoneCallback) = 0;
    virtual Return<bool> resetThumbstickDeadzone(const ControllerAddr&) = 0;
    virtual Return<bool> sleepController(const ControllerAddr&) = 0;
    virtual Return<bool> wakeController(const ControllerAddr&) = 0;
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
static_assert(sizeof(ControllerAddr) == 8 && sizeof(ControllerLedConfig) == 8);
static_assert(sizeof(ThumbstickADCRange) == 8 && sizeof(IControllerStreamingClient::Intensities) == 12);
static_assert(sizeof(IControllerStreamingClient::Profile) == 120);
}  // namespace vendor::oculus::hardware::sensors::V1_0
