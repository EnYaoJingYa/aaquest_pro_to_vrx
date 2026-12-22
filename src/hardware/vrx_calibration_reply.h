#pragma once
#include "vrx_controller_calibration.h"
#include <functional>
#include <hidl/HidlSupport.h>

namespace vendor::oculus::hardware::sensors::V1_0 {
struct ControllerCalibrationData {
    uint8_t prefix[2]{};
    ::android::hardware::hidl_string payload;
};
static_assert(sizeof(ControllerCalibrationData) == 24);
static_assert(offsetof(ControllerCalibrationData, payload) == 8);
}  // namespace vendor::oculus::hardware::sensors::V1_0

namespace vrx {
using CalibrationData = vendor::oculus::hardware::sensors::V1_0::ControllerCalibrationData;
using CalibrationReply = std::function<void(const CalibrationData&)>;
enum class CalibrationSource { cached, fresh };

// The receiver and coefficients must be snapshots from the same binding.
// Policy 1 forbids a cached answer. An unavailable measurement produces the
// stock empty reply, never a substituted CAD profile or another hand's data.
int replyCalibration(const VrxReceiver& receiver, unsigned channel, uint64_t requested_address,
                     uint8_t policy, CalibrationSource source, const VrxControllerCalibration* data,
                     const CalibrationReply& reply);
}  // namespace vrx
